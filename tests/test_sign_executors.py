import pytest

from chaoxing.orders import OrderItemSpec, OrderRepository, OrderStatus
from chaoxing.sign_executors import SignExecutors
from chaoxing.storage import Database
from chaoxing.worker import ExecutorRegistry, OrderWorker


class FakeSigner:
    def __init__(self, _client, sign_type="普通签到", attended=False,
                 result=(True, "签到成功"), code="1234", ifopen_address=0,
                 code_check=(True, "")):
        self.sign_type = sign_type
        self.attended = attended
        self.result = result
        self.code = code
        self.ifopen_address = ifopen_address
        self.code_check = code_check
        self.presign_calls = []
        self.submit_kwargs = None
        self.code_checks = []

    def attend_status(self, active_id):
        return self.attended

    def get_detail(self, active_id):
        mapping = {
            "普通签到": {"otherId": 0},
            "拍照签到": {"otherId": 0, "ifphoto": 1},
            "手势签到": {"otherId": 3},
            "位置签到": {"otherId": 4},
            "签到码签到": {"otherId": 5},
            "二维码签到": {"otherId": 2},
            "未知": {"otherId": 99},
        }
        detail = dict(mapping[self.sign_type])
        if self.ifopen_address:
            detail["ifopenAddress"] = 1
        return detail

    def extract_sign_code(self, _detail):
        if self.sign_type in {"手势签到", "签到码签到"}:
            return self.code
        return ""

    def check_sign_code(self, active_id, sign_code):
        self.code_checks.append((active_id, sign_code))
        return self.code_check

    def pre_sign(self, course_id, clazz_id, active_id):
        self.presign_calls.append((course_id, clazz_id, active_id))

    def do_sign(self, active_id, **kwargs):
        self.submit_kwargs = dict(kwargs, active_id=active_id)
        return self.result


