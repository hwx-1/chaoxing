from chaoxing.signer import (
    ATTEND_INFO, CHECK_SIGN_CODE, STU_SIGN_AJAX, Signer,
)


class FakeResponse:
    def __init__(self, text="", payload=None, status_code=200):
        self.text = text
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, sign_response="success2", code_payload=None):
        self.cookies = {"UID": "u1", "fid": "f1"}
        self.sign_response = sign_response
        self.code_payload = code_payload
        self.sign_params = None
        self.code_params = None

    def get(self, url, params=None, **_kwargs):
        if url == STU_SIGN_AJAX:
            self.sign_params = params
            return FakeResponse(self.sign_response)
        if url == ATTEND_INFO:
            return FakeResponse(payload={"data": {"status": 1}})
        if url == CHECK_SIGN_CODE:
            self.code_params = params
            return FakeResponse(payload=self.code_payload)
        raise AssertionError(url)


class FakeClient:
    timeout = 10

    def __init__(self, session):
        self.session = session

    def _dump(self, *_args):
        pass


def test_extract_sign_code_accepts_current_camel_case_and_content_json():
    assert Signer.extract_sign_code({"signCode": "2580"}) == "2580"
    assert Signer.extract_sign_code({
        "content": '{"gestureCode":"1478"}',
    }) == "1478"
    assert Signer.extract_sign_code({"signCode": ""}) == ""


def test_sign_code_is_forwarded_and_success2_is_success():
    session = FakeSession("success2")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1", name="张三", sign_code="2580")
    assert ok is True and "成功" in message
    assert session.sign_params["signCode"] == "2580"
    assert session.sign_params["code"] == "2580"


def test_captcha_response_raises_captcha_required():
    from chaoxing.signer import CaptchaRequired
    session = FakeSession("validate_token")
    signer = Signer(FakeClient(session))
    try:
        signer.do_sign("a1")
        assert False, "应当抛出 CaptchaRequired"
    except CaptchaRequired as exc:
        assert "验证码" in str(exc)


def test_face_response_is_not_reported_as_success():
    session = FakeSession("checkFace_abc")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1")
    assert ok is False and "需本地处理" in message and "人脸" in message


def test_validate_token_is_forwarded_on_resubmit():
    session = FakeSession("success2")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1", validate="tok_123")
    assert ok is True and "成功" in message
    assert session.sign_params["validate"] == "tok_123"


def test_location_sign_submits_top_level_coordinates():
    session = FakeSession("success2")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1", address="校内", latitude="30.1",
                                 longitude="120.2")
    assert ok is True and "成功" in message
    # 统一采用带地图页格式：顶层 latitude/longitude/address/ifTiJiao
    assert session.sign_params["address"] == "校内"
    assert session.sign_params["latitude"] == "30.1"
    assert session.sign_params["longitude"] == "120.2"
    assert session.sign_params["ifTiJiao"] == "1"
    assert "location" not in session.sign_params


def test_location_placeholder_or_partial_coordinates_are_blocked():
    cases = [
        ("-1", "-1"),   # 旧版占位坐标绕过
        ("0", "0"),
        ("30.1", ""),   # 位置信息不完整
        ("", "120.2"),
        ("abc", "120.2"),  # 非数字
        ("91", "120.2"),   # 纬度越界
        ("30.1", "181"),   # 经度越界
    ]
    for latitude, longitude in cases:
        session = FakeSession("success2")
        signer = Signer(FakeClient(session))
        ok, message = signer.do_sign("a1", address="校内", latitude=latitude,
                                     longitude=longitude)
        assert ok is False, (latitude, longitude)
        assert "阻止提交" in message or "本机预设" in message
        assert session.sign_params is None  # 未发起网络提交


