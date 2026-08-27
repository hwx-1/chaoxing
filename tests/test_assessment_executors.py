from chaoxing.answering import AnswerDecision, DecisionStatus
from chaoxing.assessment import AssessmentDocument, AssessmentQuestion
from chaoxing.assessment_executors import AssessmentExecutors
from chaoxing.orders import OrderItemSpec, OrderRepository, OrderStatus
from chaoxing.storage import Database
from chaoxing.worker import ExecutorRegistry, OrderWorker


class FakeFetcher:
    def __init__(self, _client):
        pass

    def fetch(self, url, kind):
        return AssessmentDocument(
            title="测评", kind=kind, url=url,
            questions=[AssessmentQuestion(
                "q1", "single", "2+2=?", ["3", "4"], {})],
            metadata={})


class FakeEngine:
    def __init__(self, status=DecisionStatus.AUTO):
        self.status = status

    def decide(self, *_args, **_kwargs):
        return AnswerDecision(
            self.status, [1], 0.99,
            "two models agree above threshold", {"modelsAgree": True})


def setup_runtime(tmp_path, engine, kind="homework"):
    database = Database(tmp_path / "assessment.sqlite3")
    database.initialize()
    database.upsert_account("a1", "13800138000")
    repository = OrderRepository(database)
    registry = ExecutorRegistry()
    account = {"client": object()}
    AssessmentExecutors(
        lambda _account_id: account,
        lambda _account_id: engine,
        fetcher_factory=FakeFetcher,
    ).register(registry)
    repository.create_order("a1", kind, [OrderItemSpec(
        "assessment_prepare", {
            "url": "https://mooc1.chaoxing.com/work/detail",
            "assessmentKind": kind,
        })])
    return repository, registry


def test_objective_homework_can_finish_as_non_submittable_draft(tmp_path):
    repository, registry = setup_runtime(tmp_path, FakeEngine())
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.SUCCEEDED.value
    draft = result["items"][0]["result"]
    assert draft["answers"][0]["answer"] == [1]
    assert draft["submitAllowed"] is False
    assert draft["requiresLocalReview"] is False
    assert any(event["event_type"] == "assessment.question_decided"
               for event in repository.events(result["id"]))


def test_subjective_or_uncertain_homework_waits_for_confirmation(tmp_path):
    repository, registry = setup_runtime(
        tmp_path, FakeEngine(DecisionStatus.REVIEW))
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert result["items"][0]["result"]["draft"]["requiresLocalReview"] is True


def test_exam_always_waits_even_when_models_agree(tmp_path):
    repository, registry = setup_runtime(tmp_path, FakeEngine(), kind="exam")
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    draft = result["items"][0]["result"]["draft"]
    assert draft["answers"][0]["status"] == "auto"
    assert draft["submitAllowed"] is False


def test_missing_ai_configuration_waits_without_fetching(tmp_path):
    repository, registry = setup_runtime(tmp_path, None)
    result = OrderWorker(repository, registry, "worker").run_once()
    assert result["status"] == OrderStatus.WAITING_CONFIRMATION.value
    assert result["items"][0]["result"]["draft"]["requires"] == "ai_models"
