# -*- coding: utf-8 -*-
"""Cross-platform application configuration and data paths.

The protocol modules deliberately do not import this file.  This keeps the
network layer reusable by the CLI, desktop shell and headless service.
"""

import json
import os
import platform
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Optional


APP_NAME = "ChaoxingAssistant"


def _default_data_dir() -> Path:
    override = os.environ.get("XXT_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    system = platform.system()
    if system == "Windows":
        root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(root or Path.home()) / APP_NAME
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    root = os.environ.get("XDG_DATA_HOME")
    return Path(root).expanduser() / "chaoxing-assistant" if root else \
        Path.home() / ".local" / "share" / "chaoxing-assistant"


@dataclass(frozen=True)
class AppPaths:
    root: Path
    database: Path
    logs: Path
    backups: Path
    captures: Path
    secrets: Path

    @classmethod
    def from_root(cls, root: Path) -> "AppPaths":
        root = Path(root).expanduser().resolve()
        return cls(
            root=root,
            database=root / "assistant.sqlite3",
            logs=root / "logs",
            backups=root / "backups",
            captures=root / "captures",
            secrets=root / "secrets.enc",
        )

    @classmethod
    def defaults(cls) -> "AppPaths":
        return cls.from_root(_default_data_dir())

    def ensure(self) -> None:
        for directory in (self.root, self.logs, self.backups, self.captures):
            directory.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class AppConfig:
    paths: AppPaths
    log_retention_days: int = 30
    protocol_debug_minutes: int = 30
    request_timeout_seconds: int = 20
    worker_count: int = 4
    wxpusher_endpoint: str = "https://wxpusher.zjiecode.com/api/send/message"
    answer_confidence_threshold: float = 0.90

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "AppConfig":
        paths = AppPaths.defaults()
        config_path = Path(path) if path else paths.root / "config.local.json"
        data: Dict[str, Any] = {}
        if config_path.exists():
            with config_path.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                data = loaded
        if data.get("dataDir"):
            paths = AppPaths.from_root(Path(str(data["dataDir"])))
        config = cls(paths=paths)
        mapping = {
            "logRetentionDays": "log_retention_days",
            "protocolDebugMinutes": "protocol_debug_minutes",
            "requestTimeoutSeconds": "request_timeout_seconds",
            "workerCount": "worker_count",
            "wxpusherEndpoint": "wxpusher_endpoint",
            "answerConfidenceThreshold": "answer_confidence_threshold",
        }
        changes = {target: data[source] for source, target in mapping.items()
                   if source in data}
        config = replace(config, **changes)
        config.validate()
        return config

    def validate(self) -> None:
        if not 1 <= int(self.log_retention_days) <= 3650:
            raise ValueError("logRetentionDays must be between 1 and 3650")
        if not 1 <= int(self.protocol_debug_minutes) <= 1440:
            raise ValueError("protocolDebugMinutes must be between 1 and 1440")
        if not 1 <= int(self.request_timeout_seconds) <= 300:
            raise ValueError("requestTimeoutSeconds must be between 1 and 300")
        if not 1 <= int(self.worker_count) <= 16:
            raise ValueError("workerCount must be between 1 and 16")
        if not 0.5 <= float(self.answer_confidence_threshold) <= 1.0:
            raise ValueError("answerConfidenceThreshold must be between 0.5 and 1.0")
        if not self.wxpusher_endpoint.startswith("https://"):
            raise ValueError("wxpusherEndpoint must use HTTPS")