def setup_runtime(tmp_path, signer):
    database = Database(tmp_path / "sign.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    repository = OrderRepository(database)
    registry = ExecutorRegistry()
    account = {"client": object(), "student": {"name": "张三"}}
    SignExecutors(lambda _account_id: account,
                  signer_factory=lambda _client: signer).register(registry)
    return repository, registry


def run_sign(tmp_path, signer, payload=None):
    repository, registry = setup_runtime(tmp_path, signer)
    base = {"activeId": "s1", "courseId": "c1", "clazzId": "z1"}
    base.update(payload or {})
    order = repository.create_order("a1", "sign", [
        OrderItemSpec("sign_submit", base, idempotency_key="sign:a1:s1"),
    ])
    result = OrderWorker(repository, registry, "worker").run_once()
    return result, signer


@pytest.mark.parametrize("sign_type", ["普通签到", "手势签到", "签到码签到"])
def test_safe_sign_types_submit_automatically(tmp_path, sign_type):
    result, signer = run_sign(tmp_path, FakeSigner(None, sign_type=sign_type))
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert signer.presign_calls == [("c1", "z1", "s1")]
    assert signer.submit_kwargs["name"] == "张三"
    if sign_type in {"手势签到", "签到码签到"}:
        assert signer.submit_kwargs["sign_code"] == "1234"


def test_unpublished_sign_code_requires_local_manual_input(tmp_path):
    result, signer = run_sign(tmp_path, FakeSigner(None, sign_type="手势签到",
                                                   code=""))
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert signer.submit_kwargs is None
    assert signer.presign_calls == []


@pytest.mark.parametrize("sign_type", ["手势签到", "签到码签到"])
def test_published_sign_code_submits_automatically(tmp_path, sign_type):
    result, signer = run_sign(tmp_path, FakeSigner(None, sign_type=sign_type))
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert signer.submit_kwargs["sign_code"] == "1234"
    # 公开码提交前经过官方校验接口确认
    assert signer.code_checks == [("s1", "1234")]


def test_published_sign_code_rejected_by_check_is_not_submitted(tmp_path):
    result, signer = run_sign(
        tmp_path, FakeSigner(None, sign_type="签到码签到",
                             code_check=(False, "手势/签到码不正确（服务端校验未通过）")))
    assert result["status"] == OrderStatus.FAILED.value
    assert result["items"][0]["error_code"] == "SIGN_CODE_REJECTED"
    assert signer.submit_kwargs is None
    assert signer.presign_calls == []


def test_sign_code_check_unavailable_still_attempts_submission(tmp_path):
    result, signer = run_sign(
        tmp_path, FakeSigner(None, sign_type="签到码签到",
                             code_check=(None, "校验接口异常")))
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert signer.submit_kwargs["sign_code"] == "1234"


@pytest.mark.parametrize("sign_type", ["手势签到", "拍照签到", "普通签到"])
def test_ifopen_address_requires_location_preset(tmp_path, sign_type):
    # 拍照签到还需要预设照片 objectId
    payload = {"locationPreset": {"address": "校内", "latitude": "30.1",
                                  "longitude": "120.2"}}
    if sign_type == "拍照签到":
        payload["presetObjectId"] = "own-photo-object"
    waiting, _ = run_sign(
        tmp_path / "missing",
        FakeSigner(None, sign_type=sign_type, ifopen_address=1,
                   code="1234" if sign_type == "手势签到" else ""))
    assert waiting["status"] == OrderStatus.WAITING_CONFIRMATION.value
    result, signer = run_sign(
        tmp_path / "preset",
        FakeSigner(None, sign_type=sign_type, ifopen_address=1,
                   code="1234" if sign_type == "手势签到" else ""), payload)
    assert result["status"] == OrderStatus.SUCCEEDED.value
    # 手势+位置组合：码与位置同时提交
    assert signer.submit_kwargs["address"] == "校内"
    assert signer.submit_kwargs["latitude"] == "30.1"
    if sign_type == "手势签到":
        assert signer.submit_kwargs["sign_code"] == "1234"
    if sign_type == "拍照签到":
        assert signer.submit_kwargs["object_id"] == "own-photo-object"


def test_already_signed_is_idempotent_success(tmp_path):
    result, signer = run_sign(tmp_path, FakeSigner(None, attended=True))
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert result["items"][0]["result"]["alreadySigned"] is True
    assert signer.presign_calls == []
    assert signer.submit_kwargs is None


def test_unknown_attend_status_blocks_submission(tmp_path):
    result, signer = run_sign(tmp_path, FakeSigner(None, attended=None))
    assert result["status"] == OrderStatus.FAILED.value
    assert result["items"][0]["error_code"] == "ATTEND_STATUS_UNKNOWN"
    assert signer.submit_kwargs is None


def test_photo_without_own_preset_waits_for_local_action(tmp_path):
    result, signer = run_sign(tmp_path, FakeSigner(None, sign_type="拍照签到"))
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert signer.submit_kwargs is None


def test_photo_uses_only_explicit_preset_object(tmp_path):
    result, signer = run_sign(
        tmp_path, FakeSigner(None, sign_type="拍照签到"),
        {"presetObjectId": "own-photo-object"})
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert signer.submit_kwargs["object_id"] == "own-photo-object"


def test_location_requires_and_uses_account_preset(tmp_path):
    waiting, _ = run_sign(tmp_path / "missing",
                          FakeSigner(None, sign_type="位置签到"))
    assert waiting["status"] == OrderStatus.WAITING_CONFIRMATION.value
    result, signer = run_sign(
        tmp_path / "preset", FakeSigner(None, sign_type="位置签到"), {
            "locationPreset": {"address": "校内", "latitude": "30.1",
                               "longitude": "120.2"},
        })
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert signer.submit_kwargs["address"] == "校内"
    assert signer.submit_kwargs["latitude"] == "30.1"


def test_qrcode_is_never_unattended(tmp_path):
    result, signer = run_sign(tmp_path, FakeSigner(None, sign_type="二维码签到"))
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert signer.submit_kwargs is None
