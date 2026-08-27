# -*- coding: utf-8 -*-
"""Composition root for the persistent application foundation."""

from dataclasses import dataclass
from typing import Optional

from .config import AppConfig
from .orders import OrderRepository
from .question_bank import QuestionBank
from .storage import Database
from .worker import ExecutorRegistry, WorkerPool


@dataclass
class ApplicationRuntime:
    config: AppConfig
    database: Database
    orders: OrderRepository
    executors: ExecutorRegistry
    workers: WorkerPool
    question_bank: QuestionBank

    @classmethod
    def create(cls, config: Optional[AppConfig] = None) -> "ApplicationRuntime":
        config = config or AppConfig.load()
        config.paths.ensure()
        database = Database(config.paths.database)
        database.initialize()
        orders = OrderRepository(database)
        executors = ExecutorRegistry()
        workers = WorkerPool(orders, executors,
                             worker_count=config.worker_count)
        return cls(config=config, database=database, orders=orders,
                   executors=executors, workers=workers,
                   question_bank=QuestionBank(database))
