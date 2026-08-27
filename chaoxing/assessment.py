# -*- coding: utf-8 -*-
"""Read-only parser and fetcher for Chaoxing homework/exam details."""

import dataclasses
import re
from typing import Any, Dict, List
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup


class AssessmentError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class AssessmentQuestion:
    question_id: str
    question_type: str
    title: str
    options: List[str]
    metadata: Dict[str, str]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.question_id,
            "type": self.question_type,
            "title": self.title,
            "options": list(self.options),
            "metadata": dict(self.metadata),
        }


@dataclasses.dataclass(frozen=True)
class AssessmentDocument:
    title: str
    kind: str
    url: str
    questions: List[AssessmentQuestion]
    metadata: Dict[str, str]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "kind": self.kind,
            "url": self.url,
            "questions": [question.as_dict() for question in self.questions],
            "metadata": dict(self.metadata),
        }


_METADATA_KEYS = {
    "enc", "jobid", "knowledgeid", "workanswerid", "examid",
    "examrelationid", "courseid", "classid", "clazzid", "cpi",
}


def validate_assessment_url(url: str) -> str:
    """Restrict authenticated fetching to Chaoxing HTTPS origins."""
    value = str(url or "").strip()
    parts = urlsplit(value)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or not host or not (
            host == "chaoxing.com" or host.endswith(".chaoxing.com")):
        raise AssessmentError("详情地址必须是 chaoxing.com 的 HTTPS 地址")
    if parts.username or parts.password:
        raise AssessmentError("详情地址不能包含用户信息")
    return value


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _question_type(container) -> str:
    type_node = container.select_one(
        ".question-type, .newZy_TItle i, .Zy_TItle i, [data-question-type]")
    type_text = container.get("data-type") or container.get("data-question-type")
    if not type_text and type_node:
        type_text = type_node.get("data-question-type") or type_node.get_text(" ", strip=True)
    value = _clean(type_text).lower()
    if container.select_one('input[type="checkbox"]') or "多选" in value:
        return "multiple"
    if "判断" in value:
        return "judge"
    if "填空" in value:
        return "fill"
    if any(word in value for word in ("计算", "论述", "作文")):
        return "essay" if "作文" in value or "论述" in value else "calculation"
    if any(word in value for word in ("简答", "主观")):
        return "short"
    if container.select_one('input[type="radio"]') or "单选" in value:
        return "single"
    if container.select_one("textarea"):
        return "short"
    return "unknown"


def _metadata(node) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for key, value in getattr(node, "attrs", {}).items():
        normalized = str(key).lower().replace("data-", "")
        if normalized in _METADATA_KEYS and not isinstance(value, list):
            result[normalized] = _clean(value)
    for hidden in node.select('input[type="hidden"][name]'):
        name = str(hidden.get("name") or "").lower()
        if name in _METADATA_KEYS and hidden.get("value") is not None:
            result[name] = _clean(hidden.get("value"))
    return result


def parse_assessment(html: str, url: str, kind: str = "homework") -> AssessmentDocument:
    """Parse common desktop/mobile question layouts without mutating them."""
    validate_assessment_url(url)
    soup = BeautifulSoup(html or "", "html.parser")
    containers = soup.select(".TiMu, .questionLi, .question-item, [data-mid]")
    # Some layouts match both a wrapper and a nested question. Keep leaves only.
    container_ids = {id(node) for node in containers}
    leaves = [node for node in containers if not any(
        id(child) in container_ids for child in node.find_all(recursive=True))]
    questions: List[AssessmentQuestion] = []
    for index, container in enumerate(leaves, 1):
        title_node = container.select_one(
            ".Zy_TItle .clearfix, .Zy_TItle, .newZy_TItle, .question-title, .mark_name")
        title = _clean(title_node.get_text(" ", strip=True) if title_node else "")
        if not title:
            # Avoid including option text when the title selector is unknown.
            first_text = container.find(string=lambda text: _clean(text))
            title = _clean(first_text)
        options = []
        for option in container.select(
                ".Zy_ulTop li, .answerList li, .question-option, label.option"):
            text = _clean(option.get_text(" ", strip=True))
            text = re.sub(r"^[A-ZＡ-Ｚ][\.、．]\s*", "", text)
            if text and text not in options:
                options.append(text)
        question_id = _clean(
            container.get("data-mid") or container.get("data-id") or
            container.get("id") or "q%d" % index)
        questions.append(AssessmentQuestion(
            question_id=question_id,
            question_type=_question_type(container),
            title=title,
            options=options,
            metadata=_metadata(container),
        ))
    if not questions:
        raise AssessmentError("未能从详情页识别题目，页面结构可能已变化")
    title = _clean(soup.title.get_text(" ", strip=True) if soup.title else "")
    return AssessmentDocument(
        title=title, kind=str(kind or "homework"), url=url,
        questions=questions, metadata=_metadata(soup),
    )


class AssessmentFetcher:
    """Use an already authenticated Chaoxing client for one read-only GET."""

    def __init__(self, client):
        self.client = client

    def fetch(self, url: str, kind: str = "homework") -> AssessmentDocument:
        safe_url = validate_assessment_url(url)
        try:
            response = self.client.session.get(
                safe_url, timeout=self.client.timeout,
                headers={"Referer": "https://i.chaoxing.com/"})
            response.raise_for_status()
        except requests.RequestException as exc:
            raise AssessmentError("读取详情失败：%s" % exc)
        final_url = validate_assessment_url(response.url or safe_url)
        return parse_assessment(response.text, final_url, kind)
