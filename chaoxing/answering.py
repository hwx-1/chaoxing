# -*- coding: utf-8 -*-
"""Question-bank and dual-model answer decision policy."""

import dataclasses
import enum
import json
from typing import Any, Callable, Dict, Optional

from .question_bank import NormalizedQuestion, QuestionBank, normalize_question


OBJECTIVE_TYPES = {"single", "multiple", "judge", "fill"}


class DecisionStatus(str, enum.Enum):
    AUTO = "auto"
    REVIEW = "review"


@dataclasses.dataclass(frozen=True)
class ModelAnswer:
    answer: Any
    confidence: float
    model_name: str = ""


@dataclasses.dataclass(frozen=True)
class AnswerDecision:
    status: DecisionStatus
    answer: Any
    confidence: float
    reason: str
    evidence: Dict[str, Any]


ModelProvider = Callable[[NormalizedQuestion, Optional[Any]], ModelAnswer]


def _canonical(answer: Any) -> str:
    if isinstance(answer, list):
        try:
            answer = sorted(answer)
        except TypeError:
            pass
    return json.dumps(answer, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


class AnswerDecisionEngine:
    def __init__(self, bank: QuestionBank, primary: ModelProvider,
                 reviewer: ModelProvider, threshold: float = 0.90,
                 fuzzy_threshold: float = 0.96):
        self.bank = bank
        self.primary = primary
        self.reviewer = reviewer
        self.threshold = max(0.5, min(float(threshold), 1.0))
        self.fuzzy_threshold = max(0.7, min(float(fuzzy_threshold), 1.0))

    def decide(self, question: Dict[str, Any], *, course_id: str = "",
               source_kind: str = "", source_ref: str = "") -> AnswerDecision:
        normalized = self.bank.observe(
            question, course_id=course_id, source_kind=source_kind,
            source_ref=source_ref)
        consensus = self.bank.consensus(normalized.id)
        objective = normalized.question_type in OBJECTIVE_TYPES
        if consensus.conflict:
            bank_hint = None
            conflict = True
        else:
            conflict = False
            bank_hint = consensus.answer if consensus.found else None
        if objective and consensus.found and consensus.verified and \
                consensus.confidence >= self.threshold:
            return AnswerDecision(
                DecisionStatus.AUTO, consensus.answer, consensus.confidence,
                "verified exact question-bank match",
                {"bank": "exact", "sources": list(consensus.sources)})

        fuzzy = self.bank.fuzzy(question, limit=1)
        fuzzy_match = fuzzy[0] if fuzzy and fuzzy[0].score >= self.fuzzy_threshold \
            and fuzzy[0].consensus.found and not fuzzy[0].consensus.conflict else None
        if bank_hint is None and fuzzy_match:
            bank_hint = fuzzy_match.consensus.answer

        primary = self.primary(normalized, bank_hint)
        reviewer = self.reviewer(normalized, bank_hint)
        primary_conf = max(0.0, min(float(primary.confidence), 1.0))
        reviewer_conf = max(0.0, min(float(reviewer.confidence), 1.0))
        agree = _canonical(primary.answer) == _canonical(reviewer.answer)
        confidence = min(primary_conf, reviewer_conf)
        evidence = {
            "primaryModel": primary.model_name,
            "primaryConfidence": primary_conf,
            "reviewerModel": reviewer.model_name,
            "reviewerConfidence": reviewer_conf,
            "modelsAgree": agree,
            "bankConflict": conflict,
            "fuzzyScore": fuzzy_match.score if fuzzy_match else None,
        }
        if bank_hint is not None:
            evidence["modelsMatchBank"] = (
                _canonical(primary.answer) == _canonical(bank_hint) and
                _canonical(reviewer.answer) == _canonical(bank_hint))

        can_auto = objective and agree and confidence >= self.threshold
        if bank_hint is not None:
            can_auto = can_auto and bool(evidence.get("modelsMatchBank"))
        if conflict:
            can_auto = False

        if agree:
            self.bank.record_answer(
                normalized.id, primary.answer, source="ai_consensus",
                confidence=confidence,
                model_name="%s+%s" % (primary.model_name, reviewer.model_name),
                verified=False, metadata={"objective": objective})

        if can_auto:
            return AnswerDecision(
                DecisionStatus.AUTO, primary.answer, confidence,
                "two models agree above threshold", evidence)
        reason = "subjective questions require local review"
        if objective and not agree:
            reason = "primary and reviewer disagree"
        elif objective and confidence < self.threshold:
            reason = "model confidence below threshold"
        elif objective and conflict:
            reason = "question bank contains conflicting answers"
        elif objective and bank_hint is not None and not evidence.get("modelsMatchBank"):
            reason = "models do not confirm question-bank answer"
        return AnswerDecision(
            DecisionStatus.REVIEW,
            primary.answer if agree else {
                "primary": primary.answer, "reviewer": reviewer.answer},
            confidence, reason, evidence)
