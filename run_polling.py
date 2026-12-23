"""تشغيل البوت بالطريقة العادية (Polling) — للتجربة على اللابتوب أو أي استضافة عملية."""
from __future__ import annotations

import logging
import os
import time

from bot import Bot
from db import Database
from telegram_api import TelegramAPI, TelegramError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("zad.poll")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS = [x.strip() for x in os.environ.get("ADMIN_TELEGRAM_ID", "").replace(";", ",").split(",") if x.strip()]


def main() -> None:
    db = Database()
    db.init()
    api = TelegramAPI(TOKEN)
    bot = Bot(db, api, ADMIN_IDS)
    try:
        api.delete_webhook()
    except TelegramError as exc:
        log.warning("تعذر إيقاف الويب هوك: %s", exc)
    log.info("البوت شغال بالـ Polling. للإيقاف: Ctrl+C")
    offset = None
    while True:
        try:
            updates = api.get_updates(offset=offset, timeout=30)
        except TelegramError as exc:
            log.warning("تعذر جلب التحديثات: %s", exc)
            time.sleep(5)
            continue
        for update in updates:
            bot.handle_update(update)
            offset = int(update["update_id"]) + 1


if __name__ == "__main__":
    main()
