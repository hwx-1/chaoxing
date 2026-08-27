from chaoxing import parsers
from chaoxing.study import StudyEngine


def test_course_parser_replay_shape():
    html = """
    <div class="course clearfix" courseId="101" clazzId="202" personId="303">
      <h3><a title="高等数学">高等数学</a></h3>
    </div>
    """
    assert parsers.parse_course_list_html(html) == [{
        "courseId": "101", "clazzId": "202", "cpi": "303", "name": "高等数学",
    }]


def test_task_parser_replay_shape():
    html = """
    <ul><li><a href="/mooc-ans/mooc2/work/view?id=1">
      <span class="overHidden2">第一次作业</span>
      <span class="status">未完成</span><span class="time">截止 2030-01-01</span>
    </a></li></ul>
    """
    tasks = parsers.parse_task_list_html(html, "https://mooc1.chaoxing.com/list")
    assert tasks[0]["title"] == "第一次作业"
    assert tasks[0]["status"] == "未完成"
    assert tasks[0]["url"].startswith("https://mooc1.chaoxing.com/")


def test_course_navigation_context_and_work_url_params():
    html = """
    <input id="courseid" value="101"><input id="clazzid" value="202">
    <input id="cpi" value="303"><input id="enc" value="secret-enc">
    <input id="heardUt" value="s">
    """
    context = parsers.parse_course_context(html)
    assert context == {"courseId": "101", "clazzId": "202", "cpi": "303",
                       "enc": "secret-enc", "ut": "s"}
    url = parsers.ensure_course_params(
        "https://mooc1.chaoxing.com/mooc2/work/list", context)
    assert "enc=secret-enc" in url and "ut=s" in url


def test_chapter_parser_replay_shape():
    engine = object.__new__(StudyEngine)
    html = """
    <div class="chapter_item" id="cur123">
      <span class="clicktitle" title="1.1 绪论">1.1 绪论</span>
      <span class="catalog_state">待完成任务点</span>
    </div>
    """
    chapters = engine._parse_chapters(html)
    assert chapters[0]["knowledgeId"] == "123"
    assert chapters[0]["finished"] is False
