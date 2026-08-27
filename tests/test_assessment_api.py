import app as legacy
import pytest

from test_order_api import setup_client


@pytest.fixture(autouse=True)
def clean_legacy_accounts():
    yield
    legacy._accounts.clear()
    legacy._current_phone = ""


def test_manual_prepare_endpoint_creates_one_idempotent_order(tmp_path):
    client, _ = setup_client(tmp_path)
    request = {
        "kind": "homework",
        "url": "https://mooc1.chaoxing.com/mooc2/work/view?id=1",
        "title": "第一次作业",
        "idempotencyKey": "ui-request-1",
    }
    created = client.post("/api/v2/assessments/prepare", json=request)
    assert created.status_code == 201
    assert created.get_json()["order"]["items"][0]["kind"] == "assessment_prepare"
    duplicate = client.post("/api/v2/assessments/prepare", json=request)
    assert duplicate.status_code == 200
    assert duplicate.get_json()["duplicate"] is True
    assert duplicate.get_json()["order"]["id"] == created.get_json()["order"]["id"]


def test_manual_prepare_endpoint_rejects_external_url_and_missing_key(tmp_path):
    client, _ = setup_client(tmp_path)
    external = client.post("/api/v2/assessments/prepare", json={
        "kind": "exam", "url": "https://evil.example/exam",
        "idempotencyKey": "request-1",
    })
    assert external.status_code == 400
    missing_key = client.post("/api/v2/assessments/prepare", json={
        "kind": "exam", "url": "https://exam.chaoxing.com/exam",
    })
    assert missing_key.status_code == 400


def test_manual_prepare_rejects_course_from_another_account(tmp_path):
    client, _ = setup_client(tmp_path)
    legacy._accounts[legacy._current_phone]["courses"] = [{
        "courseId": "101", "clazzId": "202", "name": "课程",
    }]
    response = client.post("/api/v2/assessments/prepare", json={
        "kind": "homework",
        "url": "https://mooc1.chaoxing.com/mooc2/work/view?id=1",
        "courseId": "other", "clazzId": "202",
        "idempotencyKey": "request-2",
    })
    assert response.status_code == 403
