# -*- coding: utf-8 -*-
"""Read-only order executors backed by a logged-in ChaoxingClient."""

from typing import Any, Callable, Dict, Tuple

from .worker import ExecutionContext, ExecutorRegistry, TaskFailed


AccountProvider = Callable[[str], Dict[str, Any]]


class QueryExecutors:
    def __init__(self, account_provider: AccountProvider):
        self.account_provider = account_provider

    def register(self, registry: ExecutorRegistry) -> None:
        registry.register("query_courses", self.courses)
        registry.register("query_signs", self.signs)
        registry.register("query_homeworks", self.homeworks)
        registry.register("query_exams", self.exams)

    def _account(self, context: ExecutionContext) -> Dict[str, Any]:
        account = self.account_provider(context.order["account_id"])
        if not account or not account.get("client"):
            raise TaskFailed("账号当前未登录，请重新登录后恢复订单",
                             "ACCOUNT_NOT_LOGGED_IN")
        return account

    def _course(self, context: ExecutionContext) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        account = self._account(context)
        payload = context.item.get("payload") or {}
        course_id = str(payload.get("courseId") or "")
        clazz_id = str(payload.get("clazzId") or "")
        courses = account.get("courses") or []
        course = next((item for item in courses
                       if str(item.get("courseId")) == course_id and
                       (not clazz_id or str(item.get("clazzId")) == clazz_id)), None)
        if course is None:
            courses = account["client"].get_courses()
            account["courses"] = courses
            course = next((item for item in courses
                           if str(item.get("courseId")) == course_id and
                           (not clazz_id or str(item.get("clazzId")) == clazz_id)), None)
        if course is None:
            raise TaskFailed("课程不存在或已从账号中移除", "COURSE_NOT_FOUND")
        return account, course

    def courses(self, context: ExecutionContext) -> Dict[str, Any]:
        account = self._account(context)
        courses = account["client"].get_courses()
        account["courses"] = courses
        return {"courses": [self._course_result(course) for course in courses],
                "count": len(courses)}

    def signs(self, context: ExecutionContext) -> Dict[str, Any]:
        account, course = self._course(context)
        payload = context.item.get("payload") or {}
        if payload.get("includeEnded"):
            rows = account["client"].get_course_signs(
                course["courseId"], course["clazzId"])
        else:
            rows = account["client"].get_ongoing_signs(
                course["courseId"], course["clazzId"])
        return {"course": self._course_result(course), "rows": rows,
                "count": len(rows)}

    def homeworks(self, context: ExecutionContext) -> Dict[str, Any]:
        account, course = self._course(context)
        homeworks, _, errors = account["client"].get_course_tasks(
            course, want_work=True, want_exam=False)
        return {"course": self._course_result(course), "rows": homeworks,
                "errors": errors, "count": len(homeworks)}

    def exams(self, context: ExecutionContext) -> Dict[str, Any]:
        account, course = self._course(context)
        _, exams, errors = account["client"].get_course_tasks(
            course, want_work=False, want_exam=True)
        return {"course": self._course_result(course), "rows": exams,
                "errors": errors, "count": len(exams)}

    @staticmethod
    def _course_result(course: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "courseId": str(course.get("courseId") or ""),
            "clazzId": str(course.get("clazzId") or ""),
            "name": course.get("name") or "",
            "teacher": course.get("teacher") or "",
            "image": course.get("image") or "",
        }
