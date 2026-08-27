from scripts.capture_samples import _sanitize_directory


def test_capture_replaces_known_identity_before_writing(tmp_path):
    source = tmp_path / "raw"
    source.mkdir()
    (source / "account.html").write_text(
        "姓名张三 手机13800138000 Cookie: UID=12345", encoding="utf-8")
    destination = tmp_path / "safe"
    _sanitize_directory(source, destination, {
        "张三": "[STUDENT_NAME]",
        "13800138000": "138****8000",
    })
    content = next(destination.glob("*.html")).read_text(encoding="utf-8")
    assert "张三" not in content
    assert "13800138000" not in content
    assert "12345" not in content
    assert "[STUDENT_NAME]" in content
