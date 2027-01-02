# -*- coding: utf-8 -*-
"""
Agent Message Handler-Agno Version

消息处理主模块，使用 Agno Workflow 实现.

执行流程：
- Main turn execution via Agent Runtime (Main Agent + PersonaRenderer)
- 检测点 1: 检测新消息
- Phase 2: ChatWorkflow (ChatResponseAgent)
- 检测点 2: 每条消息发送后检测新消息
- Phase 3: PostAnalyzeWorkflow (PostAnalyzeAgent)-可被跳过

V2.4 更新：
- 抽取核心处理逻辑为 handle_message() 函数
- 支持系统消息（提醒、主动消息）复用完整 Workflow 流程
- 通过 message_source 参数区分消息来源
"""

import asyncio
import os
import sys

sys.path.append(".")
import copy
import random
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId

from util.log_util import get_logger

logger = get_logger(__name__)

from agent.workflows import PostAnalyzeWorkflow
from agent.runner.context import context_prepare
from agent.runner.stream_events import handle_stream_error
from agent.tools.image import upload_image
from agent.tools.voice import character_voice
from agent.utils.message_util import send_message_via_context
from conf.config import CONF
from dao.conversation_dao import ConversationDAO
from dao.lock import MongoDBLockManager
from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from entity.message import (
    read_all_inputmessages,
)
from util.message_log_util import (
    preview_text,
    should_log_full_message_content,
    should_log_message_content,
)

post_analyze_workflow = PostAnalyzeWorkflow()

max_handle_age = 3600 * 12
MAX_RETRIES = 3
MAX_ROLLBACK = 4
LOCK_TIMEOUT = 180
HOLD_TIMEOUT = 3600
NEW_INPUT_POLL_SECONDS = 2.0

_STREAM_END = object()
_STREAM_INTERRUPTED = object()

target_user_alias = CONF.get("default_character_alias", "coke")
_characters_conf = (
    CONF.get("characters") or (CONF.get("aliyun") or {}).get("characters") or {}
)
target_wechat_id = _characters_conf.get(target_user_alias)

DEFAULT_PLATFORM = CONF.get("default_platform", "wechat")


def resolve_platform(context: dict) -> str:
    """这一轮所属的平台——**随会话走，不随进程走**。

    这里曾经是一个模块级 `platform` 常量，它漏进了下面三个
    `is_new_message_coming_in` 调用点。后果不是报错，是静默失效：
    WhatsApp 会话拿 "wechat" 去查 inputmessages，查空，于是永远判定
    "没有新消息"——打断检测对 WhatsApp 整个关掉，日志上一片安静。
    """
    return (context.get("conversation") or {}).get("platform") or DEFAULT_PLATFORM


typing_speed = 2.2
max_conversation_round = 15

conversation_dao = ConversationDAO()
user_dao = UserDAO()
lock_manager = MongoDBLockManager()
mongo = MongoDBBase()

_embedding_executor = ThreadPoolExecutor(max_workers=4)
_runtime_store = None


def _store_messages_for_retrieval_sync(context: dict, resp_messages: list):
    """
    Store messages as embeddings for future retrieval (sync, runs in background thread).
    """
    from util.embedding_util import store_chat_message

    character_id = str(context.get("character", {}).get("_id", ""))
    user_id = str(context.get("user", {}).get("_id", ""))

    try:
        input_messages = (
            context.get("conversation", {})
            .get("conversation_info", {})
            .get("input_messages", [])
        )
        for msg in input_messages:
            message_content = msg.get("message", "")
            if message_content:
                store_chat_message(
                    message=message_content,
                    from_user=msg.get("from_user", ""),
                    to_user=msg.get("to_user", ""),
                    character_id=character_id,
                    user_id=user_id,
                    timestamp=msg.get("input_timestamp", 0),
                    message_type=msg.get("message_type", "text"),
                )

        for msg in resp_messages:
            message_content = msg.get("message", "")
            if message_content:
                store_chat_message(
                    message=message_content,
                    from_user=character_id,
                    to_user=user_id,
                    character_id=character_id,
                    user_id=user_id,
                    timestamp=msg.get("expect_output_timestamp", 0),
                    message_type=msg.get("message_type", "text"),
                )

        logger.debug(
            f"Stored {len(input_messages) + len(resp_messages)} messages for semantic retrieval"
        )
    except Exception as e:
        logger.warning(f"Failed to store messages for retrieval: {e}")


