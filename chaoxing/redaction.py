# -*- coding: utf-8 -*-
"""Redaction helpers for protocol captures, logs and task event payloads."""

import hashlib
import json
import re
from typing import Any, Dict, Iterable


REDACTED = "[REDACTED]"
SECRET_KEYS = {
    "password", "passwd", "pwd", "cookie", "cookies", "set-cookie",
    "authorization", "apikey", "api_key", "appToken", "apptoken",
    "token", "_token", "spt", "secret", "session", "sessionid",
    "uid", "puid", "open_id", "openid",
}
NORMALIZED_SECRET_KEYS = {
    item.replace("-", "_").lower() for item in SECRET_KEYS
}
PHONE_KEYS = {"phone", "mobile", "telephone", "tel", "username", "uname"}

_PHONE_RE = re.compile(r"(?<!\d)(1\d{10})(?!\d)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_COOKIE_RE = re.compile(
    r"(?i)(UID|_uid|fid|JSESSIONID|route|vc|uf|xxtenc)\s*=\s*([^;\s]+)")
_JSON_SECRET_RE = re.compile(
    r'(?i)(["\'](?:password|passwd|pwd|token|appToken|apiKey|authorization)'
    r'["\']\s*:\s*["\'])(.*?)(["\'])')


def stable_hash(value: Any) -> str:
    """Return a stable non-reversible identifier suitable for joins."""
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def mask_phone(value: Any) -> str:
    text = str(value or "")
    if len(text) == 11 and text.isdigit():
        return "%s****%s" % (text[:3], text[-4:])
    if len(text) <= 4:
        return "*" * len(text)
    return "%s***%s" % (text[:2], text[-2:])


def _is_secret_key(key: Any) -> bool:
    normalized = str(key).replace("-", "_").lower()
    return normalized in NORMALIZED_SECRET_KEYS


def redact_value(value: Any, key: Any = "") -> Any:
    if _is_secret_key(key):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact_value(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        normalized = str(key).replace("-", "_").lower()
        if normalized in PHONE_KEYS:
            return mask_phone(value)
        return redact_text(value, mask_phones=False)
    return value


def redact_text(text: Any, *, mask_phones: bool = True) -> str:
    result = str(text or "")
    result = _BEARER_RE.sub("Bearer " + REDACTED, result)
    result = _COOKIE_RE.sub(lambda m: "%s=%s" % (m.group(1), REDACTED), result)
    result = _JSON_SECRET_RE.sub(lambda m: m.group(1) + REDACTED + m.group(3), result)
    if mask_phones:
        result = _PHONE_RE.sub(lambda m: mask_phone(m.group(1)), result)
    return result


def redacted_json(payload: Any, *, indent: int = 2) -> str:
    return json.dumps(redact_value(payload), ensure_ascii=False, indent=indent,
                      sort_keys=True)


def redact_headers(headers: Dict[str, Any], allow: Iterable[str] = ()) -> Dict[str, str]:
    allowed = {item.lower() for item in allow}
    result = {}
    for key, value in (headers or {}).items():
        result[str(key)] = str(value) if str(key).lower() in allowed \
            else str(redact_value(value, key))
    return result
