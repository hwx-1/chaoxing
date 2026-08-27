import app as legacy

from chaoxing.notifications import DeliveryResult

from test_order_api import setup_client


class MemoryCredentialStore:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = dict(value)

    def delete(self, key):
        self.values.pop(key, None)


class FakeWxPusherClient:
    sent = []

    def __init__(self, app_token, uids, **_kwargs):
        self.app_token = app_token
        self.uids = list(uids)

    def send(self, notification, **_kwargs):
        self.sent.append(notification)
        return DeliveryResult(True, message_id="fake-message")


def setup_wx_client(tmp_path, monkeypatch):
    client, runtime = setup_client(tmp_path)
    store = MemoryCredentialStore()
    legacy.app.extensions["xxt_credential_store"] = store
    FakeWxPusherClient.sent = []
    monkeypatch.setattr(legacy, "WxPusherClient", FakeWxPusherClient)
    return client, runtime, store


def test_wxpusher_config_is_stored_only_in_credential_store(tmp_path, monkeypatch):
    client, runtime, store = setup_wx_client(tmp_path, monkeypatch)
    response = client.put("/api/v2/settings/wxpusher", json={
        "appToken": "AT_private", "uids": ["UID_123456789"],
    })
    assert response.status_code == 200
    assert response.get_json()["uids"] == ["UID_***6789"]
    status = client.get("/api/v2/settings/wxpusher").get_json()
    assert status["configured"] is True
    assert b"AT_private" not in runtime.database.path.read_bytes()
    assert any(value["appToken"] == "AT_private" for value in store.values.values())


def test_wxpusher_test_message_uses_saved_secret(tmp_path, monkeypatch):
    client, _, _ = setup_wx_client(tmp_path, monkeypatch)
    client.put("/api/v2/settings/wxpusher", json={
        "appToken": "AT_private", "uids": ["UID_123456789"],
    })
    response = client.post("/api/v2/settings/wxpusher/test")
    assert response.status_code == 200
    assert response.get_json()["messageId"] == "fake-message"
    assert FakeWxPusherClient.sent[-1].event_type == "test"


def test_completed_order_triggers_default_notification(tmp_path, monkeypatch):
    client, runtime, _ = setup_wx_client(tmp_path, monkeypatch)
    client.put("/api/v2/settings/wxpusher", json={
        "appToken": "AT_private", "uids": ["UID_123456789"],
    })
    client.post("/api/v2/orders", json={
        "kind": "query", "items": [{"kind": "query_courses", "payload": {}}],
    })
    response = client.post("/api/v2/worker/tick")
    assert response.get_json()["order"]["status"] == "succeeded"
    assert FakeWxPusherClient.sent[-1].event_type == "order_finished"
    row = runtime.database.fetchone("SELECT * FROM notification_deliveries")
    assert row["status"] == "delivered"
