import json

from chaoxing.secrets import EncryptedFileCredentialStore


def test_encrypted_file_roundtrip_and_no_plaintext(tmp_path):
    path = tmp_path / "secrets.enc"
    store = EncryptedFileCredentialStore(path, "correct horse battery staple")
    store.set("account-1", {"phone": "13800138000", "password": "secret"})
    assert store.get("account-1")["password"] == "secret"
    raw = path.read_bytes()
    assert b"13800138000" not in raw
    assert b"secret" not in raw
    envelope = json.loads(raw.decode("utf-8"))
    assert envelope["kdf"] == "argon2id"
    assert envelope["cipher"] == "aes-256-gcm"
    store.delete("account-1")
    assert store.get("account-1") is None
