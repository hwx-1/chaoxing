#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Capture read-only protocol samples and emit only sanitized artifacts.

Run from the repository root:

    .venv/bin/python -m scripts.capture_samples

The password is read with ``getpass``.  Raw responses live only in an OS
temporary directory and are deleted when the command exits.
"""

import argparse
import getpass
import json
import tempfile
from datetime import datetime
from pathlib import Path

from chaoxing.client import ChaoxingClient, ChaoxingError, LoginError
from chaoxing.config import AppConfig
from chaoxing.redaction import redact_text, redacted_json, stable_hash


TEXT_SUFFIXES = {".html", ".json", ".txt", ".js", ".xml", ".err"}


def _safe_capture_name(index, source):
    prefix = source.stem.split("_", 1)[0]
    suffix = source.suffix if source.suffix in TEXT_SUFFIXES else ".txt"
    return "%03d_%s%s" % (index, prefix, suffix)


def _sanitize_directory(source: Path, destination: Path, replacements=None):
    destination.mkdir(parents=True, exist_ok=False)
    replacements = sorted((replacements or {}).items(),
                          key=lambda item: len(item[0]), reverse=True)
    manifest = []
    for index, path in enumerate(sorted(source.iterdir()), 1):
        if not path.is_file():
            continue
        target_name = _safe_capture_name(index, path)
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for private, replacement in replacements:
            if private:
                content = content.replace(private, replacement)
        sanitized = redact_text(content)
        (destination / target_name).write_text(sanitized, encoding="utf-8")
        manifest.append({
            "file": target_name,
            "kind": path.stem.split("_", 1)[0],
            "bytes": len(sanitized.encode("utf-8")),
        })
    return manifest


def capture(args):
    phone = args.phone or input("学习通手机号: ").strip()
    password = getpass.getpass("学习通密码（不会写入文件）: ")
    if not phone or not password:
        raise SystemExit("账号或密码为空")

    config = AppConfig.load(Path(args.config) if args.config else None)
    config.paths.ensure()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = config.paths.captures / ("sanitized-%s" % stamp)

    summary = {"student": {}, "courses": [], "errors": []}
    replacements = {phone: "138****0000"}
    with tempfile.TemporaryDirectory(prefix="xxt-private-capture-") as raw_dir:
        client = ChaoxingClient(debug=True, debug_dir=raw_dir, sleep=args.sleep)
        try:
            client.login(phone, password)
            student = client.get_user_info()
            for key, value in student.items():
                text = str(value or "")
                if text:
                    replacements[text] = "[STUDENT_%s]" % str(key).upper()
            summary["student"] = {
                "presentFields": sorted(str(key) for key in student if student.get(key)),
                "uidHash": stable_hash(student.get("uid")) if student.get("uid") else "",
            }
            courses = client.get_courses()
            summary["courses"] = []
            for index, course in enumerate(courses, 1):
                for key in ("courseId", "clazzId", "cpi", "name", "teacher"):
                    text = str(course.get(key) or "")
                    if text:
                        replacements[text] = "[COURSE_%d_%s]" % (index, key.upper())
                summary["courses"].append({
                    "courseHash": stable_hash(course.get("courseId", "")),
                    "hasTeacher": bool(course.get("teacher")),
                })
            for course in courses[:max(0, args.max_courses)]:
                try:
                    client.get_activities(course["courseId"], course["clazzId"])
                    client.get_course_tasks(course)
                except (ChaoxingError, Exception) as exc:
                    summary["errors"].append(redact_text(str(exc)))
        except LoginError as exc:
            raise SystemExit("登录失败：%s" % redact_text(exc))
        finally:
            # Do not keep credentials alive longer than the capture.
            password = ""
        manifest = _sanitize_directory(Path(raw_dir), destination, replacements)

    (destination / "manifest.json").write_text(redacted_json({
        "createdAt": datetime.now().isoformat(timespec="seconds"),
        "readOnly": True,
        "files": manifest,
        "summary": summary,
    }), encoding="utf-8")
    print(json.dumps({"ok": True, "capture": str(destination),
                      "files": len(manifest)}, ensure_ascii=False, indent=2))


def parse_args():
    parser = argparse.ArgumentParser(description="只读、脱敏的学习通协议样本采集器")
    parser.add_argument("--phone", help="手机号；省略时交互输入")
    parser.add_argument("--max-courses", type=int, default=2,
                        help="采集活动/任务详情的课程数（默认 2）")
    parser.add_argument("--sleep", type=float, default=0.5)
    parser.add_argument("--config", help="config.local.json 路径")
    return parser.parse_args()


if __name__ == "__main__":
    capture(parse_args())
