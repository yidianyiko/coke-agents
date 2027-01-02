# -*- coding: utf-8 -*-
"""模型困惑上报的消费端（task #1）。

上报是模型的**合法输出**：指令冲突 / 工具装不下 / 目标不确定。只进结构化
日志（固定前缀 [ModelConfusion]，可按前缀报数）和 model_confusion_events
集合（可按类型统计）——默认绝不发给用户。

硬不变量（spec，验收按这两句测）：
1. 上报永远不能减少模型本轮要交付的东西——本模块只读 orchestrator 结果，
   不改任何字段、不影响任何调度；
2. 记录失败绝不影响主流程——所有异常吞掉并记 error 日志。

类型是固定枚举；不认识的类型**不猜**：按 invalid 记日志、不计入任何类别
（该报的没报让我们瞎，不该报的乱报让指标失去意义——两头都要防）。
"""

from typing import Any, Dict, Optional

from util.log_util import get_logger

logger = get_logger(__name__)

VALID_CATEGORIES = (
    "instruction_conflict",
    "unsupported_parameter",
    "uncertain_target",
)

_MAX_TEXT = 200


def _clip(value: Any) -> str:
    return str(value or "")[:_MAX_TEXT]


def record_confusion_reports(
    session_state: Optional[Dict[str, Any]],
    orchestrator_result: Optional[Dict[str, Any]],
    dao=None,
) -> int:
    """消费本轮的困惑上报，返回成功记录的条数。

    dao 可注入（测试）；缺省时惰性创建 ConfusionDAO，任何失败只记日志。
    """
    reports = (orchestrator_result or {}).get("confusion_reports") or []
    if not isinstance(reports, list) or not reports:
        return 0

    user_id = str(
        ((session_state or {}).get("user") or {}).get("user_id")
        or (session_state or {}).get("user_id")
        or ""
    )
    message_source = str((session_state or {}).get("message_source") or "user")

    recorded = 0
    owns_dao = False
    try:
        if dao is None:
            from dao.confusion_dao import ConfusionDAO

            dao = ConfusionDAO()
            owns_dao = True
    except Exception as e:
        logger.error("[ModelConfusion] DAO 初始化失败，仅记日志: %s", e)
        dao = None

    try:
        for report in reports:
            if not isinstance(report, dict):
                logger.error("[ModelConfusion] invalid 非字典上报被丢弃: %r", report)
                continue
            category = str(report.get("category") or "")
            if category not in VALID_CATEGORIES:
                logger.error(
                    "[ModelConfusion] invalid category=%r 上报被丢弃: %r",
                    category,
                    report,
                )
                continue
            source_refs = [
                _clip(ref) for ref in (report.get("source_refs") or []) if ref
            ][:5]
            event = {
                "user_id": user_id,
                "message_source": message_source,
                "category": category,
                "tool": _clip(report.get("tool")),
                "action": _clip(report.get("action")),
                "source_refs": source_refs,
                "detail": _clip(report.get("detail")),
            }
            logger.warning(
                "[ModelConfusion] category=%s tool=%s action=%s refs=%r "
                "detail=%r user=%s",
                category,
                event["tool"],
                event["action"],
                source_refs,
                event["detail"],
                user_id,
            )
            if dao is not None:
                try:
                    dao.insert_event(event)
                except Exception as e:
                    logger.error("[ModelConfusion] 入库失败（不影响主流程）: %s", e)
            recorded += 1
    except Exception as e:
        logger.error("[ModelConfusion] 记录过程异常（不影响主流程）: %s", e)
    finally:
        if owns_dao and dao is not None:
            try:
                dao.close()
            except Exception:
                pass
    return recorded
