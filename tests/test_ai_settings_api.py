import app as legacy
import pytest

from test_order_api import setup_client
from test_wxpusher_api import MemoryCredentialStore


@pytest.fixture(autouse=True)
def clean_legacy_accounts():
    yield
    legacy._accounts.clear()
    legacy._current_phone = ""


def setup_ai_client(tmp_path):
    client, runtime = setup_client(tmp_path)
    store = MemoryCredentialStore()
    legacy.app.extensions["xxt_credential_store"] = store
    return client, runtime, store


def test_ai_settings_are_secret_backed_and_api_keys_are_never_returned(tmp_path):
    client, runtime, store = setup_ai_client(tmp_path)
    response = client.put("/api/v2/settings/ai-models", json={
        "primary": {"baseUrl": "https://primary.example/v1",
                    "model": "primary-model", "apiKey": "sk-primary"},
        "reviewer": {"baseUrl": "https://reviewer.example/v1",
                     "model": "review-model", "apiKey": "sk-review"},
        "threshold": 0.92,
    })
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["primary"]["hasApiKey"] is True
    assert "apiKey" not in payload["primary"]
    status = client.get("/api/v2/settings/ai-models").get_json()
    assert status["configured"] is True
    assert status["threshold"] == 0.92
    assert b"sk-primary" not in runtime.database.path.read_bytes()
    assert any(value["primary"]["apiKey"] == "sk-primary"
               for value in store.values.values())


def test_updating_model_metadata_can_preserve_saved_api_keys(tmp_path):
    client, _, _ = setup_ai_client(tmp_path)
    original = {
        "primary": {"baseUrl": "https://one.example/v1",
                    "model": "p1", "apiKey": "key-p"},
        "reviewer": {"baseUrl": "https://two.example/v1",
                     "model": "r1", "apiKey": "key-r"},
    }
    assert client.put("/api/v2/settings/ai-models", json=original).status_code == 200
    response = client.put("/api/v2/settings/ai-models", json={
        "primary": {"baseUrl": "https://one.example/v1", "model": "p2"},
        "reviewer": {"baseUrl": "https://two.example/v1", "model": "r2"},
    })
    assert response.status_code == 200


def test_remote_plain_http_model_endpoint_is_rejected(tmp_path):
    client, _, _ = setup_ai_client(tmp_path)
    response = client.put("/api/v2/settings/ai-models", json={
        "primary": {"baseUrl": "http://primary.example/v1",
                    "model": "p", "apiKey": "key"},
        "reviewer": {"baseUrl": "https://reviewer.example/v1",
                     "model": "r", "apiKey": "key"},
    })
    assert response.status_code == 400
    assert "HTTPS" in response.get_json()["message"]
