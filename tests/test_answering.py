from chaoxing.answering import (
    AnswerDecisionEngine, DecisionStatus, ModelAnswer,
)
from chaoxing.question_bank import QuestionBank
from chaoxing.storage import Database


def setup_engine(tmp_path, primary_answer, reviewer_answer,
                 primary_conf=0.95, reviewer_conf=0.96):
    database = Database(tmp_path / "answers.sqlite3")
    database.initialize()
    bank = QuestionBank(database)
    primary = lambda _question, _hint: ModelAnswer(
        primary_answer, primary_conf, "primary")
    reviewer = lambda _question, _hint: ModelAnswer(
        reviewer_answer, reviewer_conf, "reviewer")
    return bank, AnswerDecisionEngine(bank, primary, reviewer, threshold=0.9)


def objective_question():
    return {"type": "single", "title": "2+2=?", "options": ["3", "4"]}


def test_two_models_can_auto_accept_objective_answer(tmp_path):
    bank, engine = setup_engine(tmp_path, [1], [1])
    decision = engine.decide(objective_question())
    assert decision.status == DecisionStatus.AUTO
    assert decision.answer == [1]
    assert bank.exact(objective_question()).found


def test_model_disagreement_requires_review(tmp_path):
    _, engine = setup_engine(tmp_path, [0], [1])
    decision = engine.decide(objective_question())
    assert decision.status == DecisionStatus.REVIEW
    assert "disagree" in decision.reason


def test_low_confidence_requires_review(tmp_path):
    _, engine = setup_engine(tmp_path, [1], [1], primary_conf=0.7)
    decision = engine.decide(objective_question())
    assert decision.status == DecisionStatus.REVIEW
    assert "below threshold" in decision.reason


def test_subjective_answer_always_requires_review(tmp_path):
    _, engine = setup_engine(tmp_path, "解释内容", "解释内容")
    decision = engine.decide({"type": "short", "title": "解释概念", "options": []})
    assert decision.status == DecisionStatus.REVIEW
    assert "subjective" in decision.reason


def test_verified_exact_bank_answer_skips_models(tmp_path):
    calls = []
    database = Database(tmp_path / "verified.sqlite3")
    database.initialize()
    bank = QuestionBank(database)
    normalized = bank.observe(objective_question())
    bank.record_answer(normalized.id, [1], source="manual", confidence=1,
                       verified=True)
    engine = AnswerDecisionEngine(
        bank,
        lambda *_args: calls.append("primary"),
        lambda *_args: calls.append("reviewer"))
    decision = engine.decide(objective_question())
    assert decision.status == DecisionStatus.AUTO
    assert calls == []


def test_bank_conflict_blocks_auto_even_when_models_agree(tmp_path):
    bank, engine = setup_engine(tmp_path, [1], [1])
    normalized = bank.observe(objective_question())
    bank.record_answer(normalized.id, [0], source="manual", confidence=1,
                       verified=True)
    bank.record_answer(normalized.id, [1], source="platform", confidence=1,
                       verified=True)
    decision = engine.decide(objective_question())
    assert decision.status == DecisionStatus.REVIEW
    assert decision.evidence["bankConflict"] is True
