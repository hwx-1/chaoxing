import pytest

from chaoxing.ai_models import ModelClientError, OpenAICompatibleModel
from chaoxing.question_bank import normalize_question


class FakeResponse:
    def __init__(self, content, status_code=200):
        self.content = content
        self.status_code = status_code

    def json(self):
        return {"choices": [{"message": {"content": self.content}}]}


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.request = None

    def post(self, url, json, headers, timeout):
        self.request = {"url": url, "json": json, "headers": headers,
                        "timeout": timeout}
        return self.response


def test_model_provider_parses_objective_answer_without_exposing_key():
    session = FakeSession(FakeResponse('{"answer":[1],"confidence":0.94}'))
    model = OpenAICompatibleModel(
        "https://models.example/v1", "sk-private", "model-a", session=session)
    result = model(normalize_question({
        "type": "single", "title": "2+2", "options": ["3", "4"]}), None)
    assert result.answer == [1]
    assert result.confidence == 0.94
    assert session.request["url"] == "https://models.example/v1/chat/completions"
    assert "sk-private" not in str(session.request["json"])


def test_provider_accepts_json_inside_code_fence():
    session = FakeSession(FakeResponse(
        '```json\n{"answer":[0,2],"confidence":0.91}\n```'))
    model = OpenAICompatibleModel(
        "http://localhost:11434/v1", "local", "model-b", session=session)
    result = model(normalize_question({
        "type": "multiple", "title": "选择", "options": ["A", "B", "C"]}), None)
    assert result.answer == [0, 2]


def test_subjective_answer_is_string():
    session = FakeSession(FakeResponse('{"answer":"解释内容","confidence":0.8}'))
    model = OpenAICompatibleModel(
        "https://models.example/v1", "key", "model", session=session)
    result = model(normalize_question({
        "type": "short", "title": "解释", "options": []}), None)
    assert result.answer == "解释内容"


def test_invalid_answer_shape_is_rejected():
    session = FakeSession(FakeResponse('{"answer":"A","confidence":1}'))
    model = OpenAICompatibleModel(
        "https://models.example/v1", "key", "model", session=session)
    with pytest.raises(ModelClientError):
        model(normalize_question({
            "type": "single", "title": "题", "options": ["A", "B"]}), None)


def test_remote_http_model_url_is_rejected():
    with pytest.raises(ValueError, match="HTTPS"):
        OpenAICompatibleModel("http://models.example/v1", "key", "model")
