"""عميل بسيط لواجهة تليجرام (بدون مكتبات خارجية)."""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

log = logging.getLogger("zad.tg")
API = "https://api.telegram.org/bot{token}/{method}"


class TelegramError(RuntimeError):
    pass


def btn(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def kb(rows) -> dict:
    return {"inline_keyboard": rows}


class TelegramAPI:
    def __init__(self, token: str, timeout: int = 20):
        self.token = (token or "").strip()
        self.timeout = timeout

    def call(self, method: str, **params):
        if not self.token:
            raise TelegramError("TELEGRAM_BOT_TOKEN غير مضبوط")
        data = json.dumps(params, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            API.format(token=self.token, method=method),
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            log.warning("Telegram %s -> HTTP %s: %s", method, exc.code, body[:400])
            raise TelegramError(f"{method}: HTTP {exc.code} {body[:200]}") from exc
        except Exception as exc:  # شبكة أو مهلة
            log.warning("Telegram %s -> %s", method, exc)
            raise TelegramError(f"{method}: {exc}") from exc
        if not payload.get("ok"):
            raise TelegramError(f"{method}: {payload.get('description')}")
        return payload.get("result")

    # --- رسائل ---
    def send_message(self, chat_id, text, reply_markup=None):
        params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if reply_markup:
            params["reply_markup"] = reply_markup
        return self.call("sendMessage", **params)

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        params = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if reply_markup:
            params["reply_markup"] = reply_markup
        return self.call("editMessageText", **params)

    def answer_callback_query(self, callback_query_id, text=None):
        params = {"callback_query_id": callback_query_id}
        if text:
            params["text"] = text
        return self.call("answerCallbackQuery", **params)

    # --- إدارة الويب هوك والتحديثات ---
    def set_webhook(self, url, secret_token=None):
        params = {"url": url, "allowed_updates": ["message", "callback_query"],
                  "drop_pending_updates": False, "max_connections": 10}
        if secret_token:
            params["secret_token"] = secret_token
        return self.call("setWebhook", **params)

    def delete_webhook(self):
        return self.call("deleteWebhook", drop_pending_updates=False)

    def get_webhook_info(self):
        return self.call("getWebhookInfo")

    def get_updates(self, offset=None, timeout=30):
        params = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        return self.call("getUpdates", **params) or []

    def get_me(self):
        return self.call("getMe")
