# -*- coding: utf-8 -*-
"""Notification abstraction and WxPusher implementation."""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional

import requests

from .redaction import redact_text
from .storage import Database, utcnow


class NotificationError(Exception):
    pass


DEFAULT_EVENTS = {
    "action_required", "submission_succeeded", "task_failed", "order_finished",
}


@dataclass(frozen=True)
class Notification:
    event_type: str
    title: str
    content: str
    order_id: Optional[str] = None


@dataclass(frozen=True)
class DeliveryResult:
    success: bool
    message_id: str = ""
    message: str = ""
    raw: Optional[Dict[str, Any]] = None


class WxPusherClient:
    """Minimal standard WxPusher client using appToken + UID.

    Secrets are constructor arguments and are never written to the SQLite
    payload/event tables by this class.
    """

    def __init__(self, app_token: str, uids: Iterable[str], *,
                 endpoint: str = "https://wxpusher.zjiecode.com/api/send/message",
                 timeout: int = 15, session: Optional[requests.Session] = None):
        self.app_token = str(app_token or "").strip()
        self.uids = [str(uid).strip() for uid in uids if str(uid).strip()]
        self.endpoint = endpoint
        self.timeout = timeout
        self.session = session or requests.Session()

    def available(self) -> bool:
        return bool(self.app_token and self.uids)

    def send(self, notification: Notification, *, content_type: int = 1,
             url: str = "") -> DeliveryResult:
        if not self.available():
            raise NotificationError("WxPusher appToken or UID is not configured")
        payload: Dict[str, Any] = {
            "appToken": self.app_token,
            "summary": notification.title[:100],
            "content": notification.content,
            "contentType": int(content_type),
            "uids": self.uids,
        }
        if url:
            payload["url"] = url
        try:
            response = self.session.post(self.endpoint, json=payload,
                                         timeout=self.timeout)
        except requests.RequestException as exc:
            raise NotificationError("WxPusher request failed: %s" % exc)
        try:
            data = response.json()
        except ValueError:
            raise NotificationError(
                "WxPusher returned non-JSON response (HTTP %s)" % response.status_code)
        if response.status_code != 200 or int(data.get("code") or 0) != 1000:
            raise NotificationError("WxPusher rejected message: %s" %
                                    redact_text(data.get("msg") or response.text[:200]))
        message_id = ""
        deliveries = data.get("data") or []
        if isinstance(deliveries, list) and deliveries:
            first = deliveries[0] or {}
            message_id = str(first.get("messageId") or first.get("messageIdStr") or "")
        return DeliveryResult(True, message_id=message_id,
                              message=str(data.get("msg") or "success"), raw=data)


class NotificationService:
    def __init__(self, database: Database, client: WxPusherClient,
                 enabled_events: Optional[Iterable[str]] = None):
        self.database = database
        self.client = client
        self.enabled_events = set(enabled_events or DEFAULT_EVENTS)

    def publish(self, notification: Notification) -> Optional[DeliveryResult]:
        if notification.event_type not in self.enabled_events:
            return None
        created_at = utcnow()
        recipient_mask = ",".join(self._mask_uid(uid) for uid in self.client.uids)
        delivery_id = self._record(notification, "pending", recipient_mask,
                                   created_at=created_at)
        try:
            result = self.client.send(notification)
        except NotificationError as exc:
            self.database.execute("""
                UPDATE notification_deliveries
                SET status='failed', error_message=? WHERE id=?
            """, (redact_text(str(exc)), delivery_id))
            raise
        self.database.execute("""
            UPDATE notification_deliveries
            SET status='delivered', provider_message_id=?, delivered_at=?
            WHERE id=?
        """, (result.message_id, utcnow(), delivery_id))
        return result

    def _record(self, notification: Notification, status: str,
                recipient_mask: str, created_at: str) -> int:
        with self.database.transaction() as connection:
            cursor = connection.execute("""
                INSERT INTO notification_deliveries
                    (order_id, channel, event_type, status,
                     recipient_mask, created_at)
                VALUES (?, 'wxpusher', ?, ?, ?, ?)
            """, (notification.order_id, notification.event_type, status,
                  recipient_mask, created_at))
            return int(cursor.lastrowid)

    @staticmethod
    def _mask_uid(uid: str) -> str:
        uid = str(uid or "")
        if len(uid) <= 8:
            return "*" * len(uid)
        return "%s***%s" % (uid[:4], uid[-4:])
