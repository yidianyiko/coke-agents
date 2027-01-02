# -*- coding: utf-8 -*-
"""消息集合的索引声明与开机建索引。

住在 DAO 层而不是 `entity/message.py`，理由同 `dao/reminder_dao.ensure_indexes`：
放在启动路径上会让任何想测它的人被迫 import 整个 runner。

`inputmessages` / `outputmessages` 是 Mongo 在第一次写入时隐式建出来的，
建出来**零索引**——2026-08-25 在新加坡那台上查过，两个集合都只有 `_id_`。
下面四个索引各自对着一个真实存在的热查询，不是预防性撒网。
"""

from typing import Any, Dict, List, Optional, Tuple

from util.log_util import get_logger

logger = get_logger(__name__)

IndexSpec = Tuple[List[Tuple[str, int]], Dict[str, Any]]

INPUTMESSAGE_INDEXES: List[IndexSpec] = [
    (
        [
            ("to_user", 1),
            ("status", 1),
            ("platform", 1),
            ("input_timestamp", -1),
        ],
        {"name": "top_pending_by_character", "background": True},
    ),
    (
        [
            ("platform", 1),
            ("from_user", 1),
            ("to_user", 1),
            ("status", 1),
        ],
        {"name": "pending_by_conversation", "background": True},
    ),
    (
        [("metadata.new_msg_id", 1)],
        {"name": "dedup_new_msg_id", "sparse": True, "background": True},
    ),
]

OUTPUTMESSAGE_INDEXES: List[IndexSpec] = [
    (
        [
            ("platform", 1),
            ("status", 1),
            ("expect_output_timestamp", 1),
        ],
        {"name": "pending_delivery_by_platform", "background": True},
    ),
]


def ensure_indexes(mongo: Optional[Any] = None) -> bool:
    """开机建齐消息索引。幂等，失败只记不抛。

    和 reminder_dao 同约定：索引建不出来服务照常启动——查询会
    慢，但慢总比起不来强。返回值只用来让调用方知道成不成，不用来拦启动。

    `background=True`：线上 inputmessages 可能已经很大，前台建会锁写。
    """
    own = mongo is None
    if own:
        from dao.mongo import MongoDBBase

        mongo = MongoDBBase()

    ok = True
    try:
        for collection, specs in (
            ("inputmessages", INPUTMESSAGE_INDEXES),
            ("outputmessages", OUTPUTMESSAGE_INDEXES),
        ):
            try:
                for keys, options in specs:
                    mongo.create_index(collection, keys, **options)
                logger.info(f"{collection} 索引已就绪（{len(specs)} 个）")
            except Exception as exc:
                ok = False
                logger.error(
                    "[IndexEnsureFailed] %s 索引创建失败，服务继续启动"
                    "（该集合上的查询会全表扫描）: %s",
                    collection,
                    exc,
                )
    finally:
        if own:
            try:
                mongo.close()
            except Exception:
                pass
    return ok


def describe_indexes(mongo: Optional[Any] = None) -> Dict[str, Dict[str, Any]]:
    """把库里**实际存在**的索引读回来。

    CLAUDE.md 观察点纪律里的一条："代码里加了索引、库里没有"——建完立刻
    读回来打出去，别信 create_index 没抛异常就当建好了。
    """
    own = mongo is None
    if own:
        from dao.mongo import MongoDBBase

        mongo = MongoDBBase()
    try:
        return {
            c: dict(mongo.db[c].index_information())
            for c in ("inputmessages", "outputmessages")
        }
    finally:
        if own:
            try:
                mongo.close()
            except Exception:
                pass
