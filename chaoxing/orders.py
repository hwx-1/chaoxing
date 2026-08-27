# -*- coding: utf-8 -*-
"""Persistent order state machine and account-aware queue coordination."""

import datetime as dt
import enum
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from .redaction import redact_text, redact_value
from .storage import Database, json_dumps, json_loads, utcnow


class OrderError(Exception):
    pass


class InvalidTransition(OrderError):
    pass


class DuplicateSubmission(OrderError):
    pass


class OrderStatus(str, enum.Enum):
    DRAFT = "draft"
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_CONFIRMATION = "waiting_confirmation"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ItemStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_CONFIRMATION = "waiting_confirmation"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


FINAL_ORDER_STATUSES: Set[OrderStatus] = {
    OrderStatus.SUCCEEDED, OrderStatus.PARTIAL, OrderStatus.FAILED,
    OrderStatus.CANCELLED,
}
ACTIVE_ORDER_STATUSES = (
    OrderStatus.RUNNING.value,
    OrderStatus.WAITING_CONFIRMATION.value,
)

ORDER_TRANSITIONS = {
    OrderStatus.DRAFT: {OrderStatus.QUEUED, OrderStatus.CANCELLED},
    OrderStatus.QUEUED: {OrderStatus.RUNNING, OrderStatus.CANCELLED},
    OrderStatus.RUNNING: {
        OrderStatus.WAITING_CONFIRMATION, OrderStatus.PAUSED,
        OrderStatus.SUCCEEDED, OrderStatus.PARTIAL, OrderStatus.FAILED,
        OrderStatus.CANCELLED,
    },
    OrderStatus.WAITING_CONFIRMATION: {
        OrderStatus.QUEUED, OrderStatus.RUNNING, OrderStatus.PAUSED, OrderStatus.CANCELLED,
        OrderStatus.FAILED,
    },
    OrderStatus.PAUSED: {
        OrderStatus.QUEUED, OrderStatus.RUNNING, OrderStatus.CANCELLED,
        OrderStatus.FAILED,
    },
}

ITEM_TRANSITIONS = {
    ItemStatus.QUEUED: {ItemStatus.RUNNING, ItemStatus.WAITING_CONFIRMATION,
                        ItemStatus.SKIPPED, ItemStatus.CANCELLED},
    ItemStatus.RUNNING: {
        ItemStatus.WAITING_CONFIRMATION, ItemStatus.PAUSED,
        ItemStatus.SUCCEEDED, ItemStatus.FAILED, ItemStatus.CANCELLED,
    },
    ItemStatus.WAITING_CONFIRMATION: {
        ItemStatus.QUEUED, ItemStatus.RUNNING, ItemStatus.PAUSED, ItemStatus.SKIPPED,
        ItemStatus.CANCELLED, ItemStatus.FAILED,
    },
    ItemStatus.PAUSED: {
        ItemStatus.QUEUED, ItemStatus.RUNNING, ItemStatus.SKIPPED,
        ItemStatus.CANCELLED, ItemStatus.FAILED,
    },
}


KIND_PRIORITIES = {
    "sign": 100,
    "exam": 60,
    "homework": 50,
    "study": 30,
    "query": 10,
}


def _enum_value(value: Any) -> str:
    return value.value if isinstance(value, enum.Enum) else str(value)


def _lease_time(seconds: int) -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)) \
        .isoformat(timespec="seconds")


@dataclass(frozen=True)
class OrderItemSpec:
    kind: str
    payload: Dict[str, Any]
    idempotency_key: Optional[str] = None
    requires_confirmation: bool = False
    priority: int = 0


