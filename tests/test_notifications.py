from chaoxing.notifications import Notification, NotificationService, WxPusherClient
from chaoxing.storage import Database


class FakeResponse:
    status_code = 200
    text = "ok"

    @staticmethod
    def json():
        return {"code": 1000, "msg": "处理成功", "data": [{"messageId": 42}]}


class FakeSession:
    def __init__(self):
        self.payload = None

    def post(self, endpoint, json, timeout):
        self.payload = json
        return FakeResponse()


def test_wxpusher_delivery_is_recorded_without_token(tmp_path):
    database = Database(tmp_path / "notify.sqlite3")
    database.initialize()
    session = FakeSession()
    client = WxPusherClient("AT_secret", ["UID_123456789"], session=session)
    service = NotificationService(database, client)
    result = service.publish(Notification(
        "order_finished", "任务完成", "订单已经完成", order_id=None))
    assert result.success
    assert result.message_id == "42"
    row = database.fetchone("SELECT * FROM notification_deliveries")
    assert row["status"] == "delivered"
    assert "AT_secret" not in str(row)
    assert row["recipient_mask"] == "UID_***6789"
    assert session.payload["appToken"] == "AT_secret"


def test_disabled_event_does_not_send(tmp_path):
    database = Database(tmp_path / "notify.sqlite3")
    database.initialize()
    client = WxPusherClient("AT_secret", ["UID_123456789"], session=FakeSession())
    service = NotificationService(database, client)
    assert service.publish(Notification("progress", "进度", "50%")) is None
