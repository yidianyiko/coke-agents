import copy
import json
import os
import re
from typing import Any

from dotenv import load_dotenv

load_dotenv()

ENV_VAR_PATTERN = re.compile(r"\$\{([^:}]+)(?::([^}]*))?\}")


def _apply_runtime_overrides(conf: dict) -> dict:
    """Apply process-local service endpoints without rewriting tracked config."""
    mongodb = conf.setdefault("mongodb", {})
    redis = conf.setdefault("redis", {})
    string_overrides = (
        ("COKE_MONGODB_HOST", mongodb, "mongodb_ip"),
        ("COKE_MONGODB_PORT", mongodb, "mongodb_port"),
        ("COKE_MONGODB_NAME", mongodb, "mongodb_name"),
        ("COKE_REDIS_HOST", redis, "host"),
        ("COKE_DEFAULT_CHARACTER_ALIAS", conf, "default_character_alias"),
    )
    for env_name, target, key in string_overrides:
        value = os.getenv(env_name)
        if value is not None and value.strip():
            target[key] = value.strip()

    int_overrides = (
        ("COKE_REDIS_PORT", redis, "port"),
        ("COKE_REDIS_DB", redis, "db"),
    )
    for env_name, target, key in int_overrides:
        value = os.getenv(env_name)
        if value is not None and value.strip():
            target[key] = int(value)

    queue_mode = (os.getenv("COKE_QUEUE_MODE") or "").strip().lower()
    if queue_mode:
        if queue_mode not in {"poll", "redis"}:
            raise ValueError("COKE_QUEUE_MODE must be poll or redis")
        conf["queue_mode"] = queue_mode
    return conf


def _expand_env_vars(value: Any) -> Any:
    """Recursively expand ${VAR_NAME} placeholders with environment variables."""
    if isinstance(value, str):

        def replace_env_var(match):
            var_name = match.group(1)
            default = match.group(2)
            env_value = os.getenv(var_name)
            if env_value is not None:
                return env_value
            if default is not None:
                return default
            return match.group(0)

        return ENV_VAR_PATTERN.sub(replace_env_var, value)
    elif isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [_expand_env_vars(item) for item in value]
    else:
        return value


from pathlib import Path

_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


def init_conf():
    conf = {}
    with open(_CONFIG_PATH, mode="r") as f:
        conf = json.load(f)

    conf = _expand_env_vars(conf)

    env = os.getenv("env", "dev")
    server_conf = conf.get(env) or {}
    conf.update(server_conf)
    return _apply_runtime_overrides(conf)


_SECRET_CONFIG_PLACEHOLDERS = {
    ("ecloud", "Authorization"): "${ECLOUD_AUTHORIZATION}",
    ("liblib", "AccessKey"): "${LIBLIB_ACCESS_KEY}",
    ("liblib", "SecretKey"): "${LIBLIB_SECRET_KEY}",
    ("whatsapp", "evolution", "api_key"): "${WHATSAPP_EVOLUTION_API_KEY}",
    ("whatsapp", "cloud_api", "access_token"): "${WHATSAPP_ACCESS_TOKEN}",
    ("whatsapp", "cloud_api", "verify_token"): "${WHATSAPP_VERIFY_TOKEN}",
    ("whatsapp", "cloud_api", "app_secret"): "${WHATSAPP_APP_SECRET}",
}


def _mask_secrets_for_save(conf: dict) -> dict:
    """Return a copy with expanded secret values restored to placeholders."""
    masked = copy.deepcopy(conf)
    for path, placeholder in _SECRET_CONFIG_PLACEHOLDERS.items():
        cur: Any = masked
        for key in path[:-1]:
            if not isinstance(cur, dict):
                cur = None
                break
            cur = cur.get(key)
        if isinstance(cur, dict):
            value = cur.get(path[-1])
            if isinstance(value, str) and value and not value.startswith("${"):
                cur[path[-1]] = placeholder
    return masked


def save_config():
    """保存配置到文件（密钥只写回 ${ENV} 占位符，不写展开后的真实值）"""
    with open(_CONFIG_PATH, mode="w", encoding="utf-8") as f:
        json.dump(_mask_secrets_for_save(CONF), f, ensure_ascii=False, indent=4)


CONF = init_conf()


def get_config() -> dict:
    """Get the global configuration dictionary."""
    return CONF
