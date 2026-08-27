# -*- coding: utf-8 -*-
"""Persistent chapter-study executor with progress checkpoints."""

from typing import Any, Callable, Dict, Optional, Tuple

import requests

from .study import StudyEngine, StudyError
from .worker import (
    ExecutionContext, ExecutorRegistry, NeedsConfirmation, TaskFailed,
    TaskPaused,
)


AccountProvider = Callable[[str], Dict[str, Any]]
AnswererProvider = Callable[[str], Any]
EngineFactory = Callable[..., StudyEngine]


class StudyExecutors:
    CHECKPOINT_EVENTS = {
        "chapter_start", "video_start", "video_progress", "video_done",
        "doc_start", "doc_progress", "doc_done", "quiz_start",
        "quiz_questions", "quiz_done", "chapter_done", "done", "stopped",
    }

    def __init__(self, account_provider: AccountProvider,
                 answerer_provider: Optional[AnswererProvider] = None,
                 engine_factory: EngineFactory = StudyEngine):
        self.account_provider = account_provider
        self.answerer_provider = answerer_provider or (lambda _account_id: None)
        self.engine_factory = engine_factory

    def register(self, registry: ExecutorRegistry) -> None:
        registry.register("study_chapter", self.chapter)

    def _account_course(self, context: ExecutionContext) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        account = self.account_provider(context.order["account_id"])
        if not account or not account.get("client"):
            raise TaskFailed("账号当前未登录，请重新登录后恢复订单",
                             "ACCOUNT_NOT_LOGGED_IN")
        payload = context.item.get("payload") or {}
        course_id = str(payload.get("courseId") or "")
        clazz_id = str(payload.get("clazzId") or "")
        course = next((entry for entry in account.get("courses") or []
                       if str(entry.get("courseId")) == course_id and
                       (not clazz_id or str(entry.get("clazzId")) == clazz_id)), None)
        if course is None:
            account["courses"] = account["client"].get_courses()
            course = next((entry for entry in account["courses"]
                           if str(entry.get("courseId")) == course_id and
                           (not clazz_id or str(entry.get("clazzId")) == clazz_id)), None)
        if course is None:
            raise TaskFailed("课程不存在或已从账号中移除", "COURSE_NOT_FOUND")
        return account, course

    def chapter(self, context: ExecutionContext) -> Dict[str, Any]:
        account, course = self._account_course(context)
        payload = context.item.get("payload") or {}
        knowledge_id = str(payload.get("knowledgeId") or "")
        if not knowledge_id:
            raise TaskFailed("章节任务缺少 knowledgeId", "INVALID_STUDY_PAYLOAD")
        do_quiz = bool(payload.get("doQuiz", False))
        answerer = self.answerer_provider(context.order["account_id"])
        if do_quiz and (answerer is None or not answerer.available()):
            raise NeedsConfirmation(
                "章节包含自动测验，但主模型和复核模型尚未配置",
                {"knowledgeId": knowledge_id, "requires": "ai_models"})

        last_stats: Dict[str, Any] = {}
        event_count = 0

        def on_event(event):
            nonlocal last_stats, event_count
            event_count += 1
            event_type = str(event.get("type") or "log")
            data = {key: value for key, value in event.items() if key != "type"}
            if isinstance(data.get("stats"), dict):
                last_stats = dict(data["stats"])
            context.emit("study.%s" % event_type, **data)
            if event_type in self.CHECKPOINT_EVENTS:
                checkpoint = {"event": event_type, "knowledgeId": knowledge_id}
                for key in ("name", "played", "duration", "page", "total", "stats"):
                    if key in data:
                        checkpoint[key] = data[key]
                context.checkpoint("study.checkpoint", **checkpoint)

        engine = self.engine_factory(account["client"], on_event=on_event)
        try:
            stats = engine.run(
                course, [knowledge_id],
                speed=float(payload.get("speed") or 1.0),
                do_video=bool(payload.get("doVideo", True)),
                do_doc=bool(payload.get("doDoc", True)),
                do_quiz=do_quiz,
                review=bool(payload.get("review", False)),
                ai_answerer=answerer,
                stop_check=context.stopped,
            ) or last_stats
        except (StudyError, requests.RequestException) as exc:
            if context.stopped():
                raise TaskPaused("章节学习已停止")
            raise TaskFailed("章节学习协议失败：%s" % exc, "STUDY_PROTOCOL_ERROR")
        if context.stopped() or stats.get("stopped"):
            raise TaskPaused("章节学习已停止")
        if int(stats.get("errors") or 0) > 0:
            raise TaskFailed("章节内有 %s 个任务点执行失败" % stats["errors"],
                             "STUDY_TASK_ERRORS")
        return {"knowledgeId": knowledge_id, "stats": stats,
                "events": event_count}
