from app import app


def test_legacy_web_entry_still_starts_without_accounts():
    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/api/status").get_json()["loggedIn"] is False
    assert client.get("/api/courses").status_code == 401
    assert client.get("/api/study/sessions").status_code == 200
