import pytest

from chaoxing.assessment import (
    AssessmentError, AssessmentFetcher, parse_assessment,
    validate_assessment_url,
)


HTML = """
<html><head><title>第一次作业</title></head><body>
  <input type="hidden" name="workAnswerId" value="work-1">
  <div class="TiMu" data-mid="q1" data-courseid="course-1">
    <div class="Zy_TItle"><i>单选题</i><div class="clearfix">1. 2 + 2 = ?</div></div>
    <ul class="Zy_ulTop">
      <li><input type="radio">A. 3</li>
      <li><input type="radio">B. 4</li>
    </ul>
  </div>
  <div class="TiMu" data-mid="q2" data-type="简答题">
    <div class="question-title">请解释原因</div><textarea></textarea>
  </div>
</body></html>
"""


def test_parse_common_homework_layout():
    document = parse_assessment(
        HTML, "https://mooc1.chaoxing.com/work/doHomeWorkNew", "homework")
    assert document.title == "第一次作业"
    assert [question.question_type for question in document.questions] == [
        "single", "short"]
    assert document.questions[0].options == ["3", "4"]
    assert document.questions[0].metadata["courseid"] == "course-1"
    assert document.metadata["workanswerid"] == "work-1"


@pytest.mark.parametrize("url", [
    "http://mooc1.chaoxing.com/work",
    "https://chaoxing.com.attacker.test/work",
    "https://127.0.0.1/work",
    "file:///etc/passwd",
    "https://user:password@mooc1.chaoxing.com/work",
])
def test_assessment_url_rejects_non_chaoxing_origins(url):
    with pytest.raises(AssessmentError):
        validate_assessment_url(url)


class FakeResponse:
    status_code = 200
    text = HTML
    url = "https://evil.example/redirected"

    def raise_for_status(self):
        return None


class FakeSession:
    def get(self, *_args, **_kwargs):
        return FakeResponse()


class FakeClient:
    timeout = 10
    session = FakeSession()


def test_fetcher_revalidates_redirect_destination():
    with pytest.raises(AssessmentError):
        AssessmentFetcher(FakeClient()).fetch(
            "https://mooc1.chaoxing.com/work/doHomeWorkNew")
