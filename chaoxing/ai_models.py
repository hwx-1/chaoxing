# -*- coding: utf-8 -*-
"""OpenAI-compatible single-question provider for dual-model decisions."""

import json
import re
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import requests

from .answering import ModelAnswer
from .question_bank import NormalizedQuestion


class ModelClientError(Exception):
    pass


SYSTEM_PROMPT = """你是答题模型之一。独立判断题目，不要迎合任何候选答案。
只输出 JSON 对象：{"answer":...,"confidence":0到1}。
single/judge 的 answer 为一个选项下标数组，例如 [1]；
multiple 为多个选项下标数组；fill 为字符串数组；
short/calculation/essay 为答案字符串。不要输出解释或 Markdown。"""


class OpenAICompatibleModel:
    def __init__(self, base_url: str, api_key: str, model: str, *,
                 timeout: int = 60, session: Optional[requests.Session] = None):
        base_url = str(base_url or "").rstrip("/")
        self._validate_url(base_url)
        self.url = base_url + "/chat/completions"
        self.api_key = str(api_key or "")
        self.model = str(model or "")
        self.timeout = max(5, min(int(timeout), 300))
        self.session = session or requests.Session()

    def available(self) -> bool:
        return bool(self.api_key and self.model)

    def __call__(self, question: NormalizedQuestion,
                 bank_hint: Optional[Any] = None) -> ModelAnswer:
        if not self.available():
            raise ModelClientError("model API key or model name is missing")
        user_payload: Dict[str, Any] = {
            "type": question.question_type,
            "title": question.stem,
            "options": question.options,
        }
        if bank_hint is not None:
            user_payload["untrustedCandidate"] = bank_hint
            user_payload["candidateInstruction"] = \
                "候选答案仅供核对，必须独立推理，错误时不要采用。"
        try:
            response = self.session.post(
                self.url,
                json={
                    "model": self.model,
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": json.dumps(
                            user_payload, ensure_ascii=False)},
                    ],
                },
                headers={
                    "Authorization": "Bearer %s" % self.api_key,
                    "Content-Type": "application/json",
                }, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ModelClientError("model request failed: %s" % exc)
        if response.status_code != 200:
            raise ModelClientError("model HTTP %s" % response.status_code)
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelClientError("model response format is invalid")
        payload = self._parse_json_object(content)
        answer = self._normalize_answer(question.question_type,
                                        payload.get("answer"))
        try:
            confidence = float(payload.get("confidence"))
        except (TypeError, ValueError):
            confidence = 0.0
        return ModelAnswer(answer=answer,
                           confidence=max(0.0, min(confidence, 1.0)),
                           model_name=self.model)

    @staticmethod
    def _parse_json_object(content: Any) -> Dict[str, Any]:
        text = str(content or "").strip()
        try:
            payload = json.loads(text)
        except ValueError:
            match = re.search(r"\{.*\}", text, re.S)
            if not match:
                raise ModelClientError("model did not return a JSON object")
            try:
                payload = json.loads(match.group(0))
            except ValueError:
                raise ModelClientError("model returned invalid JSON")
        if not isinstance(payload, dict) or "answer" not in payload:
            raise ModelClientError("model JSON is missing answer")
        return payload

    @staticmethod
    def _normalize_answer(question_type: str, answer: Any) -> Any:
        if question_type in {"single", "judge"}:
            values = answer if isinstance(answer, list) else [answer]
            try:
                return [int(values[0])]
            except (IndexError, TypeError, ValueError):
                raise ModelClientError("single/judge answer must be an option index")
        if question_type == "multiple":
            if not isinstance(answer, list):
                raise ModelClientError("multiple answer must be an index array")
            try:
                return sorted({int(value) for value in answer})
            except (TypeError, ValueError):
                raise ModelClientError("multiple answer contains invalid index")
        if question_type == "fill":
            values = answer if isinstance(answer, list) else [answer]
            return [str(value) for value in values]
        return str(answer or "").strip()

    @staticmethod
    def _validate_url(base_url: str) -> None:
        parts = urlsplit(base_url)
        local_hosts = {"127.0.0.1", "localhost", "::1"}
        if parts.scheme == "https" and parts.netloc:
            return
        if parts.scheme == "http" and parts.hostname in local_hosts:
            return
        raise ValueError("model base URL must use HTTPS (HTTP is allowed only for localhost)")
