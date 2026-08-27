from pathlib import Path

import pytest

from chaoxing.config import AppConfig, AppPaths


def test_paths_are_grouped_under_root(tmp_path):
    paths = AppPaths.from_root(tmp_path / "data")
    paths.ensure()
    assert paths.database.parent == paths.root
    assert paths.logs.is_dir()
    assert paths.backups.is_dir()
    assert paths.captures.is_dir()


def test_config_validation_rejects_insecure_notification_endpoint(tmp_path):
    config = AppConfig(paths=AppPaths.from_root(tmp_path),
                       wxpusher_endpoint="http://example.test")
    with pytest.raises(ValueError, match="HTTPS"):
        config.validate()
