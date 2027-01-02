# -*- coding: utf-8 -*-
"""
Usage Tracker - LLM Token 用量追踪

追踪每次 Agent 调用的 token 用量，用于成本监控和优化。
使用 Agno RunOutput.metrics 中的数据。
"""

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Optional

from util.log_util import get_logger

logger = get_logger(__name__)


@dataclass
class UsageRecord:
    """单次调用的用量记录"""

    timestamp: datetime
    agent_name: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    duration: Optional[float] = None
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    workflow_name: Optional[str] = None
    cache_read_tokens: int = 0
    reasoning_tokens: int = 0

    def to_dict(self) -> dict:
        """转换为字典，用于 MongoDB 存储"""
        return asdict(self)


def _int_metric(metrics, name: str) -> int:
    """安全读取 metrics 上的整数字段.

    不同 provider 未必都提供这些字段；另外测试里常用 MagicMock，
    它会为任意属性自动生成对象，直接写库会污染数据。故非 int 一律归零。
    """
    value = getattr(metrics, name, 0) or 0
    return value if isinstance(value, int) else 0


class UsageTracker:
    """
    用量追踪器

    负责记录和持久化 Agent 调用的 token 用量。
    """

    def __init__(self, persist_enabled: bool = True):
        """
        初始化用量追踪器

        Args:
            persist_enabled: 是否启用持久化到 MongoDB
        """
        self._persist_enabled = persist_enabled
        self._dao = None

    def _get_dao(self):
        """懒加载 DAO，避免循环导入"""
        if self._dao is None:
            from dao.usage_dao import UsageDAO

            self._dao = UsageDAO()
        return self._dao

    def record_from_metrics(
        self,
        agent_name: str,
        metrics,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        workflow_name: Optional[str] = None,
    ) -> Optional[UsageRecord]:
        """
        从 Agno Metrics 对象记录用量

        Args:
            agent_name: Agent 名称
            metrics: Agno RunOutput.metrics 对象
            user_id: 用户 ID
            session_id: 会话 ID
            workflow_name: Workflow 名称

        Returns:
            创建的 UsageRecord，如果 metrics 无效则返回 None
        """
        if metrics is None:
            logger.debug(f"[UsageTracker] {agent_name} metrics is None, skipping")
            return None

        input_tokens = getattr(metrics, "input_tokens", 0) or 0
        output_tokens = getattr(metrics, "output_tokens", 0) or 0
        total_tokens = getattr(metrics, "total_tokens", 0) or 0
        duration = getattr(metrics, "duration", None)
        cache_read_tokens = _int_metric(metrics, "cache_read_tokens")
        reasoning_tokens = _int_metric(metrics, "reasoning_tokens")

        if total_tokens == 0:
            logger.debug(f"[UsageTracker] {agent_name} total_tokens=0, skipping record")
            return None

        record = UsageRecord(
            timestamp=datetime.now(),
            agent_name=agent_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            duration=duration,
            user_id=user_id,
            session_id=session_id,
            workflow_name=workflow_name,
            cache_read_tokens=cache_read_tokens,
            reasoning_tokens=reasoning_tokens,
        )

        cache_suffix = f", cache_read={cache_read_tokens}, reasoning={reasoning_tokens}"
        logger.info(
            f"[UsageTracker] {agent_name}: in={input_tokens}, out={output_tokens}, "
            f"total={total_tokens}{cache_suffix}, duration={duration:.2f}s"
            if duration
            else f"[UsageTracker] {agent_name}: in={input_tokens}, out={output_tokens}, "
            f"total={total_tokens}{cache_suffix}"
        )

        if self._persist_enabled:
            try:
                self._get_dao().insert_usage_record(record.to_dict())
            except Exception as e:
                logger.warning(f"[UsageTracker] Failed to persist record: {e}")

        return record


usage_tracker = UsageTracker()
