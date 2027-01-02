# -*- coding: utf-8 -*-
"""
Confusion DAO - 模型困惑上报数据访问层（task #1）

持久化 OrchestratorAgent 的结构化困惑上报，并支持按类型统计。
按类型统计是这条功能的存在理由：改造有效 = 各类困惑条数随修复下降；
散在日志里靠人 grep 的信号已经烂过一次（FactShadow 11:27）。
"""

import time
from typing import Dict, List

from pymongo import MongoClient
from pymongo.collection import Collection

from conf.config import CONF
from util.log_util import get_logger

logger = get_logger(__name__)

COLLECTION_NAME = "model_confusion_events"


class ConfusionDAO:
    """模型困惑上报数据访问对象"""

    def __init__(
        self,
        mongo_uri: str = "mongodb://"
        + CONF["mongodb"]["mongodb_ip"]
        + ":"
        + CONF["mongodb"]["mongodb_port"]
        + "/",
        db_name: str = CONF["mongodb"]["mongodb_name"],
    ):
        self.client = MongoClient(mongo_uri)
        self.db = self.client[db_name]
        self.collection: Collection = self.db.get_collection(COLLECTION_NAME)

    def insert_event(self, event: Dict) -> str:
        """插入一条困惑事件，返回记录 ID。"""
        if "created_at" not in event:
            event["created_at"] = int(time.time())
        result = self.collection.insert_one(event)
        return str(result.inserted_id)

    def count_by_category(self, since: int = 0) -> Dict[str, int]:
        """按类型统计（since 为 Unix 秒，0=全部历史）。"""
        pipeline = [
            {"$match": {"created_at": {"$gte": int(since)}}},
            {"$group": {"_id": "$category", "count": {"$sum": 1}}},
        ]
        counts: Dict[str, int] = {}
        for row in self.collection.aggregate(pipeline):
            counts[str(row.get("_id"))] = int(row.get("count", 0))
        return counts

    def close(self):
        self.client.close()
