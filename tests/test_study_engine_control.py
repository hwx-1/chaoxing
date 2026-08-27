import pytest

from chaoxing.study import StudyEngine, StudyStopped


class DummyClient:
    timeout = 1
    sleep = 0
    session = object()


class ControlledEngine(StudyEngine):
    def __init__(self, attachments, on_event=None):
        super().__init__(DummyClient(), on_event=on_event)
        self.attachments = attachments

    def get_chapters(self, _course):
        return [{"knowledgeId": "k1", "name": "第一章", "num": 0}]

    def get_chapter_cards(self, _course, _chapter):
        return self.attachments, "u1"

    def _run_video(self, *_args, **_kwargs):
        raise StudyStopped("stop")


def test_run_returns_stopped_snapshot_without_counting_chapter_done():
    events = []
    engine = ControlledEngine([{"type": "video"}], events.append)
    result = engine.run(
        {"courseId": "c1", "clazzId": "z1"}, ["k1"],
        do_video=True, do_doc=False, do_quiz=False)
    assert result["stopped"] is True
    assert result["chaptersDone"] == 0
    assert events[-1]["type"] == "stopped"


def test_unknown_attachment_is_reported_for_manual_handling():
    events = []
    engine = ControlledEngine([{"type": "live"}], events.append)
    result = engine.run(
        {"courseId": "c1", "clazzId": "z1"}, ["k1"],
        do_video=False, do_doc=False, do_quiz=False)
    assert result["unsupported"] == 1
    assert any(event["type"] == "unsupported" for event in events)


def test_document_honors_stop_before_first_remote_mark():
    engine = StudyEngine(DummyClient())
    attachment = {
        "type": "document", "jobid": "j1", "jtoken": "token",
        "property": {"pagenum": 3, "name": "文档"},
    }
    with pytest.raises(StudyStopped):
        engine.read_document(
            {"courseId": "c1", "clazzId": "z1"}, attachment,
            {"knowledgeId": "k1"}, "u1", stop_check=lambda: True)
