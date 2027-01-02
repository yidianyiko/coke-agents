"""
统一日志配置模块
从 .env 读取 LOG_LEVEL，配置带时间戳和日志等级的格式
"""

import logging
import os

from dotenv import load_dotenv

load_dotenv()

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

LOG_FORMAT = "%(asctime)s-%(levelname)s-%(name)s-%(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

NOISY_LOGGERS = [
    "pymongo",
    "urllib3",
    "httpx",
    "httpcore",
    "openai",
    "asyncio",
    "dashscope",
]

_initialized = False


def setup_logging():
    """初始化全局日志配置，只执行一次"""
    global _initialized
    if _initialized:
        return

    logging.basicConfig(
        level=getattr(logging, LOG_LEVEL, logging.INFO),
        format=LOG_FORMAT,
        datefmt=DATE_FORMAT,
        force=True,
    )

    for noisy_logger in NOISY_LOGGERS:
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    _initialized = True


def get_logger(name: str) -> logging.Logger:
    """获取 logger，自动确保日志已配置"""
    setup_logging()
    return logging.getLogger(name)
