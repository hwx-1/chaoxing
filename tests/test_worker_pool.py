import threading
import time

from chaoxing.orders import OrderItemSpec, OrderRepository, OrderStatus
from chaoxing.storage import Database
from chaoxing.worker import ExecutorRegistry, WorkerPool


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def setup_pool(tmp_path, worker_count=2):
    database = Database(tmp_path / "pool.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    database.upsert_account("a2", "13900139000")
    repository = OrderRepository(database)
    registry = ExecutorRegistry()
    pool = WorkerPool(repository, registry, worker_count=worker_count)
    return repository, registry, pool


def test_pool_runs_different_accounts_in_parallel(tmp_path):
    repository, registry, pool = setup_pool(tmp_path, worker_count=2)
    both_started = threading.Event()
    lock = threading.Lock()
    active = set()

    def executor(context):
        with lock:
            active.add(context.order["account_id"])
            if len(active) == 2:
                both_started.set()
        assert both_started.wait(1.0)
        return {"ok": True}

    registry.register("parallel", executor)
    first = repository.create_order("a1", "study", [OrderItemSpec("parallel", {})])
    second = repository.create_order("a2", "study", [OrderItemSpec("parallel", {})])
    pool.start()
    pool.wake()
    assert wait_until(lambda: repository.get_order(first["id"])["status"] == "succeeded")
    assert wait_until(lambda: repository.get_order(second["id"])["status"] == "succeeded")
    assert pool.stop()


def test_pool_stop_pauses_cooperative_long_task(tmp_path):
    repository, registry, pool = setup_pool(tmp_path, worker_count=1)
    started = threading.Event()

    def executor(context):
        started.set()
        while True:
            context.raise_if_stopped()
            time.sleep(0.01)

    registry.register("long", executor)
    order = repository.create_order("a1", "study", [OrderItemSpec("long", {})])
    pool.start()
    pool.wake()
    assert started.wait(1.0)
    assert pool.stop(timeout=2.0)
    stored = repository.get_order(order["id"], include_items=True)
    assert stored["status"] == OrderStatus.PAUSED.value
    assert stored["items"][0]["status"] == "paused"


def test_startup_recovery_never_requeues_running_submit(tmp_path):
    repository, registry, pool = setup_pool(tmp_path, worker_count=1)
    registry.register("submit", lambda _context: {"ok": True})
    order = repository.create_order("a1", "homework", [OrderItemSpec("submit", {})])
    repository.claim_next("old-process", accepted_item_kinds=["submit"])
    recovered = pool.start()
    assert recovered == [order["id"]]
    time.sleep(0.05)
    assert repository.get_order(order["id"])["status"] == OrderStatus.PAUSED.value
    assert pool.stop()


def test_unsupported_order_stays_queued_in_pool(tmp_path):
    repository, registry, pool = setup_pool(tmp_path, worker_count=1)
    registry.register("known", lambda _context: {"ok": True})
    order = repository.create_order("a1", "study", [OrderItemSpec("future_kind", {})])
    pool.start()
    pool.wake()
    time.sleep(0.05)
    assert repository.get_order(order["id"])["status"] == OrderStatus.QUEUED.value
    assert pool.stop()