def test_check_sign_code_confirms_correct_and_rejects_wrong():
    session = FakeSession(code_payload={"result": 1})
    signer = Signer(FakeClient(session))
    ok, message = signer.check_sign_code("a1", "2580")
    assert ok is True and message == ""
    assert session.code_params == {"activeId": "a1", "signCode": "2580"}

    session = FakeSession(code_payload={"result": 0})
    signer = Signer(FakeClient(session))
    ok, message = signer.check_sign_code("a1", "1111")
    assert ok is False and "不正确" in message

    session = FakeSession(code_payload={"result": -1,
                                        "errorMsg": "操作频繁，请稍后再试"})
    signer = Signer(FakeClient(session))
    ok, message = signer.check_sign_code("a1", "1111")
    assert ok is False and "操作频繁" in message


def test_check_sign_code_reports_network_failure_as_unknown():
    class BrokenSession(FakeSession):
        def get(self, url, params=None, **kwargs):
            import requests
            raise requests.RequestException("timeout")

    ok, message = Signer(FakeClient(BrokenSession())).check_sign_code("a1", "2580")
    assert ok is None and "校验接口异常" in message


def test_error_location_response_yields_actionable_message():
    session = FakeSession("errorLocation1")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1")
    assert ok is False and "位置校验未通过" in message and "定位" in message


def test_distance_error_response_reports_range():
    session = FakeSession("距教师指定签到地点1.2363321E7米")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1")
    assert ok is False and "12363321" in message and "超出签到范围" in message


def test_sign_code_with_location_submits_both():
    session = FakeSession("success2")
    signer = Signer(FakeClient(session))
    ok, message = signer.do_sign("a1", sign_code="1234", address="校内",
                                 latitude="30.1", longitude="120.2")
    assert ok is True and "成功" in message
    assert session.sign_params["signCode"] == "1234"
    assert session.sign_params["address"] == "校内"
    assert session.sign_params["latitude"] == "30.1"
    assert session.sign_params["longitude"] == "120.2"
    assert session.sign_params["ifTiJiao"] == "1"


def test_geocode_address_returns_none_when_empty():
    assert Signer.geocode_address("") == (None, None)


def test_geocode_address_parses_baidu_result(monkeypatch):
    import requests as _requests
    from chaoxing import signer as _signer

    class GoodResponse:
        def json(self):
            return {"status": 0,
                    "result": {"location": {"lat": 40.0409, "lng": 116.3185}}}

    monkeypatch.setattr(_signer.requests, "get",
                        lambda *a, **k: GoodResponse())
    assert Signer.geocode_address("阳光北里") == (40.0409, 116.3185)


def test_geocode_address_rejects_nonzero_status(monkeypatch):
    from chaoxing import signer as _signer

    class BadResponse:
        def json(self):
            return {"status": 1, "message": "invalid ak"}

    monkeypatch.setattr(_signer.requests, "get",
                        lambda *a, **k: BadResponse())
    assert Signer.geocode_address("阳光北里") == (None, None)


def test_geocode_address_handles_network_error(monkeypatch):
    import requests as _requests
    from chaoxing import signer as _signer

    def boom(*_a, **_k):
        raise _requests.RequestException("timeout")

    monkeypatch.setattr(_signer.requests, "get", boom)
    assert Signer.geocode_address("阳光北里") == (None, None)


def test_reverse_geocode_parses_baidu_result(monkeypatch):
    from chaoxing import signer as _signer

    class GoodResponse:
        def json(self):
            return {"status": 0,
                    "result": {"formatted_address": "北京市海淀区安宁庄东路"}}

    captured = {}

    def fake_get(url, params=None, **_k):
        captured["url"] = url
        captured["params"] = params
        return GoodResponse()

    monkeypatch.setattr(_signer.requests, "get", fake_get)
    assert Signer.reverse_geocode("40.0409", "116.3185") == "北京市海淀区安宁庄东路"
    assert captured["params"]["location"] == "40.0409,116.3185"


def test_reverse_geocode_returns_empty_on_failure(monkeypatch):
    from chaoxing import signer as _signer

    class BadResponse:
        def json(self):
            return {"status": 1}

    monkeypatch.setattr(_signer.requests, "get",
                        lambda *a, **k: BadResponse())
    assert Signer.reverse_geocode("40.0409", "116.3185") == ""
    assert Signer.reverse_geocode("", "") == ""
