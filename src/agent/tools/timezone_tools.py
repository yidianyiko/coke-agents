# -*- coding: utf-8 -*-
"""
User timezone setting tool.

Division of labor: natural language -> IANA name is the LLM's job (the user
may phrase it in any language); this tool only validates and persists.
Validation uses zoneinfo, which blocks plausible-looking but nonexistent
names like Asia/Beijing (China's real timezone is Asia/Shanghai).
"""

import contextvars
import logging
import time
from typing import Optional

from agent.runtime import tool

from dao.reminder_dao import ReminderDAO
from dao.user_dao import UserDAO
from util.time_util import timestamp2str
from util.timezone_util import normalize_timezone

logger = logging.getLogger(__name__)

_context_session_state: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "timezone_session_state", default={}
)


def set_timezone_session_state(session_state: dict) -> None:
    """Set the current coroutine's session_state, matching reminder_tools'
    async-isolation approach."""
    _context_session_state.set(session_state or {})


def _current_user_id() -> Optional[str]:
    state = _context_session_state.get() or {}
    user_id = state.get("user", {}).get("_id")
    return str(user_id) if user_id else None


def save_timezone_result_to_session(
    message: str, session_state: Optional[dict] = None
) -> None:
    """Publish the timezone outcome so ChatResponseAgent can see it.

    Mirrors reminder_tools._save_reminder_result_to_session: the tool runs in
    its own agent, so the only channel back to the chat agent is a
    session_state key that the chat context template reads.
    """
    if session_state is None:
        session_state = _context_session_state.get()
    if session_state is None:
        return
    session_state["【时区设置工具消息】"] = message
    logger.info(f"时区结果已写入 session_state: {message}")



@tool(
    stop_after_tool_call=True,
    description="""设置用户所在时区.

- timezone: 必须是 IANA 时区标识符，如 "Europe/Berlin"、"Asia/Shanghai".
""",
)
def set_user_timezone(timezone: str) -> dict:
    """Set the user's timezone, returning a result dict for the model to
    compose a reply from."""
    user_id = _current_user_id()
    if not user_id:
        logger.warning("set_user_timezone: no user in session_state")
        save_timezone_result_to_session("时区设置未执行：系统暂时无法确定当前用户。")
        return {
            "ok": False,
            "reason": "no_user",
            "hint": "无法确定当前用户，请稍后再试",
        }

    normalized, reason = normalize_timezone(timezone)
    if normalized is None:
        logger.info(
            f"set_user_timezone rejected invalid value {timezone!r} reason={reason}"
        )
        save_timezone_result_to_session(
            f"时区设置失败：{timezone} 不是有效的时区，需要向用户确认所在城市。"
        )
        return {
            "ok": False,
            "reason": "invalid",
            "hint": (
                f"{timezone!r} 不是合法的 IANA 时区标识符（{reason}）。"
                "请给出正确的标识符，例如 Europe/Berlin、Asia/Shanghai。"
                "注意中国大陆是 Asia/Shanghai，没有 Asia/Beijing。"
            ),
        }

    user_dao = UserDAO()

    previous_timezone = user_dao.get_timezone(user_id)

    if not user_dao.update_timezone(user_id, normalized):
        logger.warning(f"set_user_timezone write failed user_id={user_id}")
        save_timezone_result_to_session("时区保存失败，请告诉用户稍后重试。")
        return {
            "ok": False,
            "reason": "write_failed",
            "hint": "时区保存失败，请告诉用户稍后重试",
        }

    rebased_count = 0
    try:
        rebased_count = ReminderDAO().rebase_user_reminders(
            user_id, previous_timezone, normalized
        )
    except Exception as exc:
        logger.error(f"提醒重定位失败 user_id={user_id}: {exc}")

    local_time = timestamp2str(int(time.time()), week=True, tz=normalized)

    message = f"已把用户时区设置为 {normalized}，当地时间是 {local_time}。"
    if rebased_count:
        message += f"已设置的 {rebased_count} 条提醒也一并按新时区调整好了。"
        state = _context_session_state.get()
        if state is not None:
            state["timezone_rebase"] = {
                "timezone": normalized,
                "rebased": int(rebased_count),
            }
    save_timezone_result_to_session(message)

    logger.info(
        f"User {user_id} timezone {previous_timezone} -> {normalized}, "
        f"rebased {rebased_count} reminder(s)"
    )
    return {
        "ok": True,
        "timezone": normalized,
        "local_time": local_time,
        "rebased_reminders": rebased_count,
    }
