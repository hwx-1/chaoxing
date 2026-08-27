from chaoxing.orders import OrderItemSpec, OrderRepository, OrderStatus
from chaoxing.storage import Database
from chaoxing.worker import (
    ExecutorRegistry,
    NeedsConfirmation,
    OrderWorker,
    TaskFailed,
)


def setup_runtime(tmp_path):
    database = Database(tmp_path / "worker.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    return OrderRepository(database), ExecutorRegistry()


def test_worker_runs_batch_and_keeps_going_after_failure(tmp_path):
    repository, registry = setup_runtime(tmp_path)
    registry.register("ok", lambda context: {"done": context.item["payload"]["n"]})

    def fail(_context):
        raise TaskFailed("cannot parse", "PARSE_FAILED")

    registry.register("bad", fail)
    order = repository.create_order("a1", "homework", [
        OrderItemSpec("bad", {"n": 1}),
        OrderItemSpec("ok", {"n": 2}),
    ])
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.PARTIAL.value
    stored = repository.get_order(order["id"], include_items=True)
    assert [item["status"] for item in stored["items"]] == ["failed", "succeeded"]


def test_explicit_confirmation_blocks_executor_until_local_approval(tmp_path):
    repository, registry = setup_runtime(tmp_path)
    calls = []
    registry.register("exam_submit", lambda context: calls.append(context.item["id"]) or {"ok": True})
    order = repository.create_order("a1", "exam", [
        OrderItemSpec("exam_submit", {"examId": "1"},
                      requires_confirmation=True),
    ])
    worker = OrderWorker(repository, registry, "worker")
    waiting = worker.run_once()
    assert waiting["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert calls == []
    item = waiting["items"][0]
    repository.confirm_item(item["id"], "本地界面确认")
    finished = worker.run_once()
    assert finished["status"] == OrderStatus.SUCCEEDED.value
    assert calls == [item["id"]]


def test_executor_can_request_confirmation_after_preparing_draft(tmp_path):
    repository, registry = setup_runtime(tmp_path)

    def prepare(_context):
        raise NeedsConfirmation("low confidence", {"answer": "B", "confidence": 0.6})

    registry.register("answer", prepare)
    order = repository.create_order("a1", "homework", [
        OrderItemSpec("answer", {"questionId": "q1"}),
    ])
    waiting = OrderWorker(repository, registry, "worker").run_once()
    assert waiting["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert waiting["items"][0]["result"]["draft"]["answer"] == "B"


def test_continue_on_error_can_fail_fast(tmp_path):
    repository, registry = setup_runtime(tmp_path)

    def fail(_context):
        raise TaskFailed("network rejected", "REMOTE_REJECTED")

    registry.register("bad", fail)
    registry.register("never", lambda _context: {"unexpected": True})
    order = repository.create_order("a1", "homework", [
        OrderItemSpec("bad", {}), OrderItemSpec("never", {}),
    ], policy={"continueOnError": False})
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.FAILED.value
    stored = repository.get_order(order["id"], include_items=True)
    assert stored["items"][1]["status"] == "queued"