class OrderRepository:
    """Database-backed state transitions.

    The repository owns transition validation so HTTP handlers and background
    workers cannot silently move a task into an impossible state.
    """

    def __init__(self, database: Database):
        self.database = database

    def create_order(self, account_id: str, kind: str,
                     items: Iterable[OrderItemSpec], *,
                     payload: Optional[Dict[str, Any]] = None,
                     policy: Optional[Dict[str, Any]] = None,
                     priority: Optional[int] = None,
                     idempotency_key: Optional[str] = None,
                     queue: bool = True) -> Dict[str, Any]:
        if not self.database.get_account(account_id):
            raise OrderError("account does not exist: %s" % account_id)
        order_id = str(uuid.uuid4())
        item_list = list(items)
        if not item_list:
            raise OrderError("an order must contain at least one item")
        now = utcnow()
        status = OrderStatus.QUEUED if queue else OrderStatus.DRAFT
        order_priority = KIND_PRIORITIES.get(kind, 0) if priority is None else int(priority)
        try:
            with self.database.transaction() as connection:
                connection.execute("""
                    INSERT INTO orders
                        (id, account_id, kind, status, priority, policy_json,
                         payload_json, idempotency_key, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (order_id, account_id, kind, status.value, order_priority,
                      json_dumps(redact_value(policy or {})),
                      json_dumps(redact_value(payload or {})), idempotency_key,
                      now, now))
                for sequence, spec in enumerate(item_list):
                    connection.execute("""
                        INSERT INTO order_items
                            (id, order_id, sequence, kind, status, priority,
                             payload_json, idempotency_key,
                             requires_confirmation, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (str(uuid.uuid4()), order_id, sequence, spec.kind,
                          ItemStatus.QUEUED.value, int(spec.priority),
                          json_dumps(redact_value(spec.payload)),
                          spec.idempotency_key,
                          1 if spec.requires_confirmation else 0, now, now))
                self._append_event(connection, order_id, None, "order_created", {
                    "kind": kind, "items": len(item_list), "queued": queue,
                })
        except Exception as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise DuplicateSubmission("duplicate idempotency key")
            raise
        return self.get_order(order_id, include_items=True)

    def get_order(self, order_id: str, include_items: bool = False) -> Optional[Dict[str, Any]]:
        row = self.database.fetchone("SELECT * FROM orders WHERE id = ?", (order_id,))
        if not row:
            return None
        result = self._decode_order(row)
        if include_items:
            items = self.database.fetchall(
                "SELECT * FROM order_items WHERE order_id = ? ORDER BY sequence",
                (order_id,))
            result["items"] = [self._decode_item(item) for item in items]
        return result

    def find_by_idempotency_key(self, key: str,
                                include_items: bool = False) -> Optional[Dict[str, Any]]:
        row = self.database.fetchone(
            "SELECT id FROM orders WHERE idempotency_key = ?", (str(key),))
        return self.get_order(row["id"], include_items=include_items) if row else None

    def list_orders(self, *, account_id: Optional[str] = None,
                    statuses: Sequence[OrderStatus] = (),
                    limit: int = 100) -> List[Dict[str, Any]]:
        clauses, params = [], []
        if account_id:
            clauses.append("account_id = ?")
            params.append(account_id)
        if statuses:
            marks = ",".join("?" for _ in statuses)
            clauses.append("status IN (%s)" % marks)
            params.extend(_enum_value(item) for item in statuses)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        params.append(max(1, min(int(limit), 1000)))
        rows = self.database.fetchall(
            "SELECT * FROM orders%s ORDER BY created_at DESC LIMIT ?" % where,
            params)
        return [self._decode_order(row) for row in rows]

    def transition_order(self, order_id: str, target: OrderStatus, *,
                         result: Optional[Dict[str, Any]] = None,
                         error_code: Optional[str] = None,
                         error_message: Optional[str] = None) -> Dict[str, Any]:
        target = OrderStatus(target)
        now = utcnow()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not row:
                raise OrderError("order does not exist: %s" % order_id)
            current = OrderStatus(row["status"])
            if target == current:
                return self._decode_order(dict(row))
            if target not in ORDER_TRANSITIONS.get(current, set()):
                raise InvalidTransition("order %s -> %s" % (current.value, target.value))
            values = {
                "status": target.value,
                "updated_at": now,
                "result_json": json_dumps(redact_value(result)) if result is not None else row["result_json"],
                "error_code": error_code,
                "error_message": redact_text(error_message or "") or None,
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "worker_id": row["worker_id"],
                "lease_expires_at": row["lease_expires_at"],
            }
            if target == OrderStatus.RUNNING and not values["started_at"]:
                values["started_at"] = now
            if target in FINAL_ORDER_STATUSES:
                values["finished_at"] = now
                values["worker_id"] = None
                values["lease_expires_at"] = None
            connection.execute("""
                UPDATE orders SET status=:status, updated_at=:updated_at,
                    result_json=:result_json, error_code=:error_code,
                    error_message=:error_message, started_at=:started_at,
                    finished_at=:finished_at, worker_id=:worker_id,
                    lease_expires_at=:lease_expires_at
                WHERE id=:id
            """, dict(values, id=order_id))
            self._append_event(connection, order_id, None, "order_status", {
                "from": current.value, "to": target.value,
                "errorCode": error_code,
            })
        return self.get_order(order_id, include_items=True)

    def claim_next(self, worker_id: str, lease_seconds: int = 120,
                   accepted_item_kinds: Optional[Sequence[str]] = None) -> Optional[Dict[str, Any]]:
        """Claim the highest-priority order whose account has no active order."""
        now = utcnow()
        lease = _lease_time(max(30, int(lease_seconds)))
        accepted = [str(kind) for kind in (accepted_item_kinds or []) if str(kind)]
        if accepted_item_kinds is not None and not accepted:
            return None
        with self.database.transaction() as connection:
            supported_clause = ""
            params = [OrderStatus.QUEUED.value]
            if accepted:
                marks = ",".join("?" for _ in accepted)
                supported_clause = """
                  AND NOT EXISTS (
                    SELECT 1 FROM order_items AS unsupported
                    WHERE unsupported.order_id = candidate.id
                      AND unsupported.status IN (?, ?, ?)
                      AND unsupported.kind NOT IN (%s)
                  )
                """ % marks
                params.extend((ItemStatus.QUEUED.value,
                               ItemStatus.PAUSED.value,
                               ItemStatus.WAITING_CONFIRMATION.value))
                params.extend(accepted)
            params.extend(ACTIVE_ORDER_STATUSES)
            row = connection.execute("""
                SELECT candidate.* FROM orders AS candidate
                WHERE candidate.status = ?
                  AND candidate.cancel_requested = 0
                %s
                  AND NOT EXISTS (
                    SELECT 1 FROM orders AS active
                    WHERE active.account_id = candidate.account_id
                      AND active.id != candidate.id
                      AND active.status IN (?, ?)
                  )
                ORDER BY candidate.priority DESC, candidate.created_at ASC
                LIMIT 1
            """ % supported_clause, params).fetchone()
            if not row:
                return None
            changed = connection.execute("""
                UPDATE orders SET status=?, worker_id=?, lease_expires_at=?,
                    started_at=COALESCE(started_at, ?), updated_at=?
                WHERE id=? AND status=?
            """, (OrderStatus.RUNNING.value, worker_id, lease, now, now,
                  row["id"], OrderStatus.QUEUED.value)).rowcount
            if changed != 1:
                return None
            self._append_event(connection, row["id"], None, "order_claimed", {
                "workerId": worker_id, "leaseSeconds": lease_seconds,
            })
        return self.get_order(row["id"], include_items=True)

    def renew_lease(self, order_id: str, worker_id: str,
                    lease_seconds: int = 120) -> bool:
        count = self.database.execute("""
            UPDATE orders SET lease_expires_at=?, updated_at=?
            WHERE id=? AND worker_id=? AND status=?
        """, (_lease_time(max(30, int(lease_seconds))), utcnow(), order_id,
              worker_id, OrderStatus.RUNNING.value))
        return count == 1

    def is_cancel_requested(self, order_id: str) -> bool:
        row = self.database.fetchone(
            "SELECT cancel_requested, status FROM orders WHERE id=?", (order_id,))
        return bool(row and (row["cancel_requested"] or
                            row["status"] == OrderStatus.CANCELLED.value))

    def request_cancel(self, order_id: str) -> Dict[str, Any]:
        now = utcnow()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            if not row:
                raise OrderError("order does not exist: %s" % order_id)
            current = OrderStatus(row["status"])
            if current in FINAL_ORDER_STATUSES:
                return self._decode_order(dict(row))
            if current == OrderStatus.RUNNING:
                connection.execute("""
                    UPDATE orders SET cancel_requested=1, updated_at=? WHERE id=?
                """, (now, order_id))
                event_type = "order_cancel_requested"
            else:
                connection.execute("""
                    UPDATE order_items SET status=?, finished_at=?, updated_at=?
                    WHERE order_id=? AND status IN (?, ?, ?)
                """, (ItemStatus.CANCELLED.value, now, now, order_id,
                      ItemStatus.QUEUED.value, ItemStatus.PAUSED.value,
                      ItemStatus.WAITING_CONFIRMATION.value))
                connection.execute("""
                    UPDATE orders SET status=?, cancel_requested=1,
                        finished_at=?, updated_at=?, worker_id=NULL,
                        lease_expires_at=NULL WHERE id=?
                """, (OrderStatus.CANCELLED.value, now, now, order_id))
                event_type = "order_cancelled"
            self._append_event(connection, order_id, None, event_type, {})
        return self.get_order(order_id, include_items=True)

    def finish_cancel(self, order_id: str, code: str = "CANCELLED_BY_USER",
                      message: str = "任务已取消") -> Dict[str, Any]:
        """Finalize a cooperative cancellation after an executor yields."""
        now = utcnow()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            if not row:
                raise OrderError("order does not exist: %s" % order_id)
            if OrderStatus(row["status"]) in FINAL_ORDER_STATUSES:
                return self._decode_order(dict(row))
            connection.execute("""
                UPDATE order_items SET status=?, error_code=?,
                    error_message=?, finished_at=?, updated_at=?,
                    worker_id=NULL, lease_expires_at=NULL
                WHERE order_id=? AND status IN (?, ?, ?, ?)
            """, (ItemStatus.CANCELLED.value, code, redact_text(message),
                  now, now, order_id, ItemStatus.QUEUED.value,
                  ItemStatus.RUNNING.value, ItemStatus.PAUSED.value,
                  ItemStatus.WAITING_CONFIRMATION.value))
            connection.execute("""
                UPDATE orders SET status=?, cancel_requested=1,
                    error_code=?, error_message=?, finished_at=?, updated_at=?,
                    worker_id=NULL, lease_expires_at=NULL WHERE id=?
            """, (OrderStatus.CANCELLED.value, code, redact_text(message),
                  now, now, order_id))
            self._append_event(connection, order_id, None, "order_cancelled", {})
        return self.get_order(order_id, include_items=True)

    def resume_order(self, order_id: str, *, verified_remote_state: bool = False) -> Dict[str, Any]:
        """Explicitly resume a paused order.

        Recovery pauses require a caller assertion that the remote state has
        been checked.  This prevents a UI from turning a crash into an
        accidental duplicate submit with a generic resume button.
        """
        now = utcnow()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            if not row:
                raise OrderError("order does not exist: %s" % order_id)
            if OrderStatus(row["status"]) != OrderStatus.PAUSED:
                raise InvalidTransition("only a paused order can resume")
            if row["error_code"] == "RECOVERY_REQUIRED" and not verified_remote_state:
                raise InvalidTransition("remote state must be verified before recovery resume")
            connection.execute("""
                UPDATE order_items SET status=?, error_code=NULL,
                    error_message=NULL, worker_id=NULL, lease_expires_at=NULL,
                    updated_at=? WHERE order_id=? AND status=?
            """, (ItemStatus.QUEUED.value, now, order_id, ItemStatus.PAUSED.value))
            connection.execute("""
                UPDATE orders SET status=?, cancel_requested=0,
                    error_code=NULL, error_message=NULL, worker_id=NULL,
                    lease_expires_at=NULL, updated_at=? WHERE id=?
            """, (OrderStatus.QUEUED.value, now, order_id))
            self._append_event(connection, order_id, None, "order_resumed",
                               {"remoteStateVerified": bool(verified_remote_state)})
        return self.get_order(order_id, include_items=True)

    def recover_expired(self) -> List[str]:
        """Pause expired work instead of retrying a possibly completed submit."""
        now = utcnow()
        recovered = []
        with self.database.transaction() as connection:
            rows = connection.execute("""
                SELECT id FROM orders
                WHERE status=? AND lease_expires_at IS NOT NULL
                  AND lease_expires_at < ?
            """, (OrderStatus.RUNNING.value, now)).fetchall()
            for row in rows:
                connection.execute("""
                    UPDATE orders SET status=?, worker_id=NULL,
                        lease_expires_at=NULL, error_code=?, error_message=?,
                        updated_at=? WHERE id=?
                """, (OrderStatus.PAUSED.value, "RECOVERY_REQUIRED",
                      "worker lease expired; verify remote state before resuming",
                      now, row["id"]))
                self._append_event(connection, row["id"], None,
                                   "order_recovery_required", {})
                recovered.append(row["id"])
        return recovered

    def pause_running_for_recovery(self) -> List[str]:
        """Pause all work left running by a previous process instance.

        A new process cannot know whether a remote submit completed before the
        crash, so startup recovery never requeues these items automatically.
        """
        now = utcnow()
        recovered = []
        with self.database.transaction() as connection:
            rows = connection.execute(
                "SELECT id FROM orders WHERE status=?",
                (OrderStatus.RUNNING.value,)).fetchall()
            for row in rows:
                connection.execute("""
                    UPDATE order_items SET status=?, error_code=?,
                        error_message=?, worker_id=NULL, lease_expires_at=NULL,
                        updated_at=?
                    WHERE order_id=? AND status=?
                """, (ItemStatus.PAUSED.value, "RECOVERY_REQUIRED",
                      "process restarted; verify remote state before resuming",
                      now, row["id"], ItemStatus.RUNNING.value))
                connection.execute("""
                    UPDATE orders SET status=?, worker_id=NULL,
                        lease_expires_at=NULL, error_code=?, error_message=?,
                        updated_at=? WHERE id=?
                """, (OrderStatus.PAUSED.value, "RECOVERY_REQUIRED",
                      "process restarted; verify remote state before resuming",
                      now, row["id"]))
                self._append_event(connection, row["id"], None,
                                   "order_recovery_required", {"startup": True})
                recovered.append(row["id"])
        return recovered

    def append_event(self, order_id: str, event_type: str,
                     payload: Optional[Dict[str, Any]] = None,
                     item_id: Optional[str] = None) -> int:
        if not self.get_order(order_id):
            raise OrderError("order does not exist: %s" % order_id)
        with self.database.transaction() as connection:
            cursor = connection.execute("""
                INSERT INTO order_events
                    (order_id, item_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (order_id, item_id, event_type,
                  json_dumps(redact_value(payload or {})), utcnow()))
            return int(cursor.lastrowid)

    def checkpoint_item(self, item_id: str, checkpoint: Dict[str, Any],
                        event_type: str = "item_progress") -> Dict[str, Any]:
        """Persist a redacted progress snapshot for a running item."""
        now = utcnow()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM order_items WHERE id=?", (item_id,)).fetchone()
            if not row:
                raise OrderError("item does not exist: %s" % item_id)
            if ItemStatus(row["status"]) != ItemStatus.RUNNING:
                raise InvalidTransition("only a running item can checkpoint")
            current = json_loads(row["result_json"]) or {}
            current["checkpoint"] = redact_value(checkpoint)
            connection.execute("""
                UPDATE order_items SET result_json=?, updated_at=? WHERE id=?
            """, (json_dumps(current), now, item_id))
            self._append_event(connection, row["order_id"], item_id,
                               event_type, checkpoint)
        item = self.database.fetchone("SELECT * FROM order_items WHERE id=?", (item_id,))
        return self._decode_item(item)

    def transition_item(self, item_id: str, target: ItemStatus, *,
                        result: Optional[Dict[str, Any]] = None,
                        error_code: Optional[str] = None,
                        error_message: Optional[str] = None) -> Dict[str, Any]:
        target = ItemStatus(target)
        now = utcnow()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM order_items WHERE id=?", (item_id,)).fetchone()
            if not row:
                raise OrderError("item does not exist: %s" % item_id)
            current = ItemStatus(row["status"])
            if target != current and target not in ITEM_TRANSITIONS.get(current, set()):
                raise InvalidTransition("item %s -> %s" % (current.value, target.value))
            started_at = row["started_at"] or (now if target == ItemStatus.RUNNING else None)
            final = target in {ItemStatus.SUCCEEDED, ItemStatus.FAILED,
                               ItemStatus.SKIPPED, ItemStatus.CANCELLED}
            connection.execute("""
                UPDATE order_items SET status=?, result_json=?, error_code=?,
                    error_message=?, updated_at=?, started_at=?, finished_at=?,
                    attempt_count=attempt_count + ?
                WHERE id=?
            """, (target.value,
                  json_dumps(redact_value(result)) if result is not None else row["result_json"],
                  error_code, redact_text(error_message or "") or None,
                  now, started_at, now if final else row["finished_at"],
                  1 if target == ItemStatus.RUNNING and current != target else 0,
                  item_id))
            self._append_event(connection, row["order_id"], item_id,
                               "item_status", {
                                   "from": current.value, "to": target.value,
                                   "errorCode": error_code,
                               })
        item = self.database.fetchone("SELECT * FROM order_items WHERE id=?", (item_id,))
        return self._decode_item(item)

    def confirm_item(self, item_id: str, note: str = "local confirmation") -> Dict[str, Any]:
        """Approve one item and requeue its order atomically.

        This is intentionally a repository operation rather than an executor
        flag: submit handlers can only run after a durable local approval.
        """
        now = utcnow()
        with self.database.transaction() as connection:
            item = connection.execute(
                "SELECT * FROM order_items WHERE id=?", (item_id,)).fetchone()
            if not item:
                raise OrderError("item does not exist: %s" % item_id)
            if ItemStatus(item["status"]) != ItemStatus.WAITING_CONFIRMATION:
                raise InvalidTransition("item is not waiting for confirmation")
            order = connection.execute(
                "SELECT * FROM orders WHERE id=?", (item["order_id"],)).fetchone()
            if not order or OrderStatus(order["status"]) != OrderStatus.WAITING_CONFIRMATION:
                raise InvalidTransition("order is not waiting for confirmation")
            connection.execute("""
                UPDATE order_items SET status=?, confirmed_at=?,
                    confirmation_note=?, updated_at=? WHERE id=?
            """, (ItemStatus.QUEUED.value, now,
                  str(redact_value(note))[:500], now, item_id))
            connection.execute("""
                UPDATE orders SET status=?, worker_id=NULL,
                    lease_expires_at=NULL, updated_at=? WHERE id=?
            """, (OrderStatus.QUEUED.value, now, item["order_id"]))
            self._append_event(connection, item["order_id"], item_id,
                               "item_confirmed", {"local": True})
        return self.get_order(item["order_id"], include_items=True)

    def events(self, order_id: str, after_id: int = 0) -> List[Dict[str, Any]]:
        rows = self.database.fetchall("""
            SELECT * FROM order_events WHERE order_id=? AND id>?
            ORDER BY id ASC
        """, (order_id, int(after_id)))
        for row in rows:
            row["payload"] = json_loads(row.pop("payload_json")) or {}
        return rows

    @staticmethod
    def _append_event(connection: Any, order_id: str, item_id: Optional[str],
                      event_type: str, payload: Dict[str, Any]) -> None:
        connection.execute("""
            INSERT INTO order_events
                (order_id, item_id, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (order_id, item_id, event_type,
              json_dumps(redact_value(payload)), utcnow()))

    @staticmethod
    def _decode_order(row: Dict[str, Any]) -> Dict[str, Any]:
        result = dict(row)
        result["policy"] = json_loads(result.pop("policy_json")) or {}
        result["payload"] = json_loads(result.pop("payload_json")) or {}
        result["result"] = json_loads(result.pop("result_json"))
        return result

    @staticmethod
    def _decode_item(row: Dict[str, Any]) -> Dict[str, Any]:
        result = dict(row)
        result["payload"] = json_loads(result.pop("payload_json")) or {}
        result["result"] = json_loads(result.pop("result_json"))
        result["requires_confirmation"] = bool(result["requires_confirmation"])
        return result