def store_messages_background(context: dict, resp_messages: list):
    """Submit message storage to background thread pool.

    BUG-008 fix: Use deep copy to prevent concurrent modification of context
    while the background thread is accessing it.
    """
    context_copy = copy.deepcopy(context)
    resp_messages_copy = copy.deepcopy(resp_messages)
    _embedding_executor.submit(
        _store_messages_for_retrieval_sync, context_copy, resp_messages_copy
    )


_POST_ANALYZE_CONCURRENCY = asyncio.Semaphore(1)
_POST_ANALYZE_START_DELAY_S = 5.0


async def _run_post_analyze_background(
    context: dict,
    conversation_id: str,
    worker_tag: str,
) -> None:
    """
    后台执行 PostAnalyzeWorkflow（Fire-and-Forget 模式）

    优化目的：
    - 不阻塞主流程，Phase 2 完成后立即返回
    - 失败时仅记录日志，不影响用户体验
    - 成功后更新 relation 和 conversation 到数据库

    Args:
        context: 深拷贝的上下文（避免并发修改）
        conversation_id: 会话ID
        worker_tag: 日志标签
    """
    try:
        await asyncio.sleep(_POST_ANALYZE_START_DELAY_S)
        async with _POST_ANALYZE_CONCURRENCY:
            logger.info(f"{worker_tag} [BG] PostAnalyzeWorkflow 开始")
            await post_analyze_workflow.run(session_state=context)

        relation = context.get("relation", {})
        if relation.get("uid") and relation.get("cid"):
            allowed_keys = (
                "user_info",
                "character_info",
                "relationship",
                "style_directives",
            )
            relation_set = {
                k: v for k, v in relation.items() if k in allowed_keys
            }
            if relation_set:
                mongo.update_one(
                    "relations",
                    {"uid": relation["uid"], "cid": relation["cid"]},
                    {"$set": relation_set, "$inc": {"version": 1}},
                )

        if conversation_id:
            future_info = (
                context.get("conversation", {})
                .get("conversation_info", {})
                .get("future", {})
            )
            mongo.update_one(
                "conversations",
                {"_id": ObjectId(conversation_id)},
                {"$set": {"conversation_info.future": future_info}},
            )

        logger.info(f"{worker_tag} [BG] PostAnalyzeWorkflow 完成")

    except Exception as e:
        logger.warning(f"{worker_tag} [BG] PostAnalyzeWorkflow 失败: {e}")


def _extract_recent_chat_history(chat_history: list, limit: int = 6) -> str:
    """
    从聊天历史中提取最近的对话（包括用户和角色的消息）
    用于主动消息/提醒消息场景，避免传入过长的历史对话

    Args:
        chat_history: 聊天历史列表
        limit: 提取的消息数量（默认6条，约3轮对话）

    Returns:
        格式化的最近对话字符串
    """
    if not chat_history:
        return "（无历史消息）"

    recent_messages = (
        chat_history[-limit:] if len(chat_history) > limit else chat_history
    )

    if not recent_messages:
        return "（无历史消息）"

    result_lines = []
    for msg in recent_messages:
        msg_from = msg.get("from_nickname", "") or msg.get("from", "")
        msg_content = msg.get("message", "") or msg.get("content", "")
        msg_time = msg.get("time_str", "")
        msg_type = msg.get("message_type", "text")

        if msg_content:
            if len(msg_content) > 150:
                msg_content = msg_content[:150] + "..."

            if msg_time:
                result_lines.append(
                    f"（{msg_time} {msg_from}发来了{msg_type}消息）{msg_content}"
                )
            else:
                result_lines.append(f"（{msg_from}发来了{msg_type}消息）{msg_content}")

    return "\n".join(result_lines)


def _verify_lock_ownership(conversation_id: str, lock_id: str) -> bool:
    """
    验证当前是否仍然持有锁

    解决问题：锁超时后继续执行导致重复发送消息

    Args:
        conversation_id: 会话ID
        lock_id: 锁ID

    Returns:
        bool: 是否仍然持有锁
    """
    if not conversation_id or not lock_id:
        return True

    lock_info = lock_manager.get_lock_info("conversation", conversation_id)
    if lock_info is None:
        logger.warning(f"锁已不存在: conversation_id={conversation_id}")
        return False
    if lock_info.get("lock_id") != lock_id:
        logger.warning(
            f"锁已被其他 Worker 获取: conversation_id={conversation_id}, "
            f"expected={lock_id[:8]}, actual={lock_info.get('lock_id', 'N/A')[:8]}"
        )
        return False
    return True


