import app as legacy

from chaoxing.config import AppConfig, AppPaths
from chaoxing.foundation import ApplicationRuntime
from chaoxing.orders import ItemStatus, OrderStatus


class DummyClient:
    def get_courses(self):
        return [{"courseId": "101", "clazzId": "202", "cpi": "303",
                 "name": "测试课程", "teacher": "教师"}]


def setup_client(tmp_path):
    runtime = ApplicationRuntime.create(
        AppConfig(paths=AppPaths.from_root(tmp_path / "runtime")))
    legacy.app.extensions["xxt_runtime"] = runtime
    legacy._accounts.clear()
    legacy._accounts["13800138000"] = {
        "client": DummyClient(), "courses": [],
        "student": {"name": "测试账号", "uid": "uid-1"},
        "study": legacy._new_study(),
    }
    legacy._current_phone = "13800138000"
    return legacy.app.test_client(), runtime


def test_create_and_read_persistent_order(tmp_path):
    client, runtime = setup_client(tmp_path)
    response = client.post("/api/v2/orders", json={
        "kind": "homework",
        "idempotencyKey": "homework:1",
        "policy": {"continueOnError": True},
        "items": [{
            "kind": "answer",
            "idempotencyKey": "homework:1:q1",
            "payload": {"questionId": "q1", "apiKey": "must-redact"},
        }],
    })
    assert response.status_code == 201
    order = response.get_json()["order"]
    assert order["items"][0]["payload"]["apiKey"] == "[REDACTED]"
    detail = client.get("/api/v2/orders/%s" % order["id"])
    assert detail.status_code == 200
    listing = client.get("/api/v2/orders").get_json()["orders"]
    assert listing[0]["id"] == order["id"]
    raw = runtime.database.path.read_bytes()
    assert b"13800138000" not in raw
    assert b"must-redact" not in raw


def test_local_confirmation_api_requeues_waiting_item(tmp_path):
    client, runtime = setup_client(tmp_path)
    order = client.post("/api/v2/orders", json={
        "kind": "exam",
        "items": [{"kind": "exam_submit", "payload": {},
                   "requiresConfirmation": True}],
    }).get_json()["order"]
    claimed = runtime.orders.claim_next("test-worker")
    item_id = claimed["items"][0]["id"]
    runtime.orders.transition_item(item_id, ItemStatus.WAITING_CONFIRMATION)
    runtime.orders.transition_order(order["id"], OrderStatus.WAITING_CONFIRMATION)
    response = client.post("/api/v2/orders/%s/confirm" % order["id"], json={
        "itemId": item_id, "note": "本机确认",
    })
    assert response.status_code == 200
    confirmed = response.get_json()["order"]
    assert confirmed["status"] == OrderStatus.QUEUED.value
    assert confirmed["items"][0]["confirmed_at"]


def test_order_api_rejects_unknown_kind_and_missing_login(tmp_path):
    client, _ = setup_client(tmp_path)
    assert client.post("/api/v2/orders", json={
        "kind": "unknown", "items": [{}],
    }).status_code == 400
    legacy._accounts.clear()
    legacy._current_phone = ""
    assert client.get("/api/v2/orders").status_code == 401


def test_query_order_can_run_through_local_worker_tick(tmp_path):
    client, _ = setup_client(tmp_path)
    order = client.post("/api/v2/orders", json={
        "kind": "query",
        "items": [{"kind": "query_courses", "payload": {}}],
    }).get_json()["order"]
    response = client.post("/api/v2/worker/tick")
    assert response.status_code == 200
    completed = response.get_json()["order"]
    assert completed["id"] == order["id"]
    assert completed["status"] == "succeeded"
    assert completed["items"][0]["result"]["count"] == 1


def test_order_cancel_and_verified_resume_api(tmp_path):
    client, runtime = setup_client(tmp_path)
    queued = client.post("/api/v2/orders", json={
        "kind": "study",
        "items": [{"kind": "study_chapter", "payload": {
            "courseId": "101", "clazzId": "202", "knowledgeId": "k1",
        }}],
    }).get_json()["order"]
    cancelled = client.post("/api/v2/orders/%s/cancel" % queued["id"])
    assert cancelled.status_code == 200
    assert cancelled.get_json()["order"]["status"] == "cancelled"

    recovery = client.post("/api/v2/orders", json={
        "kind": "study",
        "items": [{"kind": "study_chapter", "payload": {
            "courseId": "101", "clazzId": "202", "knowledgeId": "k2",
        }}],
    }).get_json()["order"]
    runtime.orders.claim_next("dead", accepted_item_kinds=["study_chapter"])
    runtime.orders.pause_running_for_recovery()
    denied = client.post("/api/v2/orders/%s/resume" % recovery["id"], json={})
    assert denied.status_code == 409
    resumed = client.post("/api/v2/orders/%s/resume" % recovery["id"], json={
        "verifiedRemoteState": True,
    })
    assert resumed.status_code == 200
    assert resumed.get_json()["order"]["status"] == "queued"
