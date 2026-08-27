import datetime as dt

import pytest

from chaoxing.orders import (
    DuplicateSubmission,
    InvalidTransition,
    ItemStatus,
    OrderItemSpec,
    OrderRepository,
    OrderStatus,
)
from chaoxing.storage import Database


@pytest.fixture()
def repository(tmp_path):
    database = Database(tmp_path / "orders.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    database.upsert_account("a2", "13900139000")
    return OrderRepository(database)


def make_order(repository, account="a1", kind="study", key=None):
    return repository.create_order(
        account, kind,
        [OrderItemSpec(kind=kind, payload={"courseId": "123"},
                       idempotency_key=(key + ":item") if key else None)],
        idempotency_key=key,
    )


def test_sign_order_is_claimed_before_study(repository):
    study = make_order(repository, kind="study")
    sign = make_order(repository, kind="sign")
    claimed = repository.claim_next("worker-1")
    assert claimed["id"] == sign["id"]
    assert claimed["status"] == OrderStatus.RUNNING.value
    # Same account is serialized while the sign order is active.
    assert repository.claim_next("worker-2") is None
    repository.transition_order(sign["id"], OrderStatus.SUCCEEDED)
    assert repository.claim_next("worker-2")["id"] == study["id"]


def test_different_accounts_can_run_in_parallel(repository):
    first = make_order(repository, account="a1")
    second = make_order(repository, account="a2")
    claimed_ids = {
        repository.claim_next("worker-1")["id"],
        repository.claim_next("worker-2")["id"],
    }
    assert claimed_ids == {first["id"], second["id"]}


def test_duplicate_idempotency_key_is_rejected(repository):
    make_order(repository, key="submit:one")
    with pytest.raises(DuplicateSubmission):
        make_order(repository, key="submit:one")


def test_invalid_transition_is_rejected(repository):
    order = make_order(repository)
    with pytest.raises(InvalidTransition):
        repository.transition_order(order["id"], OrderStatus.SUCCEEDED)


def test_expired_worker_is_paused_for_remote_verification(repository):
    order = make_order(repository)
    repository.claim_next("dead-worker", lease_seconds=30)
    repository.database.execute(
        "UPDATE orders SET lease_expires_at=? WHERE id=?",
        ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1))
         .isoformat(timespec="seconds"), order["id"]),
    )
    assert repository.recover_expired() == [order["id"]]
    recovered = repository.get_order(order["id"])
    assert recovered["status"] == OrderStatus.PAUSED.value
    assert recovered["error_code"] == "RECOVERY_REQUIRED"


def test_item_transition_records_attempt_and_event(repository):
    order = make_order(repository)
    claimed = repository.claim_next("worker")
    item = claimed["items"][0]
    running = repository.transition_item(item["id"], ItemStatus.RUNNING)
    assert running["attempt_count"] == 1
    repository.transition_item(item["id"], ItemStatus.SUCCEEDED,
                               result={"password": "must-not-leak"})
    stored = repository.get_order(order["id"], include_items=True)["items"][0]
    assert stored["result"]["password"] == "[REDACTED]"
    assert any(event["event_type"] == "item_status"
               for event in repository.events(order["id"]))