def _send_single_message(
    context,
    multimodal_response,
    expect_output_timestamp,
    is_first=False,
    stale_check=None,
):
    """发送单条多模态消息

    stale_check (task #4)：真正落库边界的最新轮核验。TTS/图片上传是同步慢路径
    （可达秒级），期间事件循环被阻塞、watcher 无法触发，新输入可能在外层检查
    之后、实际 insert 之前到达。因此每一次 send_message_via_context 之前都要
    重新核验（多段 voice 逐条核验）；一旦 stale，当前及后续 chunk 一律不写。
    契约：stale_check 必须自己吞掉异常（查不了按 False 返回）——本函数不做
    fail-open，抛出的异常会打断整条发送路径。

    返回 (persisted, expect_output_timestamp, stale)：persisted 是本次实际
    落库的消息。调用者在回滚前将其写入对话历史。
    """
    outputmessage = None
    msg_type = multimodal_response.get("type", "text")
    content = multimodal_response.get("content", "")

    def _stale_now() -> bool:
        return stale_check is not None and stale_check()

    def _result(stale: bool):
        persisted = [outputmessage] if outputmessage is not None else []
        return persisted, expect_output_timestamp, stale

    if msg_type == "voice":
        voice_messages = character_voice(
            content,
            multimodal_response.get("emotion", "无"),
            platform=resolve_platform(context),
        )
        for voice_url, voice_length in voice_messages:
            if _stale_now():
                logger.info("[task #4] 新输入已到，voice 剩余分段不再落库")
                return _result(stale=True)
            if not is_first:
                expect_output_timestamp += int(voice_length / 1000) + random.randint(
                    2, 5
                )
            outputmessage = send_message_via_context(
                context,
                message=content,
                message_type="voice",
                expect_output_timestamp=expect_output_timestamp,
                metadata={"url": voice_url, "voice_length": voice_length},
            )
    elif msg_type == "photo":
        photo_id = (
            str(content).replace("「", "").replace("」", "").replace("照片", "", 1)
        )
        image_url = upload_image(photo_id)
        if image_url is not None:
            if _stale_now():
                logger.info("[task #4] 新输入已到，图片分段不落库")
                return _result(stale=True)
            context["conversation"]["conversation_info"]["photo_history"].append(
                photo_id
            )
            if len(context["conversation"]["conversation_info"]["photo_history"]) > 12:
                context["conversation"]["conversation_info"]["photo_history"] = context[
                    "conversation"
                ]["conversation_info"]["photo_history"][-12:]
            if not is_first:
                expect_output_timestamp += random.randint(2, 8)
            outputmessage = send_message_via_context(
                context,
                message=content,
                message_type="image",
                expect_output_timestamp=expect_output_timestamp,
                metadata={"url": image_url},
            )
    else:
        text_message = str(content).replace("<换行>", "\n")
        if _stale_now():
            logger.info("[task #4] 新输入已到，文本分段不落库")
            return _result(stale=True)
        if not is_first:
            expect_output_timestamp += int(len(text_message) / typing_speed)
        outputmessage = send_message_via_context(
            context,
            message=text_message,
            message_type="text",
            expect_output_timestamp=expect_output_timestamp,
            metadata=multimodal_response.get("metadata"),
        )
    return _result(stale=False)




