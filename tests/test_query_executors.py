from chaoxing.orders import OrderItemSpec, OrderRepository, OrderStatus
from chaoxing.query_executors import QueryExecutors
from chaoxing.storage import Database
from chaoxing.worker import ExecutorRegistry, OrderWorker


class FakeClient:
    def get_courses(self):
        return [{
            "courseId": "101", "clazzId": "202", "cpi": "303",
            "name": "高等数学", "teacher": "教师", "image": "cover",
        }]

    def get_ongoing_signs(self, course_id, clazz_id):
        assert (course_id, clazz_id) == ("101", "202")
        return [{"activeId": "s1", "signStatus": "未签到"}]

    def get_course_signs(self, course_id, clazz_id):
        return [{"activeId": "s0"}, {"activeId": "s1"}]

    def get_course_tasks(self, course, want_work=True, want_exam=True):
        if want_work:
            return [{"title": "作业一", "status": "未完成"}], [], []
        return [], [{"title": "考试一", "status": "未开始"}], []


def setup_runtime(tmp_path):
    database = Database(tmp_path / "query.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    repository = OrderRepository(database)
    account = {"client": FakeClient(), "courses": []}
    registry = ExecutorRegistry()
    QueryExecutors(lambda account_id: account if account_id == "a1" else None) \
        .register(registry)
    return repository, registry, account


def test_query_course_order_runs_end_to_end(tmp_path):
    repository, registry, account = setup_runtime(tmp_path)
    order = repository.create_order("a1", "query", [
        OrderItemSpec("query_courses", {}),
    ])
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.SUCCEEDED.value
    assert result["items"][0]["result"]["courses"][0]["name"] == "高等数学"
    assert account["courses"][0]["courseId"] == "101"


def test_query_task_types_use_cached_course(tmp_path):
    repository, registry, account = setup_runtime(tmp_path)
    account["courses"] = account["client"].get_courses()
    order = repository.create_order("a1", "query", [
        OrderItemSpec("query_signs", {"courseId": "101", "clazzId": "202"}),
        OrderItemSpec("query_homeworks", {"courseId": "101", "clazzId": "202"}),
        OrderItemSpec("query_exams", {"courseId": "101", "clazzId": "202"}),
    ])
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.SUCCEEDED.value
    counts = [item["result"]["count"] for item in result["items"]]
    assert counts == [1, 1, 1]


def test_order_with_unsupported_item_is_left_queued(tmp_path):
    repository, registry, _ = setup_runtime(tmp_path)
    order = repository.create_order("a1", "study", [
        OrderItemSpec("study_video", {"courseId": "101"}),
    ])
    assert OrderWorker(repository, registry, "worker").run_once() is None
    assert repository.get_order(order["id"])["status"] == OrderStatus.QUEUED.value
