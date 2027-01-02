import os
import time
from collections import defaultdict, deque
from typing import Any

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from admin_viewer.repository import ConversationRepository, create_mongo_db
from admin_viewer.security import (
    generate_csrf_token,
    is_sensitive_query,
    redact_query,
)
from admin_viewer.store import AdminStore

DEFAULT_SQLITE_PATH = "data/admin_viewer/admin_viewer.sqlite3"
SESSION_TTL_SECONDS = 8 * 3600
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_ATTEMPTS = 8

_login_attempts: dict[str, deque[int]] = defaultdict(deque)


def create_app(
    *,
    store: AdminStore | None = None,
    repository: ConversationRepository | None = None,
    secret_key: str | None = None,
) -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/admin-static",
    )
    app.secret_key = secret_key or os.environ.get("ADMIN_VIEWER_SECRET_KEY")
    if not app.secret_key:
        raise RuntimeError("ADMIN_VIEWER_SECRET_KEY is required")
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=SESSION_TTL_SECONDS,
    )

    admin_store = store or AdminStore(
        os.environ.get("ADMIN_VIEWER_DB", DEFAULT_SQLITE_PATH)
    )
    admin_store.initialize()
    repo = repository or ConversationRepository(create_mongo_db())

    @app.context_processor
    def inject_csrf() -> dict[str, Any]:
        return {"csrf_token": _ensure_csrf_token()}

    @app.before_request
    def enforce_session_expiry():
        if "username" not in session:
            return None
        expires_at = session.get("expires_at", 0)
        if int(time.time()) > int(expires_at):
            session.clear()
            return redirect(url_for("login"))
        session["expires_at"] = int(time.time()) + SESSION_TTL_SECONDS
        return None

    @app.errorhandler(401)
    def redirect_unauthenticated(_error):
        return redirect(url_for("login"))

    @app.route("/")
    def index():
        if not _current_user():
            return redirect(url_for("login"))
        return redirect(url_for("dashboard"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            return render_template("admin_viewer/login.html")

        _require_csrf()
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        source_ip = request.remote_addr
        if _rate_limited(username, source_ip):
            admin_store.record_audit("login_failure", username, source_ip=source_ip)
            abort(429)

        user = admin_store.authenticate(username, password)
        if user is None:
            _record_login_attempt(username, source_ip)
            admin_store.record_audit("login_failure", username, source_ip=source_ip)
            flash("Invalid username or password", "error")
            return render_template("admin_viewer/login.html"), 401

        session.clear()
        session["username"] = user["username"]
        session["display_name"] = user.get("display_name") or user["username"]
        session["expires_at"] = int(time.time()) + SESSION_TTL_SECONDS
        session["csrf_token"] = generate_csrf_token()
        admin_store.record_audit("login_success", user["username"], source_ip=source_ip)
        return redirect(url_for("dashboard"))

    @app.route("/logout", methods=["POST"])
    def logout():
        _require_auth()
        _require_csrf()
        username = session.get("username")
        admin_store.record_audit("logout", username, source_ip=request.remote_addr)
        session.clear()
        return redirect(url_for("login"))

    @app.route("/dashboard")
    def dashboard():
        _require_auth()
        metrics = repo.get_dashboard_metrics()
        return render_template("admin_viewer/dashboard.html", metrics=metrics)

    @app.route("/conversations")
    def conversations():
        username = _require_auth()
        query = (request.args.get("q") or "").strip()
        platform = (request.args.get("platform") or "wechat").strip() or "wechat"
        page = int(request.args.get("page") or 1)
        if query and is_sensitive_query(query):
            admin_store.record_audit(
                "search",
                username,
                redacted_query=redact_query(query),
                source_ip=request.remote_addr,
            )
            abort(400)
        redacted_query = redact_query(query)
        if query:
            admin_store.record_audit(
                "search",
                username,
                redacted_query=redacted_query,
                source_ip=request.remote_addr,
            )
        rows = repo.list_conversations(keyword=query or None, platform=platform, page=page)
        return render_template(
            "admin_viewer/conversations.html",
            conversations=rows,
            query=redacted_query,
            platform=platform or "",
            page=page,
        )

    @app.route("/conversations/<conversation_id>")
    def conversation_detail(conversation_id: str):
        username = _require_auth()
        detail = repo.get_conversation_detail(conversation_id)
        if detail is None:
            abort(404)
        admin_store.record_audit(
            "conversation_detail",
            username,
            target_id=conversation_id,
            source_ip=request.remote_addr,
        )
        return render_template("admin_viewer/detail.html", conversation=detail)

    @app.route("/conversations/<conversation_id>/messages")
    def conversation_messages(conversation_id: str):
        _require_auth()
        offset = int(request.args.get("offset") or 0)
        limit = int(request.args.get("limit") or 30)
        page = repo.get_message_page(conversation_id, offset=offset, limit=limit)
        if page is None:
            abort(404)
        return jsonify(page)

    def _current_user() -> str | None:
        return session.get("username")

    def _require_auth() -> str:
        username = _current_user()
        if not username:
            abort(401)
        return username

    def _ensure_csrf_token() -> str:
        token = session.get("csrf_token")
        if not token:
            token = generate_csrf_token()
            session["csrf_token"] = token
        return token

    def _require_csrf() -> None:
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not sent or sent != session.get("csrf_token"):
            abort(400)

    return app


def _login_key(username: str, source_ip: str | None) -> str:
    return f"{source_ip or 'unknown'}:{username or 'unknown'}"


def _record_login_attempt(username: str, source_ip: str | None) -> None:
    now = int(time.time())
    key = _login_key(username, source_ip)
    attempts = _login_attempts[key]
    attempts.append(now)
    while attempts and attempts[0] < now - LOGIN_WINDOW_SECONDS:
        attempts.popleft()


def _rate_limited(username: str, source_ip: str | None) -> bool:
    now = int(time.time())
    attempts = _login_attempts[_login_key(username, source_ip)]
    while attempts and attempts[0] < now - LOGIN_WINDOW_SECONDS:
        attempts.popleft()
    return len(attempts) >= LOGIN_MAX_ATTEMPTS


def main() -> None:
    app = create_app()
    host = os.environ.get("ADMIN_VIEWER_HOST", "127.0.0.1")
    port = int(os.environ.get("ADMIN_VIEWER_PORT", "8097"))
    if host != "127.0.0.1":
        raise RuntimeError("ADMIN_VIEWER_HOST must be 127.0.0.1")
    app.run(host=host, port=port)


if __name__ == "__main__":
    main()
