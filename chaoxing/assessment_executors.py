# -*- coding: utf-8 -*-
"""Executor that prepares an assessment draft without submitting it."""

from typing import Any, Callable, Dict, Optional

from .ai_models import ModelClientError
from .answering import DecisionStatus
from .assessment import AssessmentError, AssessmentFetcher
from .worker import ExecutionContext, ExecutorRegistry, NeedsConfirmation, TaskFailed


AccountProvider = Callable[[str], Dict[str, Any]]
DecisionProvider = Callable[[str], Optional[Any]]
FetcherFactory = Callable[[Any], AssessmentFetcher]


class AssessmentExecutors:
    def __init__(self, account_provider: AccountProvider,
                 decision_provider: DecisionProvider,
                 fetcher_factory: FetcherFactory = AssessmentFetcher):
        self.account_provider = account_provider
        self.decision_provider = decision_provider
        self.fetcher_factory = fetcher_factory

    def register(self, registry: ExecutorRegistry) -> None:
        registry.register("assessment_prepare", self.prepare)

    def prepare(self, context: ExecutionContext) -> Dict[str, Any]:
        account = self.account_provider(context.order["account_id"])
        if not account or not account.get("client"):
            raise TaskFailed("账号当前未登录，请重新登录后恢复订单",
                             "ACCOUNT_NOT_LOGGED_IN")
        payload = context.item.get("payload") or {}
        url = str(payload.get("url") or "").strip()
        kind = str(payload.get("assessmentKind") or payload.get("kind") or "homework")
        if kind not in {"homework", "exam"}:
            raise TaskFailed("未知的测评类型", "INVALID_ASSESSMENT_KIND")
        if not url:
            raise TaskFailed("任务缺少详情地址", "INVALID_ASSESSMENT_PAYLOAD")
        engine = self.decision_provider(context.order["account_id"])
        if engine is None:
            raise NeedsConfirmation(
                "主模型和复核模型尚未配置",
                {"requires": "ai_models", "assessmentKind": kind})
        try:
            document = self.fetcher_factory(account["client"]).fetch(url, kind)
            answers = []
            requires_review = kind == "exam"
            course_id = str(payload.get("courseId") or "")
            for index, question in enumerate(document.questions):
                context.raise_if_stopped()
                decision = engine.decide(
                    question.as_dict(), course_id=course_id,
                    source_kind=kind, source_ref=document.url)
                row = {
                    "questionId": question.question_id,
                    "questionType": question.question_type,
                    "answer": decision.answer,
                    "status": decision.status.value,
                    "confidence": decision.confidence,
                    "reason": decision.reason,
                    "evidence": decision.evidence,
                }
                answers.append(row)
                requires_review = requires_review or decision.status == DecisionStatus.REVIEW
                context.checkpoint(
                    "assessment.question_decided", index=index,
                    total=len(document.questions), questionId=question.question_id,
                    status=decision.status.value, confidence=decision.confidence)
        except ModelClientError as exc:
            raise NeedsConfirmation("模型调用失败，需要本地处理：%s" % exc,
                                    {"requires": "local_review", "url": url})
        except AssessmentError as exc:
            raise TaskFailed(str(exc), "ASSESSMENT_READ_ERROR")
        draft = {
            "assessment": document.as_dict(),
            "answers": answers,
            "requiresLocalReview": requires_review,
            "submitAllowed": False,
        }
        if requires_review:
            message = "考试答案已生成，提交前必须本地确认" if kind == "exam" else \
                "部分答案需要本地确认"
            raise NeedsConfirmation(message, draft)
        return draft
