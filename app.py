"""نقطة تشغيل البوت على الاستضافة (Webhook).

يعمل كتطبيق WSGI عادي: أي استضافة بايثون تقدر تشغله،
وكذلك التشغيل المباشر: python app.py
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading

import ar_utils as ar
from bot import Bot
from db import Database
from telegram_api import TelegramAPI, TelegramError

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("zad.app")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS = [x.strip() for x in os.environ.get("ADMIN_TELEGRAM_ID", "").replace(";", ",").split(",") if x.strip()]
SECRET = (os.environ.get("WEBHOOK_SECRET", "").strip()
          or hashlib.sha256(("zad:" + TOKEN).encode("utf-8")).hexdigest()[:32])

_lock = threading.Lock()
_state = {"bot": None, "webhook": ""}


def get_bot() -> Bot:
    """تهيئة مرة واحدة فقط (كسول) حتى تبدأ الاستضافة بسرعة."""
    with _lock:
        if _state["bot"] is None:
            db = Database()
            db.init()
            try:
                db.prune_updates()
            except Exception:  # noqa: BLE001
                log.warning("تعذر تنظيف سجل التحديثات القديمة")
            api = TelegramAPI(TOKEN)
            bot = Bot(db, api, ADMIN_IDS)
            _state["bot"] = bot
            log.info("تم تشغيل البوت | حلقات=%s | إدارة=%s",
                     len(db.circles()), ADMIN_IDS or "غير مضبوطة")
        return _state["bot"]


def base_url(environ) -> str:
    explicit = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = (environ.get("HTTP_HOST") or "").strip()
    name = host.split(":")[0]
    if not name or "." not in name:
        return ""
    if name in ("localhost", "0.0.0.0") or name.replace(".", "").isdigit():
        return ""
    return "https://" + host


def ensure_webhook(environ, force: bool = False) -> str:
    base = base_url(environ)
    if not base:
        return "تعذر تحديد عنوان الموقع، اضبطي PUBLIC_URL."
    url = f"{base}/tg/{SECRET}"
    if _state["webhook"] == url and not force:
        return url
    bot = get_bot()
    try:
        bot.api.set_webhook(url, secret_token=SECRET)
        _state["webhook"] = url
        log.info("تم تسجيل الويب هوك: %s", url)
    except TelegramError as exc:
        log.warning("فشل تسجيل الويب هوك: %s", exc)
        return f"فشل تسجيل الويب هوك: {exc}"
    return url


def status_text() -> str:
    try:
        bot = get_bot()
        counts = bot.db.counts()
        db_kind = "PostgreSQL" if bot.db.is_pg else f"SQLite ({bot.db.path})"
        return (f"زاد الحلقات شغال ✅\n"
                f"قاعدة البيانات: {db_kind}\n"
                f"الحلقات: {counts['circles']} | الطالبات: {counts['students']} | "
                f"المرتبطات: {counts['linked']} | سجلات اليوم: {counts['today']}\n"
                f"التوكن: {'مضبوط' if TOKEN else 'ناقص'}\n"
                f"الإدارة: {', '.join(ADMIN_IDS) if ADMIN_IDS else 'غير مضبوطة'}\n"
                f"الويب هوك: {_state['webhook'] or 'لم يسجل بعد'}\n")
    except Exception as exc:  # noqa: BLE001
        log.exception("خطأ في صفحة الحالة")
        return f"فيه مشكلة: {exc}\n"


def application(environ, start_response):
    path = environ.get("PATH_INFO", "/") or "/"
    method = environ.get("REQUEST_METHOD", "GET").upper()

    if method == "POST" and path.rstrip("/") == f"/tg/{SECRET}":
        if environ.get("HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN", "") != SECRET:
            start_response("403 Forbidden", [("Content-Type", "text/plain; charset=utf-8")])
            return [b"forbidden"]
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        raw = environ["wsgi.input"].read(length) if length else b""
        try:
            update = json.loads(raw.decode("utf-8"))
            get_bot().handle_update(update)
        except Exception:  # noqa: BLE001
            log.exception("خطأ أثناء معالجة تحديث")
        start_response("200 OK", [("Content-Type", "application/json")])
        return [b'{"ok":true}']

    if method == "GET" and path.rstrip("/") in ("", "/"):
        try:
            ensure_webhook(environ)
        except Exception:  # noqa: BLE001
            log.exception("خطأ أثناء ضبط الويب هوك")
        body = status_text()
        start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8")])
        return [body.encode("utf-8")]

    if method == "GET" and path.rstrip("/") == "/setup":
        message = ensure_webhook(environ, force=True)
        start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8")])
        return [("تم ضبط الويب هوك على:\n" + message + "\n\n" + status_text()).encode("utf-8")]

    start_response("404 Not Found", [("Content-Type", "text/plain; charset=utf-8")])
    return [b"not found"]


if __name__ == "__main__":
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True
        allow_reuse_address = True

    port = int(os.environ.get("PORT", "8000"))
    get_bot()
    print(f"زاد الحلقات شغال على المنفذ {port} | التاريخ: {ar.pretty_date()}", flush=True)
    server = make_server("0.0.0.0", port, application, server_class=ThreadingWSGIServer,
                         handler_class=WSGIRequestHandler)
    server.serve_forever()
