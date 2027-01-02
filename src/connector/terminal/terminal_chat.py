# -*- coding: utf-8 -*-
"""
终端聊天客户端-模拟微信聊天界面

功能：
- 输入消息发送给AI角色
- 实时显示AI角色的回复
- 支持测试未来消息和提醒功能
"""

import sys

sys.path.append(".")

import os
import queue
import threading
import time
from datetime import datetime
from types import ModuleType

from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout

from conf.config import CONF
from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from entity.message import save_outputmessage
from util.redis_client import RedisClient
from util.redis_stream import publish_input_event

redis: ModuleType | None
try:
    import redis as redis_package

    redis = redis_package
except ImportError:  # pragma: no cover - optional dependency until redis is installed
    redis = None

USER_ID = os.getenv("COKE_TEST_USER_ID", "ba77e12a77e12a77e12a77e1")
_FORBIDDEN_REAL_USER_IDS = {"692c14aaa538f0baad5561b3"}
_MANUAL_SESSION_ENV = "COKE_LOCAL_MANUAL_SESSION"


def _manual_session_granted() -> bool:
    """她本人手动开聊天窗 → 放行并留痕；其余一律不放。

    **承重的那根是 isatty，不是环境变量**（Duoduo ea9ed77a）：环境变量是
    **约定**（脚本一样能设），tty 是**性质**（人手打字必然有终端，脚本要
    伪造得专门去开 pty）。同一招：把承诺换成不可能——跟"参数里不给 dao"
    一个道理。环境变量留作第二道，**两个都成立才放行**。
    """
    interactive = sys.stdin.isatty() if hasattr(sys.stdin, "isatty") else False
    granted = interactive and os.getenv(_MANUAL_SESSION_ENV, "") == "1"
    if granted:
        print(
            "[ManualSession] 已按人工手测放行：使用她本人账号写数据"
            f"（user={USER_ID}）。自动化脚本不会走到这里。"
        )
    return granted
CHARACTER_ID = os.getenv("COKE_TEST_CHARACTER_ID", "692c147e972f64f2b65da6ee")

mongo = None
user_dao = None
redis_conf = RedisClient.from_config()
redis_client = None
USER_NAME = "用户"
CHARACTER_NAME = "角色"

running = True
last_output_time = 0
output_queue: queue.Queue[dict] = queue.Queue()
queued_output_ids = set()
queued_output_ids_lock = threading.Lock()


def initialize_clients():
    """Initialize storage and display identities when the CLI actually starts."""
    global mongo, user_dao, redis_client, USER_NAME, CHARACTER_NAME
    if USER_ID in _FORBIDDEN_REAL_USER_IDS and not _manual_session_granted():
        raise SystemExit(
            "拒绝启动：COKE_TEST_USER_ID 解析到真人账号"
            "（终端测试工具不许用她本人身份写数据）。"
            "她本人手测请用 scripts/local_test_stack.py chat 启动"
            "（那条路会显式授权，并在日志里留痕）。"
        )
    mongo = MongoDBBase()
    user_dao = UserDAO()
    redis_client = (
        redis.Redis(host=redis_conf.host, port=redis_conf.port, db=redis_conf.db)
        if redis is not None and CONF.get("queue_mode", "poll") == "redis"
        else None
    )
    user = user_dao.get_user_by_id(USER_ID)
    character = user_dao.get_user_by_id(CHARACTER_ID)
    USER_NAME = user["platforms"]["wechat"]["nickname"] if user else "用户"
    CHARACTER_NAME = (
        character["platforms"]["wechat"]["nickname"] if character else "角色"
    )


def clear_screen():
    """清屏"""
    os.system("clear" if os.name == "posix" else "cls")


def print_header():
    """打印聊天头部"""
    print("\n" + "=" * 50)
    print(f"  💬 终端聊天-与 {CHARACTER_NAME} 对话")
    print("=" * 50)
    print(f"  用户: {USER_NAME}")
    print(f"  角色: {CHARACTER_NAME}")
    print("-" * 50)
    print("  输入消息后按回车发送")
    print("  输入 'quit' 或 'exit' 退出")
    print("  输入 'clear' 清屏")
    print("=" * 50 + "\n")


def format_time(timestamp):
    """格式化时间"""
    return datetime.fromtimestamp(timestamp).strftime("%H:%M:%S")


def send_message(text):
    """发送消息到 inputmessages"""
    if mongo is None:
        raise RuntimeError("Terminal storage has not been initialized")
    now = int(time.time())
    message = {
        "input_timestamp": now,
        "handled_timestamp": now,
        "status": "pending",
        "from_user": USER_ID,
        "platform": "wechat",
        "chatroom_name": None,
        "to_user": CHARACTER_ID,
        "message_type": "text",
        "message": text,
        "metadata": {},
    }
    inserted_id = mongo.insert_one("inputmessages", message)
    if redis_client is not None:
        publish_input_event(
            redis_client,
            inserted_id,
            message.get("platform", "wechat"),
            now,
            stream_key=redis_conf.stream_key,
        )
    return now, inserted_id


