from urllib.parse import parse_qs, urlsplit

from chaoxing.client import (
    COURSE_ENTRY, COURSE_PAGE, ChaoxingClient,
)


COURSE = {"courseId": "101", "clazzId": "202", "cpi": "303"}
COURSE_HOME = """
<html><body><nav>
  <input id="enc" value="course-enc">
  <input id="heardUt" value="s">
  <a title="作业" data-url="https://mooc1.chaoxing.com/mooc2/work/list"></a>
  <a title="考试" data-url="https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list"></a>
</nav></body></html>
"""
WORK_LIST = """
<ul><li><a href="/mooc2/work/view?id=9">
  <span class="overHidden2">第一次作业</span>
  <span class="status">未完成</span><span class="time">明天截止</span>
</a></li></ul>
"""


class FakeResponse:
    def __init__(self, text, url, status_code=200):
        self.text = text
        self.url = url
        self.status_code = status_code


class FakeSession:
    def __init__(self, course_pages):
        self.course_pages = list(course_pages)
        self.calls = []
        self.cookies = {}

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers,
                           "timeout": timeout})
        if url in {COURSE_ENTRY, COURSE_PAGE} or "mycourse/stu" in url:
            return self.course_pages.pop(0)
        if "work/list" in url:
            return FakeResponse(WORK_LIST, url)
        return FakeResponse("<html></html>", url)


def client_with_session(session):
    client = ChaoxingClient(sleep=0)
    client.session = session
    client._dump = lambda *_args: None
    return client


def test_task_lookup_enters_course_through_stucoursemiddle():
    session = FakeSession([FakeResponse(COURSE_HOME, COURSE_ENTRY)])
    homeworks, exams, errors = client_with_session(session).get_course_tasks(
        COURSE, want_work=True, want_exam=False)
    assert errors == [] and exams == []
    assert homeworks[0]["title"] == "第一次作业"
    assert session.calls[0]["url"] == COURSE_ENTRY
    assert session.calls[0]["params"] == {
        "courseid": "101", "clazzid": "202", "cpi": "303",
        "vc": "1", "ismooc2": "1", "v": "2",
    }
    work_call = session.calls[1]["url"]
    query = parse_qs(urlsplit(work_call).query)
    assert query["courseid"] == ["101"]
    assert query["clazzid"] == ["202"]
    assert query["cpi"] == ["303"]
    assert query["enc"] == ["course-enc"]
    assert query["ut"] == ["s"]


def test_invalid_entry_page_falls_back_to_prefixed_course_url():
    invalid = FakeResponse("<p>无效的参数</p>", COURSE_ENTRY)
    valid = FakeResponse(COURSE_HOME, COURSE_PAGE)
    session = FakeSession([invalid, valid])
    homeworks, _, errors = client_with_session(session).get_course_tasks(
        COURSE, want_work=True, want_exam=False)
    assert homeworks and errors == []
    assert [call["url"] for call in session.calls[:2]] == [
        COURSE_ENTRY, COURSE_PAGE]
