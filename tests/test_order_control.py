import threading
import time

import pytest

from chaoxing.orders import (
    InvalidTransition, OrderItemSpec, OrderRepository, OrderStatus,
)
from chaoxing.storage import Database
from chaoxing.worker import ExecutorRegistry, OrderWorker


def setup_runtime(tmp_path):
    database = Database(tmp_path / "control.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    return OrderRepository(database), ExecutorRegistry()


def test_queued_order_cancels_immediately(tmp_path):
    repository, _ = setup_runtime(tmp_path)
    order = repository.create_order("a1", "study", [OrderItemSpec("long", {})])
    cancelled = repository.request_cancel(order["id"])
    assert cancelled["status"] == OrderStatus.CANCELLED.value
    assert cancelled["items"][0]["status"] == "cancelled"


def test_running_order_cooperatively_cancels(tmp_path):
    repository, registry = setup_runtime(tmp_path)
    started = threading.Event()

    def executor(context):
        started.set()
        while True:
            context.raise_if_stopped()
            time.sleep(0.01)

    registry.register("long", executor)
    order = repository.create_order("a1", "study", [OrderItemSpec("long", {})])
    worker = OrderWorker(repository, registry, "worker")
    thread = threading.Thread(target=worker.run_once)
    thread.start()
    assert started.wait(1.0)
    requested = repository.request_cancel(order["id"])
    assert requested["cancel_requested"] == 1
    thread.join(1.0)
    stored = repository.get_order(order["id"], include_items=True)
    assert stored["status"] == OrderStatus.CANCELLED.value
    assert stored["items"][0]["status"] == "cancelled"


def test_recovery_resume_requires_remote_verification(tmp_path):
    repository, registry = setup_runtime(tmp_path)
    registry.register("submit", lambda _context: {"ok": True})
    order = repository.create_order("a1", "homework", [OrderItemSpec("submit", {})])
    repository.claim_next("dead", accepted_item_kinds=["submit"])
    repository.pause_running_for_recovery()
    with pytest.raises(InvalidTransition, match="remote state"):
        repository.resume_order(order["id"])
    resumed = repository.resume_order(order["id"], verified_remote_state=True)
    assert resumed["status"] == OrderStatus.QUEUED.value
    assert resumed["items"][0]["status"] == "queued"
