# -*- coding: utf-8 -*-
"""Persistent order worker with explicit confirmation and failure semantics."""

import dataclasses
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .orders import ItemStatus, OrderRepository, OrderStatus
from .redaction import redact_text, redact_value


class ExecutorError(Exception):
    code = "EXECUTOR_ERROR"


class UnsupportedTask(ExecutorError):
    code = "UNSUPPORTED_TASK"


class NeedsConfirmation(ExecutorError):
    code = "CONFIRMATION_REQUIRED"

    def __init__(self, message: str, draft: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.draft = draft or {}


class TaskFailed(ExecutorError):
    def __init__(self, message: str, code: str = "TASK_FAILED"):
        super().__init__(message)
        self.code = code


class TaskPaused(ExecutorError):
    code = "PAUSED_BY_USER"


@dataclasses.dataclass(frozen=True)
class ExecutionContext:
    order: Dict[str, Any]
    item: Dict[str, Any]
    worker_id: str
    stop_check: Callable[[], bool] = lambda: False
    event_sink: Callable[[str, Dict[str, Any]], None] = lambda _type, _payload: None
    checkpoint_sink: Callable[[Dict[str, Any], str], None] = \
        lambda _payload, _event_type: None

    def stopped(self) -> bool:
        return bool(self.stop_check())

    def raise_if_stopped(self) -> None:
        if self.stopped():
            raise TaskPaused("任务已请求停止")

    def emit(self, event_type: str, **payload: Any) -> None:
        self.event_sink(event_type, payload)

    def checkpoint(self, event_type: str = "item_progress", **payload: Any) -> None:
        self.checkpoint_sink(payload, event_type)


Executor = Callable[[ExecutionContext], Optional[Dict[str, Any]]]


class ExecutorRegistry:
    def __init__(self):
        self._executors: Dict[str, Executor] = {}

    def register(self, kind: str, executor: Executor) -> None:
        if not kind or not callable(executor):
            raise ValueError("kind and executor are required")
        self._executors[str(kind)] = executor

    def get(self, kind: str) -> Executor:
        try:
            return self._executors[str(kind)]
        except KeyError:
            raise UnsupportedTask("no executor registered for %s" % kind)

    def kinds(self):
        return sorted(self._executors)


class OrderWorker:
    def __init__(self, repository: OrderRepository, registry: ExecutorRegistry,
                 worker_id: str, lease_seconds: int = 120):
        self.repository = repository
        self.registry = registry
        self.worker_id = worker_id
        self.lease_seconds = max(30, int(lease_seconds))
        self.stop_check: Callable[[], bool] = lambda: False

    def run_once(self) -> Optional[Dict[str, Any]]:
        order = self.repository.claim_next(
            self.worker_id, self.lease_seconds,
            accepted_item_kinds=self.registry.kinds())
        if not order:
            return None
        return self._run_order(order)

    def _run_order(self, order: Dict[str, Any]) -> Dict[str, Any]:
        failures = 0
        succeeded = 0
        policy = order.get("policy") or {}
        continue_on_error = bool(policy.get("continueOnError", True))
        order_stop = lambda: self.stop_check() or \
            self.repository.is_cancel_requested(order["id"])

        for item in order.get("items") or []:
            if order_stop():
                if self.repository.is_cancel_requested(order["id"]):
                    return self.repository.finish_cancel(order["id"])
                return self.repository.transition_order(
                    order["id"], OrderStatus.PAUSED,
                    error_code="PAUSED_BY_USER", error_message="任务已请求停止")
            status = ItemStatus(item["status"])
            if status in {ItemStatus.SUCCEEDED, ItemStatus.SKIPPED,
                          ItemStatus.CANCELLED}:
                continue
            if item.get("requires_confirmation") and not item.get("confirmed_at"):
                self.repository.transition_item(
                    item["id"], ItemStatus.WAITING_CONFIRMATION,
                    result={"reason": "explicit submit confirmation required"})
                return self.repository.transition_order(
                    order["id"], OrderStatus.WAITING_CONFIRMATION)

            self.repository.transition_item(item["id"], ItemStatus.RUNNING)
            current_order = self.repository.get_order(order["id"], include_items=True)
            current_item = next(entry for entry in current_order["items"]
                                if entry["id"] == item["id"])
            try:
                executor = self.registry.get(item["kind"])
                result = executor(ExecutionContext(
                    order=current_order, item=current_item,
                    worker_id=self.worker_id,
                    stop_check=order_stop,
                    event_sink=lambda event_type, payload: self.repository.append_event(
                        order["id"], event_type, payload, item["id"]),
                    checkpoint_sink=lambda payload, event_type: self.repository.checkpoint_item(
                        item["id"], payload, event_type))) or {}
            except NeedsConfirmation as exc:
                self.repository.transition_item(
                    item["id"], ItemStatus.WAITING_CONFIRMATION,
                    result={"draft": redact_value(exc.draft)},
                    error_code=exc.code, error_message=str(exc))
                return self.repository.transition_order(
                    order["id"], OrderStatus.WAITING_CONFIRMATION)
            except ExecutorError as exc:
                if isinstance(exc, TaskPaused):
                    if self.repository.is_cancel_requested(order["id"]):
                        return self.repository.finish_cancel(order["id"])
                    self.repository.transition_item(
                        item["id"], ItemStatus.PAUSED,
                        error_code=exc.code, error_message=str(exc))
                    return self.repository.transition_order(
                        order["id"], OrderStatus.PAUSED,
                        error_code=exc.code, error_message=str(exc))
                failures += 1
                self.repository.transition_item(
                    item["id"], ItemStatus.FAILED,
                    error_code=exc.code, error_message=str(exc))
                if not continue_on_error:
                    return self.repository.transition_order(
                        order["id"], OrderStatus.FAILED,
                        error_code=exc.code, error_message=str(exc))
            except Exception as exc:
                failures += 1
                # Never persist a traceback: it may contain request data.  A
                # stable error class is enough for support diagnostics.
                self.repository.transition_item(
                    item["id"], ItemStatus.FAILED,
                    error_code="UNEXPECTED_EXECUTOR_ERROR",
                    error_message=redact_text("%s: %s" %
                                              (type(exc).__name__, exc)))
                if not continue_on_error:
                    return self.repository.transition_order(
                        order["id"], OrderStatus.FAILED,
                        error_code="UNEXPECTED_EXECUTOR_ERROR",
                        error_message=redact_text(str(exc)))
            else:
                succeeded += 1
                self.repository.transition_item(
                    item["id"], ItemStatus.SUCCEEDED, result=result)
            self.repository.renew_lease(order["id"], self.worker_id,
                                        self.lease_seconds)

        if failures and succeeded:
            final = OrderStatus.PARTIAL
        elif failures:
            final = OrderStatus.FAILED
        else:
            final = OrderStatus.SUCCEEDED
        return self.repository.transition_order(order["id"], final, result={
            "succeeded": succeeded, "failed": failures,
        })


class WorkerPool:
    """Small in-process worker pool for desktop and single-process services."""

    def __init__(self, repository: OrderRepository, registry: ExecutorRegistry,
                 worker_count: int = 4, lease_seconds: int = 120,
                 on_result: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.repository = repository
        self.registry = registry
        self.worker_count = max(1, min(int(worker_count), 16))
        self.lease_seconds = max(30, int(lease_seconds))
        self.on_result = on_result
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.RLock()
        self._threads: List[threading.Thread] = []
        self._active = set()

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._threads) and any(thread.is_alive()
                                               for thread in self._threads)

    def start(self) -> List[str]:
        with self._lock:
            if self.running:
                return []
            recovered = self.repository.pause_running_for_recovery()
            self._stop.clear()
            self._wake.set()
            self._threads = []
            for index in range(self.worker_count):
                thread = threading.Thread(
                    target=self._run, args=(index,), daemon=True,
                    name="xxt-worker-%d" % (index + 1))
                self._threads.append(thread)
                thread.start()
            return recovered

    def wake(self) -> None:
        self._wake.set()

    def stop(self, timeout: float = 10.0) -> bool:
        self._stop.set()
        self._wake.set()
        deadline = time.time() + max(0.0, timeout)
        for thread in list(self._threads):
            thread.join(max(0.0, deadline - time.time()))
        with self._lock:
            stopped = not any(thread.is_alive() for thread in self._threads)
            if stopped:
                self._threads = []
            return stopped

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "workers": len([thread for thread in self._threads
                                if thread.is_alive()]),
                "activeWorkerIds": sorted(self._active),
                "supportedKinds": self.registry.kinds(),
            }

    def _run(self, index: int) -> None:
        worker_id = "pool-%d" % (index + 1)
        worker = OrderWorker(self.repository, self.registry, worker_id,
                             self.lease_seconds)
        worker.stop_check = self._stop.is_set
        while not self._stop.is_set():
            with self._lock:
                self._active.add(worker_id)
            try:
                result = worker.run_once()
            finally:
                with self._lock:
                    self._active.discard(worker_id)
            if result is not None:
                if self.on_result:
                    try:
                        self.on_result(result)
                    except Exception:
                        pass
                continue
            self._wake.wait(2.0)
            self._wake.clear()
