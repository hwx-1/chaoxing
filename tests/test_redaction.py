from chaoxing.redaction import REDACTED, mask_phone, redact_text, redact_value


def test_redacts_nested_secrets_and_phone_numbers():
    payload = {
        "password": "secret",
        "nested": {"apiKey": "sk-live", "phone": "13800138000"},
        "headers": {"Authorization": "Bearer abc.def"},
    }
    result = redact_value(payload)
    assert result["password"] == REDACTED
    assert result["nested"]["apiKey"] == REDACTED
    assert result["nested"]["phone"] == "138****8000"
    assert result["headers"]["Authorization"] == REDACTED


def test_redacts_cookie_and_json_like_text():
    source = 'Cookie: UID=12345; fid=9\n{"token":"abc","phone":"13800138000"}'
    result = redact_text(source)
    assert "12345" not in result
    assert '"token":"abc"' not in result
    assert "138****8000" in result


def test_masks_non_phone_identifier_without_disclosing_middle():
    assert mask_phone("13800138000") == "138****8000"
    assert mask_phone("abcdef") == "ab***ef"


def test_operational_course_id_is_not_mistaken_for_phone():
    assert redact_value({"courseId": "12345678901"})["courseId"] == "12345678901"
