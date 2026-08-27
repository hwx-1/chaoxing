# -*- coding: utf-8 -*-
"""Shared local question bank with normalized matching and conflict detection."""

import dataclasses
import difflib
import hashlib
import html
import json
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence

from bs4 import BeautifulSoup

from .redaction import stable_hash
from .storage import Database, json_dumps, json_loads, utcnow


_SPACE_RE = re.compile(r"\s+")
_QUESTION_NUMBER_RE = re.compile(
    r"^\s*(?:第\s*\d+\s*题|[（(\[]?\d+[）)\].、:：]\s*)")
_OPTION_LABEL_RE = re.compile(r"^\s*[A-HＡ-Ｈ][.、:：)）]\s*", re.I)

TYPE_ALIASES = {
    "single": "single", "单选": "single", "单选题": "single",
    "multiple": "multiple", "多选": "multiple", "多选题": "multiple",
    "judge": "judge", "判断": "judge", "判断题": "judge",
    "fill": "fill", "填空": "fill", "填空题": "fill",
    "short": "short", "简答": "short", "简答题": "short",
    "calculation": "calculation", "计算": "calculation", "计算题": "calculation",
    "essay": "essay", "论述": "essay", "论述题": "essay",
}


def _plain_text(value: Any) -> str:
    source = html.unescape(str(value or ""))
    soup = BeautifulSoup(source, "html.parser")
    for image in soup.find_all("img"):
        image.replace_with(image.get("alt") or image.get("title") or " [图片] ")
    text = soup.get_text(" ", strip=True)
    return _SPACE_RE.sub(" ", unicodedata.normalize("NFKC", text)).strip()


def normalize_stem(value: Any) -> str:
    return _QUESTION_NUMBER_RE.sub("", _plain_text(value)).strip()


def normalize_option(value: Any) -> str:
    return _OPTION_LABEL_RE.sub("", _plain_text(value)).strip()


def normalize_type(value: Any) -> str:
    text = _plain_text(value).lower()
    return TYPE_ALIASES.get(text, text or "unknown")


@dataclasses.dataclass(frozen=True)
class NormalizedQuestion:
    id: str
    stem_hash: str
    question_type: str
    stem: str
    options: List[str]

    def as_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


def normalize_question(question: Dict[str, Any]) -> NormalizedQuestion:
    question_type = normalize_type(question.get("type"))
    stem = normalize_stem(question.get("title") or question.get("stem"))
    options = [normalize_option(option) for option in question.get("options") or []]
    fingerprint = json_dumps({"type": question_type, "stem": stem,
                              "options": options})
    question_id = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
    return NormalizedQuestion(
        id=question_id,
        stem_hash=hashlib.sha256(stem.encode("utf-8")).hexdigest(),
        question_type=question_type, stem=stem, options=options)


@dataclasses.dataclass(frozen=True)
class AnswerConsensus:
    found: bool
    answer: Any = None
    confidence: float = 0.0
    verified: bool = False
    conflict: bool = False
    sources: Sequence[str] = ()


@dataclasses.dataclass(frozen=True)
class FuzzyMatch:
    question: NormalizedQuestion
    score: float
    consensus: AnswerConsensus


class QuestionBank:
    def __init__(self, database: Database):
        self.database = database

    def observe(self, question: Dict[str, Any], *, course_id: str = "",
                source_kind: str = "", source_ref: str = "") -> NormalizedQuestion:
        normalized = normalize_question(question)
        now = utcnow()
        with self.database.transaction() as connection:
            connection.execute("""
                INSERT INTO questions
                    (id, stem_hash, question_type, normalized_stem,
                     options_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at
            """, (normalized.id, normalized.stem_hash,
                  normalized.question_type, normalized.stem,
                  json_dumps(normalized.options), now, now))
            connection.execute("""
                INSERT INTO question_occurrences
                    (question_id, course_hash, source_kind,
                     source_ref_hash, seen_at)
                VALUES (?, ?, ?, ?, ?)
            """, (normalized.id, stable_hash(course_id) if course_id else "",
                  source_kind, stable_hash(source_ref) if source_ref else "", now))
        return normalized

    def record_answer(self, question_id: str, answer: Any, *, source: str,
                      confidence: float, model_name: str = "",
                      verified: bool = False,
                      metadata: Optional[Dict[str, Any]] = None) -> int:
        if not self.database.fetchone("SELECT id FROM questions WHERE id=?",
                                      (question_id,)):
            raise ValueError("question does not exist")
        confidence = max(0.0, min(float(confidence), 1.0))
        with self.database.transaction() as connection:
            cursor = connection.execute("""
                INSERT INTO answer_records
                    (question_id, answer_json, source, confidence, model_name,
                     verified, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (question_id, json_dumps(answer), source, confidence,
                  model_name, 1 if verified else 0,
                  json_dumps(metadata or {}), utcnow()))
            return int(cursor.lastrowid)

    def consensus(self, question_id: str) -> AnswerConsensus:
        rows = self.database.fetchall("""
            SELECT answer_json, source, confidence, verified
            FROM answer_records WHERE question_id=?
            ORDER BY verified DESC, confidence DESC, id DESC
        """, (question_id,))
        if not rows:
            return AnswerConsensus(False)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row["answer_json"], []).append(row)
        if len(grouped) > 1:
            return AnswerConsensus(False, conflict=True,
                                   sources=tuple(sorted({row["source"] for row in rows})))
        answer_json, records = next(iter(grouped.items()))
        return AnswerConsensus(
            True, answer=json_loads(answer_json),
            confidence=max(float(row["confidence"]) for row in records),
            verified=any(bool(row["verified"]) for row in records),
            sources=tuple(sorted({row["source"] for row in records})),
        )

    def exact(self, question: Dict[str, Any]) -> AnswerConsensus:
        return self.consensus(normalize_question(question).id)

    def fuzzy(self, question: Dict[str, Any], limit: int = 5) -> List[FuzzyMatch]:
        target = normalize_question(question)
        rows = self.database.fetchall("""
            SELECT * FROM questions WHERE question_type=?
        """, (target.question_type,))
        matches = []
        for row in rows:
            candidate = NormalizedQuestion(
                id=row["id"], stem_hash=row["stem_hash"],
                question_type=row["question_type"], stem=row["normalized_stem"],
                options=json_loads(row["options_json"]) or [])
            if candidate.id == target.id:
                continue
            stem_score = difflib.SequenceMatcher(
                None, target.stem, candidate.stem).ratio()
            option_score = self._option_similarity(target.options, candidate.options)
            score = stem_score * 0.8 + option_score * 0.2
            if score >= 0.6:
                matches.append(FuzzyMatch(candidate, score,
                                          self.consensus(candidate.id)))
        matches.sort(key=lambda match: match.score, reverse=True)
        return matches[:max(1, min(int(limit), 50))]

    @staticmethod
    def _option_similarity(left: Sequence[str], right: Sequence[str]) -> float:
        if not left and not right:
            return 1.0
        if len(left) != len(right) or not left:
            return 0.0
        scores = [difflib.SequenceMatcher(None, a, b).ratio()
                  for a, b in zip(left, right)]
        return sum(scores) / len(scores)
