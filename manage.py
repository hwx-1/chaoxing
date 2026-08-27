#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local maintenance commands for the persistent application foundation."""

import argparse
import datetime as dt
import json
from pathlib import Path

from chaoxing.config import AppConfig
from chaoxing.orders import OrderRepository
from chaoxing.storage import Database


def _runtime(config_path=None):
    config = AppConfig.load(Path(config_path) if config_path else None)
    config.paths.ensure()
    database = Database(config.paths.database)
    database.initialize()
    return config, database


def cmd_init(args):
    config, database = _runtime(args.config)
    print(json.dumps({
        "ok": True,
        "dataDir": str(config.paths.root),
        "database": str(database.path),
    }, ensure_ascii=False, indent=2))


def cmd_backup(args):
    config, database = _runtime(args.config)
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = Path(args.output) if args.output else \
        config.paths.backups / ("assistant-%s.sqlite3" % timestamp)
    database.backup(destination)
    print(json.dumps({"ok": True, "backup": str(destination.resolve())},
                     ensure_ascii=False, indent=2))


def cmd_orders(args):
    _, database = _runtime(args.config)
    orders = OrderRepository(database).list_orders(limit=args.limit)
    # Payloads are already redacted before storage; keep the maintenance output
    # compact and avoid printing item data by default.
    print(json.dumps(orders, ensure_ascii=False, indent=2))


def parse_args():
    parser = argparse.ArgumentParser(description="学习通助手本地维护工具")
    parser.add_argument("--config", help="config.local.json 路径")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init-db", help="初始化本地数据目录和数据库")
    init.set_defaults(func=cmd_init)

    backup = subparsers.add_parser("backup", help="创建一致性 SQLite 备份")
    backup.add_argument("--output", help="备份输出路径")
    backup.set_defaults(func=cmd_backup)

    orders = subparsers.add_parser("orders", help="查看最近订单")
    orders.add_argument("--limit", type=int, default=20)
    orders.set_defaults(func=cmd_orders)
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    arguments.func(arguments)