def _format_output_message(message, now=None):
    """Format one output without writing to stdout from the poll thread."""
    if now is None:
        now = int(time.time())
    msg_time = format_time(message.get("expect_output_timestamp", now))
    msg_type = message.get("message_type", "text")
    content = message.get("message", "")

    if msg_type == "voice":
        lines = [f"\n  [{msg_time}] {CHARACTER_NAME}: 🎤 [语音] {content}"]
    elif msg_type == "image":
        lines = [f"\n  [{msg_time}] {CHARACTER_NAME}: 🖼️ [图片]"]
    else:
        lines = [f"\n  [{msg_time}] {CHARACTER_NAME}: {content}"]

    if message.get("source") == "proactive_message":
        lines.append("        📢 [主动消息]")
    elif message.get("source") == "reminder":
        lines.append("        ⏰ [提醒消息]")
    lines.append("")
    return lines


def drain_output_queue():
    """Display queued outputs and mark them handled after stdout accepts them."""
    global last_output_time
    displayed = 0
    while True:
        try:
            message = output_queue.get_nowait()
        except queue.Empty:
            break
        for line in _format_output_message(message):
            print(line)
        now = int(time.time())
        message["status"] = "handled"
        message["handled_timestamp"] = now
        save_outputmessage(message)
        message_id = str(message.get("_id", ""))
        with queued_output_ids_lock:
            queued_output_ids.discard(message_id)
        last_output_time = now
        displayed += 1
    return displayed


def poll_output_messages_once():
    """Move due outputs into the delivery queue without touching the TTY."""
    if mongo is None:
        raise RuntimeError("Terminal storage has not been initialized")
    now = int(time.time())
    messages = mongo.find_many(
        "outputmessages",
        {
            "platform": "wechat",
            "from_user": CHARACTER_ID,
            "to_user": USER_ID,
            "status": "pending",
            "expect_output_timestamp": {"$lte": now},
        },
    )
    messages.sort(key=lambda item: item.get("expect_output_timestamp", 0))

    queued = 0
    for message in messages:
        message_id = str(message.get("_id", ""))
        with queued_output_ids_lock:
            if message_id in queued_output_ids:
                continue
            queued_output_ids.add(message_id)
        output_queue.put(message)
        queued += 1
    return queued


def deliver_due_outputs_once():
    """Poll and display due outputs in one background delivery cycle.

    prompt_toolkit.patch_stdout redraws an active prompt after these writes, so
    reminders stay visible without waiting for Enter and partially typed input
    remains intact.
    """
    queued = poll_output_messages_once()
    displayed = drain_output_queue()
    return queued, displayed


def check_output_messages():
    """Poll and display outputs while prompt_toolkit safely owns the TTY."""
    global running

    while running:
        try:
            deliver_due_outputs_once()
        except Exception:
            pass

        time.sleep(0.5)


def main():
    """主函数"""
    global running

    running = True
    initialize_clients()
    clear_screen()
    print_header()

    prompt_session: PromptSession[str] = PromptSession()

    output_thread = threading.Thread(target=check_output_messages, daemon=True)

    try:
        with patch_stdout():
            output_thread.start()
            print("  [系统] 聊天已启动，等待输入...\n")

            while True:
                try:
                    user_input = prompt_session.prompt(f"  {USER_NAME}: ").strip()
                except EOFError:
                    break

                if not user_input:
                    continue

                if user_input.lower() in ["quit", "exit", "q"]:
                    print("\n  [系统] 正在退出...\n")
                    break

                if user_input.lower() == "clear":
                    clear_screen()
                    print_header()
                    continue

                if user_input.lower() == "help":
                    print("\n  [帮助]")
                    print("   -直接输入消息发送给角色")
                    print("   -试试说 '提醒我5分钟后喝水' 测试提醒功能")
                    print("   -试试说 '晚安' 测试未来消息功能")
                    print("   -输入 'clear' 清屏")
                    print("   -输入 'quit' 退出\n")
                    continue

                send_time, _message_id = send_message(user_input)
                print(f"        [{format_time(send_time)}] ✓ 已发送\n")

    except KeyboardInterrupt:
        print("\n\n  [系统] 收到中断信号，正在退出...\n")

    finally:
        running = False
        output_thread.join(timeout=1.0)
        drain_output_queue()
        if mongo is not None:
            mongo.close()
        if user_dao is not None:
            user_dao.close()
        print("  [系统] 聊天已结束\n")


if __name__ == "__main__":
    main()
