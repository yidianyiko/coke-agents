"""Flask server for the local WeChat-style Web Chat simulator.

Usage:
    PYTHONPATH=src python3 -m connector.web_chat.app
"""

from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

from connector.web_chat.service import (
    DEFAULT_MESSAGE_LIMIT,
    DEFAULT_PLATFORM,
    WebChatService,
    build_service_from_config,
)

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_PORT = 8098


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def create_app(*, service: WebChatService | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/web-chat-static",
    )
    chat_service = service or build_service_from_config()

    @app.route("/")
    def index():
        return render_template("web_chat/index.html")

    @app.route("/api/meta")
    def api_meta():
        platform = request.args.get("platform") or DEFAULT_PLATFORM
        try:
            return jsonify(chat_service.get_meta(platform=platform))
        except Exception as exc:
            return jsonify({"error": f"读取数据库元数据失败: {exc}"}), 503

    @app.route("/api/messages", methods=["GET"])
    def api_get_messages():
        user_id = request.args.get("user_id") or ""
        character_id = request.args.get("character_id") or ""
        platform = request.args.get("platform") or DEFAULT_PLATFORM
        deliver_due = _parse_bool(request.args.get("deliver"), True)
        include_future = _parse_bool(request.args.get("include_future"), True)
        try:
            limit = int(request.args.get("limit") or DEFAULT_MESSAGE_LIMIT)
        except ValueError:
            limit = DEFAULT_MESSAGE_LIMIT
        try:
            timeline = chat_service.get_timeline(
                user_id,
                character_id,
                platform=platform,
                limit=limit,
                deliver_due=deliver_due,
                include_future=include_future,
            )
            return jsonify(timeline)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"读取消息失败: {exc}"}), 503

    @app.route("/api/messages", methods=["POST"])
    def api_send_message():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            created = chat_service.send_message(
                str(payload.get("user_id") or ""),
                str(payload.get("character_id") or ""),
                str(payload.get("text") or ""),
                platform=str(payload.get("platform") or DEFAULT_PLATFORM),
            )
            return jsonify(created), 201
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"发送消息失败: {exc}"}), 503

    @app.route("/api/users/test", methods=["POST"])
    def api_create_test_user():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            user = chat_service.create_test_user(
                str(payload.get("nickname") or ""),
                platform=str(payload.get("platform") or DEFAULT_PLATFORM),
            )
            return jsonify(user), 201
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"创建测试用户失败: {exc}"}), 503

    @app.route("/api/snapshot/users", methods=["GET"])
    def api_snapshot_users():
        keyword = request.args.get("q") or ""
        try:
            limit = int(request.args.get("limit") or 40)
        except ValueError:
            limit = 40
        try:
            users = chat_service.list_snapshot_users(keyword=keyword, limit=limit)
            return jsonify(
                {
                    "snapshot_db_name": chat_service.snapshot_db_name,
                    "users": users,
                }
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"读取快照用户失败: {exc}"}), 503

    @app.route("/api/snapshot/clone", methods=["POST"])
    def api_snapshot_clone():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        user_id = str(payload.get("user_id") or "")
        pause_overdue = bool(payload.get("pause_overdue_reminders"))
        try:
            result = chat_service.clone_snapshot_user(
                user_id,
                pause_overdue_reminders=pause_overdue,
            )
            return jsonify(result), 201
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": f"克隆快照用户失败: {exc}"}), 503

    return app


def validate_bind_host(host: str, *, allow_non_loopback: bool = False) -> str:
    cleaned = (host or "127.0.0.1").strip()
    if cleaned not in LOOPBACK_HOSTS and not allow_non_loopback:
        raise RuntimeError(
            "WEB_CHAT_HOST must be loopback (127.0.0.1/localhost) unless "
            "WEB_CHAT_ALLOW_NON_LOOPBACK=1 is set"
        )
    return cleaned


def main() -> None:
    load_dotenv()
    host = validate_bind_host(
        os.environ.get("WEB_CHAT_HOST", "127.0.0.1"),
        allow_non_loopback=os.environ.get("WEB_CHAT_ALLOW_NON_LOOPBACK") == "1",
    )
    port = int(os.environ.get("WEB_CHAT_PORT", str(DEFAULT_PORT)))
    app = create_app()
    print(f"WeChat Web Chat Simulator running at http://{host}:{port}/")
    app.run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()