async def _next_stream_event(stream, new_input_event: Optional["asyncio.Event"]):
    """Await the next stream event, or bail out the moment new input arrives.

    Returns the event dict, _STREAM_END when the stream is exhausted, or
    _STREAM_INTERRUPTED when the watcher flagged new input first. The pending
    generation is cancelled locally in the interrupted case -- upstream may or
    may not honor the cancel, but nothing from it can be sent anyway because
    every send re-checks for new input first (task #4).
    """
    if new_input_event is None:
        try:
            return await stream.__anext__()
        except StopAsyncIteration:
            return _STREAM_END
    if new_input_event.is_set():
        return _STREAM_INTERRUPTED

    event_task = asyncio.ensure_future(stream.__anext__())
    interrupt_task = asyncio.ensure_future(new_input_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {event_task, interrupt_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if event_task in done:
            try:
                return event_task.result()
            except StopAsyncIteration:
                return _STREAM_END
        return _STREAM_INTERRUPTED
    finally:
        interrupt_task.cancel()
        try:
            await interrupt_task
        except asyncio.CancelledError:
            pass
        if not event_task.done():
            event_task.cancel()
        try:
            await event_task
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
        except Exception as e:
            logger.debug(f"abandoned stream event raised during cancel: {e}")


async def handle_message(
    context: dict,
    input_message_str: str,
    message_source: str = "user",
    metadata: Optional[Dict[str, Any]] = None,
    check_new_message: bool = True,
    worker_tag: str = "[SYS]",
    lock_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    current_message_ids: Optional[List[str]] = None,
) -> Tuple[List[dict], dict, bool, bool]:
    """
    核心消息处理逻辑-Phase 1 → 2 → 3

    统一处理用户消息和系统消息（提醒、主动消息），复用完整的 Workflow 流程.

    Args:
        context: 已构建好的上下文（由 context_prepare 生成）
        input_message_str: 输入消息字符串
        message_source: 消息来源
           -"user": 用户消息（默认）
           -"reminder": 提醒触发
           -"future": 主动消息
        metadata: 额外元数据（如 reminder_id、proactive_times 等）
        check_new_message: 是否检测新消息（系统消息通常设为 False）
        worker_tag: 日志标签
        lock_id: 锁ID（用于续期）
        conversation_id: 会话ID（用于续期）
        current_message_ids: 当前正在处理的消息ID列表（用于排除新消息检测）

    Returns:
        Tuple[resp_messages, context, is_rollback, is_content_blocked]:
           -resp_messages: 发送的消息列表
           -context: 更新后的上下文
           -is_rollback: 是否因新消息而回滚
           -is_content_blocked: 是否因内容安全审核失败
    """
    context["message_source"] = message_source
    context["system_message_metadata"] = metadata or {}
    context["conversation"]["conversation_info"][
        "input_messages_str"
    ] = input_message_str

    from agent.services.turn_identity import stamp_turn_identity

    turn_key = stamp_turn_identity(
        context, message_source, metadata, turn_ts=int(time.time())
    )

    if should_log_message_content():
        max_chars = 0 if should_log_full_message_content() else None
        logger.info(
            f"{worker_tag} 输入消息聚合 (source={message_source}, "
            f"turn_key={turn_key or '-'}): "
            f"{preview_text(input_message_str, max_chars=max_chars)}"
        )

    context["proactive_times"] = (metadata or {}).get("proactive_times", 0)

    if lock_id:
        context["lock_id"] = lock_id
    if conversation_id:
        context["conversation_id"] = conversation_id

    conversation = context.get("conversation", {})
    recent_chat_history = _extract_recent_chat_history(
        conversation.get("conversation_info", {}).get("chat_history", []),
        limit=6,
    )
    context["recent_chat_history"] = recent_chat_history

    from agent.runtime.contracts import DeliveryReceipt
    from agent.runtime.factory import build_agent_runtime_service
    from agent.runtime.runner_adapter import run_turn_compat
    from agent.runtime.store import MongoRuntimeStore

    global _runtime_store
    if _runtime_store is None:
        _runtime_store = MongoRuntimeStore(db=mongo.db)
        _runtime_store.ensure_indexes()

    persisted_outputs: List[dict] = []
    send_ts = int(time.time())

    def _is_turn_stale() -> bool:
        if not check_new_message:
            return False
        try:
            return is_new_message_coming_in(
                str((context.get("user") or {}).get("_id") or ""),
                str((context.get("character") or {}).get("_id") or ""),
                resolve_platform(context),
                current_message_ids,
            )
        except Exception:
            return False

    def _write_to_outbox(scope, segment, fencing_version):
        del scope, fencing_version
        nonlocal send_ts
        message = segment.to_legacy_dict()
        required_reminder_ids = segment.metadata.get("required_reminder_ids")
        if message_source == "reminder" and required_reminder_ids:
            message["metadata"] = {
                "required_reminder_ids": required_reminder_ids,
            }
        persisted, next_ts, stale = _send_single_message(
            context,
            message,
            send_ts,
            is_first=len(persisted_outputs) == 0,
            stale_check=_is_turn_stale,
        )
        send_ts = next_ts
        if stale:
            return DeliveryReceipt(state="failed", error="stale_before_insert")
        if persisted:
            persisted_outputs.extend(persisted)
            return DeliveryReceipt(
                state="accepted",
                checked_at=int(time.time()),
            )
        return DeliveryReceipt(state="failed", error="persist_empty")

    def _schedule_post_analysis(scope, state, turn_result):
        del state
        if scope.message_source in ("reminder", "task_report"):
            return
        if (
            turn_result.outcome != "delivered"
            or turn_result.is_rollback
            or turn_result.is_content_blocked
        ):
            return
        if os.environ.get("SKIP_POST_ANALYZE") == "1":
            logger.info(f"{worker_tag} Phase 3: SKIP_POST_ANALYZE=1，跳过 PostAnalyze")
            return
        post_ctx = copy.deepcopy(context)
        post_ctx.setdefault("message_source", scope.message_source)
        post_ctx["response_messages"] = list(persisted_outputs)
        asyncio.create_task(
            _run_post_analyze_background(
                post_ctx,
                conversation_id or "",
                worker_tag,
            )
        )

    service = build_agent_runtime_service(
        store=_runtime_store,
        outbox_writer=_write_to_outbox,
        post_analyze_hook=_schedule_post_analysis,
    )

    input_messages = (
        conversation.get("conversation_info", {}).get("input_messages") or []
    )
    if not input_messages and input_message_str and message_source not in ("reminder", "future"):
        input_messages = [{"message": input_message_str}]
    resp_messages, compat_ctx, is_rollback, is_content_blocked = await run_turn_compat(
        service,
        user=context.get("user") or {},
        character=context.get("character") or {},
        conversation=conversation,
        input_messages=input_messages,
        message_source=message_source,
        metadata=metadata,
        lock_id=lock_id,
        external_lock_id=lock_id,
        conversation_id=conversation_id,
    )
    if persisted_outputs:
        resp_messages = persisted_outputs
    context.update(
        {
            k: v
            for k, v in compat_ctx.items()
            if k in ("turn_outcome", "due_reminder_delivered", "turn_degraded")
        }
    )
    if (
        message_source == "reminder"
        and not is_rollback
        and not is_content_blocked
        and len(resp_messages) > 0
    ):
        conversation_info = context.get("conversation", {}).get(
            "conversation_info", {}
        )
        if "future" not in conversation_info:
            conversation_info["future"] = {}
        future_info = conversation_info["future"]
        future_info["proactive_times"] = future_info.get("proactive_times", 0) + 1
        logger.info(
            f"{worker_tag} Phase 3: 提醒消息，跳过 PostAnalyze LLM，"
            f"proactive_times={future_info['proactive_times']}"
        )
    return resp_messages, context, is_rollback, is_content_blocked


def is_new_message_coming_in(u_id, c_id, platform, current_message_ids: list = None):
    """
    检测是否有新消息到达（排除当前正在处理的消息）

    Args:
        u_id: 用户ID
        c_id: 角色ID
        platform: 平台
        current_message_ids: 当前正在处理的消息ID列表（字符串格式）

    Returns:
        bool: 是否有新消息
    """
    input_messages = read_all_inputmessages(u_id, c_id, platform, "pending")

    if current_message_ids:
        current_ids_set = set(current_message_ids)
        input_messages = [
            m for m in input_messages if str(m.get("_id", "")) not in current_ids_set
        ]

    return len(input_messages) > 0


def create_handler(worker_id: int = 0):
    """
     创建带 worker_id 的消息处理函数（用户消息入口）

     重构说明：
    -使用 MessageAcquirer 处理消息获取和锁管理
    -使用 MessageDispatcher 处理消息分发
    -使用 MessageFinalizer 处理后续状态更新
    -复杂度从 50 降低到约 15
    """
    from agent.runner.message_processor import (
        MessageAcquirer,
        MessageDispatcher,
        MessageFinalizer,
    )

    worker_tag = f"[W{worker_id}]"

    acquirer = MessageAcquirer(worker_tag)
    dispatcher = MessageDispatcher(worker_tag)
    finalizer = MessageFinalizer(worker_tag, max_conversation_round)

    async def _handler():
        msg_ctx = acquirer.acquire()
        if msg_ctx is None:
            return

        try:
            msg_ctx.conversation["conversation_info"][
                "input_messages"
            ] = msg_ctx.input_messages
            logger.info(f"{worker_tag} 处理 {len(msg_ctx.input_messages)} 条消息")

            msg_ctx.context = context_prepare(
                msg_ctx.user, msg_ctx.character, msg_ctx.conversation
            )

            dispatch_type, dispatch_data = dispatcher.dispatch(msg_ctx)

            resp_messages = []
            is_rollback = False
            is_content_blocked = False

            if dispatch_type == "gate_denied":
                send_message_via_context(
                    msg_ctx.context,
                    message=dispatcher.access_gate.get_message("gate_denied"),
                    message_type="text",
                    expect_output_timestamp=int(time.time()),
                )
                finalizer.finalize_blocked(msg_ctx)

            elif dispatch_type == "gate_expired":
                send_message_via_context(
                    msg_ctx.context,
                    message=dispatcher.access_gate.get_message("gate_expired"),
                    message_type="text",
                    expect_output_timestamp=int(time.time()),
                )
                finalizer.finalize_blocked(msg_ctx)

            elif dispatch_type == "gate_success":
                expire_time = (
                    dispatch_data.get("expire_time") if dispatch_data else None
                )
                send_message_via_context(
                    msg_ctx.context,
                    message=dispatcher.access_gate.get_message(
                        "gate_success", expire_time
                    ),
                    message_type="text",
                    expect_output_timestamp=int(time.time()),
                )
                finalizer.finalize_success(msg_ctx, [], store_messages_background)

            elif dispatch_type == "hold":
                finalizer.finalize_hold(msg_ctx)

            else:
                _turn_end = {"outcome": "error", "msgs": 0, "reason": ""}
                _attempt = 1 + max(
                    (m.get("rollback_count", 0) for m in msg_ctx.input_messages),
                    default=0,
                )
                try:
                    input_message_str = msg_ctx.context["conversation"][
                        "conversation_info"
                    ]["input_messages_str"]

                    acquirer.renew_lock(msg_ctx)

                    current_message_ids = [
                        str(m["_id"]) for m in msg_ctx.input_messages
                    ]

                    resp_messages, msg_ctx.context, is_rollback, is_content_blocked = (
                        await handle_message(
                            context=msg_ctx.context,
                            input_message_str=input_message_str,
                            message_source="user",
                            check_new_message=True,
                            worker_tag=worker_tag,
                            lock_id=msg_ctx.lock_id,
                            conversation_id=msg_ctx.conversation_id,
                            current_message_ids=current_message_ids,
                        )
                    )
                    if is_content_blocked:
                        _turn_end.update(outcome="delivered", reason="content_blocked")
                    elif is_rollback:
                        _turn_end.update(outcome="discarded_rollback")
                    elif resp_messages:
                        _turn_end.update(
                            outcome="delivered",
                            msgs=len(resp_messages),
                            reason=str(msg_ctx.context.get("turn_degraded") or ""),
                        )
                    else:
                        _turn_end.update(outcome="empty_generation")

                    if is_content_blocked:
                        finalizer.finalize_blocked(msg_ctx)
                    elif is_rollback:
                        should_rollback = finalizer.finalize_rollback(
                            msg_ctx, resp_messages
                        )
                        if not should_rollback:
                            finalizer.finalize_success(
                                msg_ctx, resp_messages, store_messages_background
                            )
                    else:
                        finalizer.finalize_success(
                            msg_ctx, resp_messages, store_messages_background
                        )

                except Exception as e:
                    _turn_end.update(outcome="error", reason=type(e).__name__)
                    logger.error(f"{worker_tag} Workflow failed: {e}")
                    logger.error(traceback.format_exc())
                    raise
                finally:
                    import json as _json

                    logger.info(
                        "[TurnEnd] %s",
                        _json.dumps(
                            {
                                "turn_key": str(
                                    msg_ctx.context.get("logical_turn_key") or ""
                                ),
                                "attempt": _attempt,
                                "outcome": _turn_end["outcome"],
                                "msgs_delivered": _turn_end["msgs"],
                                "reason": _turn_end["reason"],
                            },
                            ensure_ascii=False,
                        ),
                    )

        except Exception as e:
            finalizer.finalize_error(msg_ctx, e)
        finally:
            acquirer.release_lock(msg_ctx, "finish")

    return _handler


handler = create_handler(0)



__all__ = [
    "handle_message",
    "create_handler",
    "handler",
]
