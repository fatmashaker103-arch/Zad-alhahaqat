"""نقطة تشغيل البوت على Vercel: الملف ده لوحده كفاية.

Vercel بيعرض api/index.py على المسار /api، وبيستدعي الكلاس handler مع كل طلب.
أول ما تفتحي الصفحة /api بيتسجل الويب هوك عند تليجرام أوتوماتيك.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bot import Bot
from db import Database
from telegram_api import TelegramAPI, TelegramError

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("zad.vercel")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS = [x.strip() for x in os.environ.get("ADMIN_TELEGRAM_ID", "").replace(";", ",").split(",") if x.strip()]
SECRET = os.environ.get("WEBHOOK_SECRET", "").strip() or hashlib.sha256(("zad:" + TOKEN).encode("utf-8")).hexdigest()[:32]

_bot = None


def get_bot():
    """اتصال واحد لكل نسخة شغالة من الدالة."""
    global _bot
    if _bot is None:
        db = Database()
        db.init()
        _bot = Bot(db, TelegramAPI(TOKEN), ADMIN_IDS)
        log.info("تشغيل على Vercel | حلقات=%s | إدارة=%s", len(db.circles()), ADMIN_IDS or "غير مضبوطة")
    return _bot


def site_url(headers):
    """عنوان الموقع: من متغيرات Vercel، وإلا من الطلب نفسه."""
    explicit = (os.environ.get("PUBLIC_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    for key in ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value.rstrip("/") if value.startswith("http") else "https://" + value
    host = (headers.get("x-forwarded-host") or headers.get("host") or "").split(",")[0].strip()
    if not host:
        return ""
    return "https://" + host


WEBHOOK_UPDATES = ["message", "callback_query", "chat_member", "my_chat_member"]
WEBHOOK_VERSION = "2"


def ensure_webhook(headers, force=False):
    base = site_url(headers)
    if not base:
        return "تعذر تحديد عنوان الموقع."
    url = base + "/api"
    bot = get_bot()
    try:
        if (not force and bot.db.setting("webhook_url", "") == url
                and bot.db.setting("webhook_version", "") == WEBHOOK_VERSION):
            return url
        bot.api.call("setWebhook", url=url, secret_token=SECRET,
                     allowed_updates=WEBHOOK_UPDATES, max_connections=10,
                     drop_pending_updates=False)
        bot.db.set_setting("webhook_url", url)
        bot.db.set_setting("webhook_version", WEBHOOK_VERSION)
        log.info("تم تسجيل الويب هوك: %s", url)
        return url
    except TelegramError as exc:
        log.warning("فشل تسجيل الويب هوك: %s", exc)
        return "فشل تسجيل الويب هوك: " + str(exc)


def status_text(headers):
    try:
        bot = get_bot()
        counts = bot.db.counts()
        kind = "PostgreSQL" if bot.db.is_pg else "SQLite"
        lines = [
            "زاد الحلقات شغال ✅",
            "قاعدة البيانات: " + kind,
            "الحلقات: %s | الطالبات: %s | المرتبطات: %s | سجلات اليوم: %s" % (
                counts["circles"], counts["students"], counts["linked"], counts["today"]),
            "التوكن: " + ("مضبوط" if TOKEN else "ناقص"),
            "الإدارة: " + (", ".join(ADMIN_IDS) if ADMIN_IDS else "غير مضبوطة"),
            "الويب هوك: " + (bot.db.setting("webhook_url", "") or "لم يسجل بعد"),
        ]
        return "\n".join(lines)
    except Exception as exc:
        log.exception("خطأ في صفحة الحالة")
        return "فيه مشكلة: " + str(exc)


def tick_key():
    """مفتاح نداء الجدولة: TICK_KEY، وإلا سر الويب هوك."""
    return (os.environ.get("TICK_KEY", "").strip() or SECRET)


def tick_response(path):
    """نداء الجدولة: بينزّل رسايل الحلقات اللي جاي وقتها."""
    from urllib.parse import parse_qs, urlparse
    given = (parse_qs(urlparse(path or "").query).get("key") or [""])[0]
    if not given or given != tick_key():
        return 403, "forbidden"
    try:
        return 200, get_bot().tick()
    except Exception as exc:
        log.exception("خطأ في الجدولة")
        return 200, "error: " + str(exc)


def handle(method, headers, body, path=""):
    """منطق الطلب كله في دالة عادية عشان يتختبر من غير سيرفر."""
    if method == "GET" and "tick=1" in (path or ""):
        try:
            ensure_webhook(headers)
        except Exception:
            log.exception("خطأ أثناء ضبط الويب هوك")
        return tick_response(path)
    if method == "POST":
        if headers.get("x-telegram-bot-api-secret-token", "") != SECRET:
            return 403, "forbidden"
        try:
            get_bot().handle_update(json.loads(body.decode("utf-8") or "{}"))
        except Exception:
            log.exception("خطأ أثناء معالجة تحديث")
        return 200, '{"ok":true}'
    try:
        ensure_webhook(headers, force="setup=1" in (path or ""))
    except Exception:
        log.exception("خطأ أثناء ضبط الويب هوك")
    return 200, status_text(headers)


class handler(BaseHTTPRequestHandler):
    """الكلاس اللي Vercel بيستدعيه مع كل طلب."""

    def _run(self, method):
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length else b""
        headers = {key.lower(): value for key, value in self.headers.items()}
        status, text = handle(method, headers, body, self.path)
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._run("GET")

    def do_POST(self):
        self._run("POST")

    def log_message(self, fmt, *args):
        return
