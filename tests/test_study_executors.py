import threading

from chaoxing.orders import OrderItemSpec, OrderRepository, OrderStatus
from chaoxing.storage import Database
from chaoxing.study_executors import StudyExecutors
from chaoxing.worker import ExecutorRegistry, OrderWorker


class FakeClient:
    def get_courses(self):
        return [{"courseId": "101", "clazzId": "202", "name": "课程"}]


class FakeEngine:
    def __init__(self, _client, on_event=None):
        self.on_event = on_event

    def run(self, _course, knowledge_ids, **_kwargs):
        self.on_event({"type": "chapter_start", "name": "第一章"})
        self.on_event({"type": "video_progress", "name": "视频",
                       "played": 30, "duration": 100})
        stats = {"chaptersDone": 1, "chaptersTotal": 1, "videos": 1,
                 "docs": 0, "quizzes": 0, "unsupported": 0, "errors": 0}
        self.on_event({"type": "done", "stats": stats})
        return dict(stats, stopped=False)


class MissingAnswerer:
    @staticmethod
    def available():
        return False


def setup_runtime(tmp_path, engine_factory=FakeEngine, answerer=None):
    database = Database(tmp_path / "study.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    repository = OrderRepository(database)
    registry = ExecutorRegistry()
    account = {"client": FakeClient(), "courses": FakeClient().get_courses()}
    StudyExecutors(lambda _account_id: account,
                   answerer_provider=lambda _account_id: answerer,
                   engine_factory=engine_factory).register(registry)
    return repository, registry


def test_study_chapter_persists_progress_and_result(tmp_path):
    repository, registry = setup_runtime(tmp_path)
    order = repository.create_order("a1", "study", [
        OrderItemSpec("study_chapter", {
            "courseId": "101", "clazzId": "202", "knowledgeId": "k1",
            "doVideo": True, "doDoc": True, "doQuiz": False,
        }),
    ])
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.SUCCEEDED.value
    item = result["items"][0]
    assert item["result"]["stats"]["videos"] == 1
    events = repository.events(order["id"])
    assert any(event["event_type"] == "study.video_progress" for event in events)
    assert any(event["event_type"] == "study.checkpoint" for event in events)


def test_quiz_without_models_waits_for_local_configuration(tmp_path):
    repository, registry = setup_runtime(tmp_path, answerer=MissingAnswerer())
    repository.create_order("a1", "study", [
        OrderItemSpec("study_chapter", {
            "courseId": "101", "clazzId": "202", "knowledgeId": "k1",
            "doQuiz": True,
        }),
    ])
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert result["items"][0]["error_code"] == "CONFIRMATION_REQUIRED"


def test_study_executor_cooperates_with_stop_request(tmp_path):
    started = threading.Event()

    class StopEngine(FakeEngine):
        def run(self, _course, _knowledge_ids, stop_check=None, **_kwargs):
            started.set()
            while not stop_check():
                threading.Event().wait(0.01)
            return {"stopped": True, "errors": 0}

    repository, registry = setup_runtime(tmp_path, engine_factory=StopEngine)
    order = repository.create_order("a1", "study", [
        OrderItemSpec("study_chapter", {
            "courseId": "101", "clazzId": "202", "knowledgeId": "k1",
        }),
    ])
    worker = OrderWorker(repository, registry, "worker")
    stop = threading.Event()
    worker.stop_check = stop.is_set
    thread = threading.Thread(target=worker.run_once)
    thread.start()
    assert started.wait(1.0)
    stop.set()
    thread.join(1.0)
    stored = repository.get_order(order["id"], include_items=True)
    assert stored["status"] == OrderStatus.PAUSED.value
    assert stored["items"][0]["status"] == "paused"
