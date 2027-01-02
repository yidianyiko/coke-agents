import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[2])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
import asyncio
import os

from dotenv import load_dotenv

load_dotenv()

from util.log_util import get_logger, setup_logging

setup_logging()
logger = get_logger(__name__)

from agent.runner.agent_background_handler import background_handler
from agent.runner.agent_handler import create_handler
from agent.runner.message_processor import consume_stream_batch, get_queue_mode
from dao.mongo import MongoDBBase
from util.redis_client import RedisClient

try:
    import redis  # type: ignore
except ImportError:  # pragma: no cover - optional dependency until redis is installed
    redis = None

NUM_WORKERS = int(os.environ.get("AGENT_WORKERS", 3))


async def run_main_agent(worker_id: int):
    """单个 worker 的消息处理循环"""
    handler = create_handler(worker_id)
    queue_mode = get_queue_mode()
    redis_client = None
    redis_conf = None
    mongo = None

    if queue_mode == "redis":
        if redis is None:
            logger.error("redis-py 未安装，回退到轮询模式")
            queue_mode = "poll"
        else:
            redis_conf = RedisClient.from_config()
            redis_client = redis.Redis(
                host=redis_conf.host, port=redis_conf.port, db=redis_conf.db
            )
            mongo = MongoDBBase()

    while True:
        try:
            if queue_mode == "redis" and redis_client and redis_conf and mongo:
                consume_stream_batch(
                    redis_client,
                    mongo,
                    group=redis_conf.group,
                    stream=redis_conf.stream_key,
                    consumer=f"worker-{worker_id}",
                )
                await handler()
            else:
                await asyncio.sleep(0.5)
                await handler()
        except Exception as e:
            logger.error(f"[Worker-{worker_id}] Error: {e}")


async def run_background_agent():
    while True:
        await asyncio.sleep(1)
        await background_handler()


async def run_whatsapp_channel():
    """WhatsApp 渠道：webhook 入口 + 出口 worker。

    这里以前是一段从没被执行过的死代码：内联的 save_whatsapp_message 调
    `user_dao.find_user_by_platform_id` / `find_character_by_platform_id`，
    而 UserDAO 上这两个方法都不存在。因为 whatsapp.enabled 一直是 false，
    第一条真实消息进来才会炸成 AttributeError。装配逻辑现在住在
    connector/whatsapp/whatsapp_channel.py，可以单测。
    """
    from conf.config import get_config
    from connector.whatsapp.whatsapp_channel import run_whatsapp_channel as run_channel

    await run_channel(get_config())


async def main():
    workers = [run_main_agent(i) for i in range(NUM_WORKERS)]
    workers.append(run_background_agent())
    workers.append(run_whatsapp_channel())

    logger.info(f"🚀 启动 {NUM_WORKERS} 个消息处理 worker")
    from dao.message_dao import ensure_indexes as ensure_message_indexes
    from dao.reminder_dao import ensure_indexes as ensure_reminder_indexes

    ensure_reminder_indexes()
    ensure_message_indexes()

    from agent.runtime.store import MongoRuntimeStore
    from agent.runtime.task_manager import TaskManager

    startup_mongo = MongoDBBase()
    try:
        rt_store = MongoRuntimeStore(db=startup_mongo.db)
        indexes = rt_store.ensure_indexes()
        recovered = TaskManager(rt_store).recover_orphaned(max_age_s=300.0)
        logger.info(
            f"Agent Runtime ready: recovered_tasks={len(recovered)}, "
            f"locks_indexes={list((indexes.get('locks') or {}).keys())}"
        )
    finally:
        startup_mongo.close()

    await asyncio.gather(*workers)


if __name__ == "__main__":
    asyncio.run(main())
