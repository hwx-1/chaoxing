from chaoxing.redaction import stable_hash
from chaoxing.storage import Database


def test_account_database_never_stores_raw_phone(tmp_path):
    database = Database(tmp_path / "assistant.sqlite3")
    database.initialize()
    account = database.upsert_account("account-1", "13800138000", "测试账号", "uid-1")
    assert account["phone_mask"] == "138****8000"
    assert account["phone_hash"] == stable_hash("13800138000")
    raw = (tmp_path / "assistant.sqlite3").read_bytes()
    assert b"13800138000" not in raw


def test_consistent_backup_can_be_opened(tmp_path):
    source = Database(tmp_path / "assistant.sqlite3")
    source.initialize()
    source.upsert_account("account-1", "13800138000")
    destination = tmp_path / "backup.sqlite3"
    source.backup(destination)
    backup = Database(destination)
    assert backup.get_account("account-1")["phone_mask"] == "138****8000"
