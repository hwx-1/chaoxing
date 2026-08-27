from chaoxing.question_bank import QuestionBank, normalize_question
from chaoxing.storage import Database


def setup_bank(tmp_path):
    database = Database(tmp_path / "questions.sqlite3")
    database.initialize()
    return QuestionBank(database), database


def test_question_normalization_removes_markup_number_and_option_labels():
    normalized = normalize_question({
        "type": "单选题",
        "title": "<b>1.</b>  中国的首都是？",
        "options": ["A. 北京", "B、上海"],
    })
    assert normalized.question_type == "single"
    assert normalized.stem == "中国的首都是?"
    assert normalized.options == ["北京", "上海"]


def test_verified_exact_answer_has_consensus(tmp_path):
    bank, _ = setup_bank(tmp_path)
    question = bank.observe({"type": "judge", "title": "天空是蓝色", "options": ["正确", "错误"]})
    bank.record_answer(question.id, [0], source="manual", confidence=1,
                       verified=True)
    consensus = bank.consensus(question.id)
    assert consensus.found and consensus.verified
    assert consensus.answer == [0]


def test_conflicting_answers_are_never_consensus(tmp_path):
    bank, _ = setup_bank(tmp_path)
    question = bank.observe({"type": "single", "title": "题目", "options": ["甲", "乙"]})
    bank.record_answer(question.id, [0], source="manual", confidence=1, verified=True)
    bank.record_answer(question.id, [1], source="platform", confidence=1, verified=True)
    consensus = bank.consensus(question.id)
    assert consensus.found is False
    assert consensus.conflict is True


def test_fuzzy_match_preserves_course_independent_question_bank(tmp_path):
    bank, database = setup_bank(tmp_path)
    original = bank.observe({
        "type": "single", "title": "中华人民共和国首都是哪里?",
        "options": ["北京", "上海"],
    }, course_id="course-a")
    bank.record_answer(original.id, [0], source="manual", confidence=1, verified=True)
    matches = bank.fuzzy({
        "type": "single", "title": "中华人民共和国的首都是哪里?",
        "options": ["北京", "上海"],
    })
    assert matches[0].score > 0.9
    assert matches[0].consensus.answer == [0]
    occurrence = database.fetchone("SELECT * FROM question_occurrences")
    assert occurrence["course_hash"] != "course-a"
