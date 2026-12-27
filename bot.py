"""منطق بوت «زاد الحلقات القرآنية»."""
from __future__ import annotations

import json
import logging
import random
import re

import ar_utils as ar
from telegram_api import TelegramAPI, TelegramError, btn, kb

log = logging.getLogger("zad.bot")

KINDS = {"hifz": "الحفظ", "murajaa": "المراجعة", "tasmee": "التسميع"}
KIND_EMOJI = {"hifz": "✅", "murajaa": "🔁", "tasmee": "🎧"}

# حالات الجلسة (خطوات الإدارة)
ST_STUDENT_NAME = "student_name"
ST_STUDENT_CIRCLE = "student_circle"
ST_TEACHER_NAME = "teacher_name"
ST_TEACHER_CIRCLE = "teacher_circle"
ST_TEACHER_ID = "teacher_id"
ST_CIRCLE_NAME = "circle_name"
ST_FOLLOW = "follow_query"
ST_STUDENT_BULK = "student_bulk"
ST_STUDENT_BULK_CIRCLE = "student_bulk_circle"

MAX_TEXT = 3500


def chunks(text: str, size: int = MAX_TEXT):
    """تقسيم الرسائل الطويلة على حدود الأسطر."""
    text = text or ""
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        if cut < size // 2:
            cut = size
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    if text:
        yield text


def parse_names(text: str):
    """تقسيم قايمة أسماء ملزوقة: سطر جديد أو فاصلة عربية/إنجليزية."""
    raw = text or ""
    for sep in ("،", ",", "؛", ";", "|", "\n"):
        raw = raw.replace(sep, "\n")
    out, seen = [], set()
    for line in raw.split("\n"):
        name = re.sub(r"^[\s\-–—•*.)#\d]+", "", line.strip()).strip()
        name = " ".join(name.split())
        if not (2 <= len(name) <= 60) or name.startswith("/"):
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _clean_name(text: str) -> str:
    name = " ".join((text or "").split())
    if len(name) < 2 or len(name) > 60:
        return ""
    if name.startswith("/"):
        return ""
    return name


class Bot:
    def __init__(self, database, api: TelegramAPI, admin_ids=()):
        self.db = database
        self.api = api
        self.admin_ids = [int(x) for x in admin_ids if str(x).strip().isdigit()]
        for admin_id in self.admin_ids:
            self.db.add_staff(admin_id, "الإدارة", "admin", None)

    # ==================== المدخل ====================
    def handle_update(self, update: dict) -> None:
        if not update:
            return
        update_id = update.get("update_id")
        if update_id is not None and not self.db.first_time(int(update_id)):
            log.info("تحديث مكرر: %s", update_id)
            return
        try:
            if "message" in update:
                self.on_message(update["message"])
            elif "callback_query" in update:
                self.on_callback(update["callback_query"])
            elif "chat_member" in update:
                self.on_chat_member(update["chat_member"])
            elif "my_chat_member" in update:
                self.on_chat_member(update["my_chat_member"])
        except TelegramError as exc:
            log.warning("خطأ تليجرام: %s", exc)
        except Exception as exc:  # noqa: BLE001
            log.exception("خطأ غير متوقع أثناء معالجة التحديث")
            self._report_error(update, exc)

    def _report_error(self, update: dict, exc: Exception) -> None:
        chat_id = None
        if "message" in update:
            chat_id = (update["message"].get("chat") or {}).get("id")
        elif "callback_query" in update:
            chat_id = ((update["callback_query"].get("message") or {}).get("chat") or {}).get("id")
        if chat_id:
            try:
                self.api.send_message(chat_id, "حصل خطأ مؤقت عندنا 🙏 جربي تاني بعد لحظة.")
            except Exception:  # noqa: BLE001
                pass
        import datetime
        last = self.db.setting("last_error_notice", "")
        now = ar.now()
        if last:
            try:
                if (now - datetime.datetime.fromisoformat(last)).total_seconds() < 3600:
                    return
            except Exception:  # noqa: BLE001
                pass
        self.db.set_setting("last_error_notice", now.isoformat(timespec="seconds"))
        for admin_id in self.admin_ids:
            try:
                self.api.send_message(admin_id, f"⚠️ خطأ في البوت:\n{type(exc).__name__}: {exc}"[:600])
            except Exception:  # noqa: BLE001
                pass

    # ==================== الجدولة ====================
    def tick(self) -> str:
        """بتتنادى من برّه (cron) عشان تنزّل رسايل الحلقات في مواعيدها."""
        import group_mode
        return group_mode.tick(self)

    def on_chat_member(self, payload: dict) -> None:
        """تحديثات عضوية الجروب (دخول/خروج/ترقية)."""
        import group_mode
        return group_mode.on_chat_member(self, payload)

    # ==================== الأدوار ====================
    def role(self, telegram_id: int):
        staff = self.db.staff(telegram_id)
        if staff:
            return staff
        student = self.db.student_by_telegram(telegram_id)
        if student:
            return dict(student, role="student")
        return None

    # ==================== الرسائل ====================
    def on_message(self, msg: dict) -> None:
        if (msg.get("chat") or {}).get("type") in ("group", "supergroup"):
            import group_mode
            return group_mode.on_group_message(self, msg)
        chat_id = msg["chat"]["id"]
        tid = msg.get("from", {}).get("id") or chat_id
        text = (msg.get("text") or "").strip()
        role = self.role(tid)

        if text.startswith("/start") or text.lower() in ("start", "ابدأ", "/help", "مساعدة", "/menu"):
            self.db.clear_session(tid)
            return self.greet(chat_id, tid, role)

        if role is not None:
            session = self.db.session(tid)
            if session and session.get("state"):
                if self.run_flow(chat_id, tid, role, session, text):
                    return

        if role is None:
            return self.try_link(chat_id, tid, text)

        if role["role"] == "student":
            return self.send(chat_id, "وصلت رسالتك 🌿 اختاري من الأزرار:",
                             self.student_kb())
        if role["role"] == "teacher":
            return self.teacher_menu(chat_id, role, note="اختاري من القائمة 👇")
        return self.admin_menu(chat_id, note="اختاري من القائمة 👇")

    def greet(self, chat_id: int, tid: int, role) -> None:
        if role is None:
            return self.send(
                chat_id,
                "أهلاً بيكي في «زاد الحلقات القرآنية» 🌿\n\n"
                "البوت ده لحلقات التحفيظ: بتسجلي فيه وردك اليومي، والمعلمة بتتابع من غير ما تسأل.\n\n"
                "لو معلمتك سجّلتك، ابعتيلي كود الربط اللي واخداه منها (٦ أرقام).\n"
                "لو لسه مش مسجّلة، كلمي معلمتك وهي تسجلك وتديكي الكود.",
            )
        if role["role"] == "student":
            return self.student_menu(chat_id, role, note=f"أهلاً بيكي يا {role['name']} 🌿")
        if role["role"] == "teacher":
            return self.teacher_menu(chat_id, role)
        return self.admin_menu(chat_id)

    def try_link(self, chat_id: int, tid: int, text: str) -> None:
        code = ar.normalize_digits(text)
        paused = self.db.student_any_by_telegram(tid)
        if paused and not int(paused.get("active", 1)):
            return self.send(chat_id, "حسابك موقوف حاليًا عند الإدارة. كلمي معلمتك ترجع تفعّله.")
        if code.isdigit() and 4 <= len(code) <= 8:
            result = self.db.link_student(code, tid)
            if result and not result.get("error"):
                return self.student_menu(chat_id, dict(result, role="student"),
                                         note=f"تم الربط ✅ أهلاً بيكي يا {result['name']} 🌿")
            if result and result.get("error") == "used":
                return self.send(chat_id, "الكود ده مستخدم بالفعل على حساب تاني. كلمي معلمتك تجدد لك الكود.")
            if result and result.get("error") == "other":
                return self.send(chat_id, "حسابك على تليجرام مرتبط باسم تاني عندنا. كلمي معلمتك.")
        return self.send(
            chat_id,
            "الكود مش صح أو مش موجود 🤔\n"
            "تأكدي إنك بتكتبي الـ٦ أرقام زي ما معلمتك بعتتهم، وجربي تاني.\n"
            "لو المشكلة مستمرة، كلمي معلمتك.",
        )

    # ==================== لوحات ====================
    def admin_menu(self, chat_id: int, note: str = "", mid: int = None) -> None:
        counts = self.db.counts()
        text = (
            "🕌 «زاد الحلقات القرآنية»\n"
            "━━━━━━━━━━━━━━\n"
            f"👩‍🎓 الطالبات: {ar.num(counts['students'])} (مرتبطة: {ar.num(counts['linked'])})\n"
            f"📚 الحلقات: {ar.num(counts['circles'])}\n"
            f"📝 تسجيلات النهاردة: {ar.num(counts['today'])}\n"
        )
        if note:
            text += f"\n{note}"
        self.show(chat_id, mid, text, self.admin_kb())

    def admin_kb(self) -> dict:
        return kb([
            [btn("👩‍🎓 الطالبات", "m:students"), btn("📚 الحلقات", "m:circles")],
            [btn("🧑‍🏫 المعلمات", "m:teachers"), btn("📊 التقارير", "m:reports")],
            [btn("📣 رسايل الجروب", "me:menu"), btn("👥 مين في الجروب", "me:members")],
            [btn("📅 مواعيد الحلقات", "me:list"), btn("ℹ️ معلومات البوت", "m:info")],
        ])

    def students_kb(self) -> dict:
        return kb([
            [btn("➕ إضافة طالبة", "st:add"), btn("📋 إضافة قايمة أسماء", "st:bulk")],
            [btn("👥 قائمة الطالبات", "st:list"), btn("🔑 أكواد الربط", "st:codes")],
            [btn("🔎 متابعة طالبة", "st:follow"), btn("⬅️ رجوع", "m:admin")],
        ])

    def circles_kb(self) -> dict:
        return kb([
            [btn("➕ إضافة حلقة", "ci:add"), btn("📚 عرض الحلقات", "ci:list")],
            [btn("⬅️ رجوع", "m:admin")],
        ])

    def teachers_kb(self) -> dict:
        return kb([
            [btn("➕ إضافة معلمة", "te:add"), btn("📋 المعلمات", "te:list")],
            [btn("⬅️ رجوع", "m:admin")],
        ])

    def reports_kb(self) -> dict:
        return kb([
            [btn("📊 تقرير اليوم", "rp:today"), btn("🗓 تقرير الأسبوع", "rp:week")],
            [btn("🔔 تذكير المتأخرات", "rp:remind")],
            [btn("⬅️ رجوع", "m:admin")],
        ])

    def student_kb(self) -> dict:
        return kb([
            [btn("✅ أتممت ورد الحفظ", "s:hifz")],
            [btn("🔁 أتممت المراجعة", "s:murajaa")],
            [btn("🎧 أتممت التسميع", "s:tasmee")],
            [btn("📅 سجلي هذا الأسبوع", "s:week"), btn("❓ مساعدة", "s:help")],
        ])

    def teacher_kb(self) -> dict:
        return kb([
            [btn("📊 تقرير اليوم", "t:today"), btn("🗓 تقرير الأسبوع", "t:week")],
            [btn("👩‍🎓 طالباتي", "t:students")],
        ])

    def student_menu(self, chat_id: int, student: dict, note: str = "", mid: int = None) -> None:
        today = ar.today_str()
        counts = self.db.student_counts(student["id"], today, today)
        done = [KINDS[k] for k in KINDS if counts.get(k)]
        text = (note + "\n\n" if note else "")
        text += f"👩‍🎓 {student['name']} — حلقة {student.get('circle_name') or '—'}\n"
        text += f"📅 {ar.pretty_date()}\n"
        text += ("✅ اتسجل النهاردة: " + "، ".join(done)) if done else "لسه مفيش ورد مسجل النهاردة 🌱"
        self.show(chat_id, mid, text, self.student_kb())

    def teacher_menu(self, chat_id: int, teacher: dict, note: str = "", mid: int = None) -> None:
        circle = teacher.get("circle_name") or "غير متعينة على حلقة"
        text = f"🧑‍🏫 أهلاً {teacher['name']}\nحلقتك: {circle}\n"
        if note:
            text += f"\n{note}"
        self.show(chat_id, mid, text, self.teacher_kb())

    # ==================== إرسال ====================
    def send(self, chat_id: int, text: str, markup: dict = None) -> bool:
        for index, part in enumerate(chunks(text)):
            self.api.send_message(chat_id, part, markup if index == 0 or markup is None else None)
        return True

    def show(self, chat_id: int, mid, text: str, markup: dict) -> bool:
        """تعديل الرسالة إن أمكن، وإلا إرسال رسالة جديدة."""
        if mid:
            try:
                self.api.edit_message_text(chat_id, mid, text, markup)
                return True
            except TelegramError:
                pass
        return self.send(chat_id, text, markup)

    # ==================== الأزرار ====================
    def on_callback(self, cq: dict) -> None:
        tid = cq["from"]["id"]
        msg = cq.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        mid = msg.get("message_id")
        data = cq.get("data") or ""
        if data.startswith(("g:", "me:")):
            import group_mode
            return group_mode.on_group_callback(self, cq)
        try:
            self.api.answer_callback_query(cq["id"])
        except TelegramError:
            pass
        if not chat_id:
            return
        role = self.role(tid)
        if role is None:
            return self.send(chat_id, "حسابك مش مسجل عندنا. ابعتيلي كود الربط من معلمتك.")

        if data == "noop":
            return

        if data.startswith("s:"):
            if role["role"] != "student":
                return self.send(chat_id, "الأزرار دي للطالبات.")
            return self.student_action(chat_id, mid, role, data[2:])

        if data.startswith("t:"):
            if role["role"] not in ("teacher", "admin"):
                return self.send(chat_id, "الأزرار دي للمعلمات.")
            return self.teacher_action(chat_id, role, data[2:])

        if data.startswith(("m:", "st:", "ci:", "te:", "rp:", "pick:")):
            if role["role"] != "admin":
                return self.send(chat_id, "الشاشة دي للإدارة بس.")
            return self.admin_action(chat_id, mid, role, data)

    # ==================== أفعال الطالبة ====================
    def student_action(self, chat_id: int, mid, student: dict, action: str) -> None:
        if action in KINDS:
            day = ar.today_str()
            created = self.db.add_record(student["id"], action, day)
            week = self.db.student_counts(student["id"], ar.days_back(6), day)
            if created:
                text = (f"{KIND_EMOJI[action]} تم تسجيل {KINDS[action]} النهاردة\n"
                        f"📅 {ar.pretty_date(day)}\n"
                        f"إجمالي {KINDS[action]} هذا الأسبوع: {ar.num(week[action])} من ٧\n\n"
                        "ربنا يبارك في وردك 🌿")
            else:
                text = (f"{KIND_EMOJI[action]} {KINDS[action]} مسجل بالفعل النهاردة\n"
                        f"📅 {ar.pretty_date(day)}\n\n"
                        "مش محتاجة تسجليه تاني، ربنا يتقبل 🌿")
            return self.show(chat_id, mid, text, self.student_kb())

        if action == "week":
            start, end = ar.days_back(6), ar.today_str()
            counts = self.db.student_counts(student["id"], start, end)
            last = self.db.last_record_day(student["id"])
            text = (f"📅 سجلك آخر ٧ أيام ({ar.week_range_label()})\n"
                    f"👩‍🎓 {student['name']} — حلقة {student.get('circle_name') or '—'}\n"
                    "━━━━━━━━━━━━━━\n"
                    f"✅ الحفظ: {ar.num(counts['hifz'])} من ٧\n"
                    f"🔁 المراجعة: {ar.num(counts['murajaa'])} من ٧\n"
                    f"🎧 التسميع: {ar.num(counts['tasmee'])} من ٧\n"
                    "━━━━━━━━━━━━━━\n"
                    f"آخر تسجيل: {ar.pretty_date(last) if last else 'مفيش'} 🌿")
            return self.show(chat_id, mid, text, self.student_kb())

        return self.show(chat_id, mid,
                         "الأزرار دي لتسجيل وردك اليومي:\n"
                         "✅ الحفظ — 🔁 المراجعة — 🎧 التسميع\n"
                         "كل زرار بيتسجل مرة واحدة في اليوم، وباسمك وتاريخ اليوم.",
                         self.student_kb())

    # ==================== أفعال المعلمة ====================
    def teacher_action(self, chat_id: int, teacher: dict, action: str) -> None:
        circle_id = teacher.get("circle_id")
        if not circle_id:
            return self.send(chat_id, "حسابك مش متعين على حلقة. كلمي الإدارة تحدد لك حلقتك.")
        if action == "today":
            return self.send(chat_id, self.report_today(circle_id))
        if action == "week":
            return self.send(chat_id, self.report_week(circle_id))
        if action == "students":
            return self.send(chat_id, self.students_list(circle_id))

    # ==================== أفعال الإدارة ====================
    def admin_action(self, chat_id: int, mid, role: dict, data: str) -> None:
        if data.startswith("m:"):
            self.db.clear_session(role["telegram_id"])
        if data == "m:admin":
            return self.admin_menu(chat_id, mid=mid)
        if data == "m:students":
            return self.show(chat_id, mid, "👩‍🎓 إدارة الطالبات\nاختاري:", self.students_kb())
        if data == "m:circles":
            return self.show(chat_id, mid, "📚 الحلقات\nاختاري:", self.circles_kb())
        if data == "m:teachers":
            return self.show(chat_id, mid, "🧑‍🏫 المعلمات\nاختاري:", self.teachers_kb())
        if data == "m:reports":
            return self.show(chat_id, mid, "📊 التقارير\nاختاري:", self.reports_kb())
        if data == "m:info":
            return self.show(chat_id, mid, self.info_text(), self.admin_kb())

        if data == "st:add":
            self.db.set_session(role["telegram_id"], ST_STUDENT_NAME, "{}")
            return self.show(chat_id, mid, "➕ إضافة طالبة\n\nاكتبي اسم الطالبة كاملًا:", kb([[btn("إلغاء", "m:admin")]]))
        if data == "st:bulk":
            self.db.set_session(role["telegram_id"], ST_STUDENT_BULK, "{}")
            return self.show(chat_id, mid,
                             "📋 إضافة قايمة أسماء\n\n"
                             "الصقي الأسماء كلها في رسالة واحدة:\n"
                             "كل اسم في سطر، أو بينهم فاصلة.\n\n"
                             "مثال:\nآية محمد\nسارة أحمد\nمنى سعيد\n\n"
                             "وبعدين تختاري الحلقة مرة واحدة للكل.",
                             kb([[btn("إلغاء", "m:students")]]))
        if data == "st:codes":
            return self.show(chat_id, mid, self.codes_text(), self.students_kb())
        if data == "st:list":
            return self.send(chat_id, self.students_list(None))
        if data == "st:follow":
            self.db.set_session(role["telegram_id"], ST_FOLLOW, "{}")
            return self.show(chat_id, mid, "🔎 متابعة طالبة\n\nاكتبي جزء من اسم الطالبة:",
                             kb([[btn("إلغاء", "m:admin")]]))
        if data.startswith("st:one:"):
            return self.show(chat_id, mid, self.student_card(int(data.split(":")[2])), self.student_card_kb(int(data.split(":")[2])))
        if data.startswith("st:toggle:"):
            sid = int(data.split(":")[2])
            student = self.db.student(sid)
            if student:
                self.db.set_student_active(sid, not int(student["active"]))
                state = "اتفعلت" if not int(student["active"]) else "اتوقفت"
                return self.show(chat_id, mid, self.student_card(sid), self.student_card_kb(sid))
            return
        if data.startswith("st:unlink:"):
            sid = int(data.split(":")[2])
            self.db.reset_student_link(sid)
            return self.show(chat_id, mid, self.student_card(sid), self.student_card_kb(sid))

        if data == "ci:add":
            self.db.set_session(role["telegram_id"], ST_CIRCLE_NAME, "{}")
            return self.show(chat_id, mid, "➕ إضافة حلقة\n\nاكتبي اسم الحلقة:", kb([[btn("إلغاء", "m:admin")]]))
        if data == "ci:list":
            return self.show(chat_id, mid, self.circles_text(), self.circles_kb())

        if data == "te:add":
            self.db.set_session(role["telegram_id"], ST_TEACHER_NAME, "{}")
            return self.show(chat_id, mid, "➕ إضافة معلمة\n\nاكتبي اسم المعلمة:", kb([[btn("إلغاء", "m:admin")]]))
        if data == "te:list":
            return self.show(chat_id, mid, self.teachers_text(), self.teachers_kb())

        if data == "rp:today":
            return self.send(chat_id, self.report_today(None))
        if data == "rp:week":
            return self.send(chat_id, self.report_week(None))
        if data == "rp:remind":
            return self.show(chat_id, mid,
                             "🔔 تذكير المتأخرات\n\nهيتحول تذكير لكل الطالبات اللي لسه ما سجلوش "
                             "ورد الحفظ النهاردة، في كل الحلقات.\n\nأكملي؟",
                             kb([[btn("✅ ابعت التذكير", "rp:remind:go")], [btn("إلغاء", "m:reports")]]))
        if data == "rp:remind:go":
            return self.do_remind(chat_id, mid)

        if data.startswith("pick:sc:"):
            return self.create_student(chat_id, mid, role["telegram_id"], int(data.split(":")[2]))
        if data.startswith("pick:bc:"):
            return self.create_students_bulk(chat_id, mid, role["telegram_id"], int(data.split(":")[2]))
        if data.startswith("pick:tc:"):
            session = self.db.session(role["telegram_id"])
            payload = json.loads((session or {}).get("payload") or "{}")
            payload["circle_id"] = int(data.split(":")[2])
            self.db.set_session(role["telegram_id"], ST_TEACHER_ID, json.dumps(payload, ensure_ascii=False))
            return self.show(chat_id, mid,
                             "آخر خطوة: ابعتيلي رقم تليجرام الخاص بالمعلمة (أرقام بس).\n\n"
                             "طريقة الحصول عليه: المعلمة تفتح تليجرام وتكلم @userinfobot "
                             "وترد عليه، وهو يبعتلها رقم id، تبعتهولك.",
                             kb([[btn("إلغاء", "m:admin")]]))

    # ==================== خطوات الإضافة ====================
    def run_flow(self, chat_id: int, tid: int, role: dict, session: dict, text: str) -> bool:
        if role["role"] != "admin":
            self.db.clear_session(tid)
            return False
        state = session.get("state")
        if state in ("meeting_time", "meeting_surah", "daily_time"):
            import group_mode
            return group_mode.on_private_text(self, chat_id, tid, session, text)
        try:
            payload = json.loads(session.get("payload") or "{}")
        except Exception:
            payload = {}

        if state == ST_STUDENT_NAME:
            name = _clean_name(text)
            if not name:
                self.send(chat_id, "اكتبي اسم الطالبة (حرفين على الأقل).")
                return True
            self.db.set_session(tid, ST_STUDENT_CIRCLE, json.dumps({"name": name}, ensure_ascii=False))
            self.send(chat_id, f"الاسم: {name}\nاختاري الحلقة:", self.circle_pick_kb("sc"))
            return True

        if state == ST_STUDENT_CIRCLE:
            self.send(chat_id, "اختاري الحلقة من الأزرار 👆", self.circle_pick_kb("sc"))
            return True

        if state == ST_CIRCLE_NAME:
            name = _clean_name(text)
            if not name:
                self.send(chat_id, "اكتبي اسم الحلقة (حرفين على الأقل).")
                return True
            created = self.db.add_circle(name)
            self.db.clear_session(tid)
            note = f"✅ اتضافت حلقة {name}" if created else f"حلقة {name} موجودة بالفعل"
            self.admin_menu(chat_id, note=note)
            return True

        if state == ST_TEACHER_NAME:
            name = _clean_name(text)
            if not name:
                self.send(chat_id, "اكتبي اسم المعلمة (حرفين على الأقل).")
                return True
            self.db.set_session(tid, ST_TEACHER_CIRCLE, json.dumps({"name": name}, ensure_ascii=False))
            self.send(chat_id, f"الاسم: {name}\nاختاري حلقتها:", self.circle_pick_kb("tc"))
            return True

        if state == ST_TEACHER_CIRCLE:
            self.send(chat_id, "اختاري الحلقة من الأزرار 👆", self.circle_pick_kb("tc"))
            return True

        if state == ST_TEACHER_ID:
            digits = ar.normalize_digits(text)
            if not digits.isdigit() or len(digits) < 5:
                self.send(chat_id, "الرقم لازم يكون أرقام بس (زي 123456789). جربي تاني أو اضغطي إلغاء.")
                return True
            self.db.add_staff(int(digits), payload.get("name", "معلمة"), "teacher", payload.get("circle_id"))
            self.db.clear_session(tid)
            self.admin_menu(chat_id, note=f"✅ اتضافت المعلمة {payload.get('name')} على الحلقة")
            return True

        if state == ST_STUDENT_BULK:
            names = parse_names(text)
            if not names:
                self.send(chat_id, "مفيش أسماء واضحة في الرسالة 🤔\nابعتي كل اسم في سطر، أو بينهم فاصلة.")
                return True
            self.db.set_session(tid, ST_STUDENT_BULK_CIRCLE, json.dumps({"names": names}, ensure_ascii=False))
            self.send(chat_id, f"لقيت {ar.num(len(names))} اسم.\nاختاري الحلقة مرة واحدة للكل:",
                      self.circle_pick_kb("bc"))
            return True

        if state == ST_STUDENT_BULK_CIRCLE:
            self.send(chat_id, "اختاري الحلقة من الأزرار 👆", self.circle_pick_kb("bc"))
            return True

        if state == ST_FOLLOW:
            query = " ".join(text.split())
            if len(query) < 2:
                self.send(chat_id, "اكتبي حرفين على الأقل من الاسم.")
                return True
            self.db.clear_session(tid)
            matches = [s for s in self.db.students() if query in s["name"]]
            if not matches:
                return self.send(chat_id, f"مفيش طالبة اسمها فيه «{query}». جربي جزء تاني من الاسم.")
            rows = [[btn(f"{s['name']} — {s['circle_name']}", f"st:one:{s['id']}")] for s in matches[:20]]
            rows.append([btn("⬅️ رجوع", "m:students")])
            return self.send(chat_id, f"لقيت {ar.num(len(matches))} طالبة:", kb(rows))

        self.db.clear_session(tid)
        return False

    def circle_pick_kb(self, prefix: str) -> dict:
        rows = [[btn(c["name"], f"pick:{prefix}:{c['id']}")] for c in self.db.circles()]
        rows.append([btn("إلغاء", "m:admin")])
        return kb(rows)

    def create_student(self, chat_id: int, mid, tid: int, circle_id: int) -> None:
        session = self.db.session(tid)
        payload = json.loads((session or {}).get("payload") or "{}")
        name = payload.get("name")
        circle = self.db.circle(circle_id)
        if not name or not circle:
            self.db.clear_session(tid)
            return self.admin_menu(chat_id, mid=mid, note="حصل خطأ في الخطوات، نبدئها من الأول.")
        code = self.new_code()
        self.db.add_student(name, circle_id, code)
        self.db.clear_session(tid)
        text = (f"✅ اتضافت {name} — حلقة {circle['name']}\n\n"
                f"🔑 كود الربط: {code}\n\n"
                "ابعتي الكود ده للطالبة، وهي تكتبه للبوت مرة واحدة بس، "
                "ومن بعدها تقدر تسجل وردها بأزرارها.")
        self.show(chat_id, mid, text, kb([[btn("➕ إضافة طالبة تانية", "st:add")],
                                          [btn("⬅️ الطالبات", "m:students")]]))

    def _free_code(self, taken) -> str:
        for _ in range(60):
            code = str(random.randint(100000, 999999))
            if code not in taken:
                return code
        while True:
            code = str(random.randint(1000000, 9999999))
            if code not in taken:
                return code

    def create_students_bulk(self, chat_id: int, mid, tid: int, circle_id: int) -> None:
        session = self.db.session(tid)
        payload = json.loads((session or {}).get("payload") or "{}")
        names = payload.get("names") or []
        circle = self.db.circle(circle_id)
        if not names or not circle:
            self.db.clear_session(tid)
            return self.admin_menu(chat_id, mid=mid, note="حصل خطأ في الخطوات، نبدئها من الأول.")
        existing = {}
        for s in self.db.students(only_active=False):
            existing.setdefault(" ".join(s["name"].split()).casefold(), s["name"])
        taken = set()
        with self.db.connect() as c:
            for row in c.q("SELECT code FROM students"):
                taken.add(str(row["code"]))
        now = ar.now().isoformat(timespec="seconds")
        added, skipped, fresh = [], [], []
        for name in names:
            key = name.casefold()
            if key in existing:
                skipped.append(existing[key])
                continue
            code = self._free_code(taken)
            taken.add(code)
            fresh.append((name, code, now))
            existing[key] = name
            added.append((name, code))
        if fresh:
            with self.db.connect() as c:
                for name, code, created in fresh:
                    c.run("INSERT INTO students(name, circle_id, code, created_at) VALUES(?,?,?,?)",
                          (name, circle_id, code, created))
        self.db.clear_session(tid)

        lines = [f"✅ اتضافت {ar.num(len(added))} طالبة — حلقة {circle['name']}"]
        if skipped:
            more = f" و{ar.num(len(skipped) - 10)} غيرهم" if len(skipped) > 10 else ""
            lines.append(f"⏭️ مسجلين قبل كده (متضافوش): {ar.num(len(skipped))}")
            lines.append("   " + "، ".join(skipped[:10]) + more)
        if not added:
            lines.append("")
            lines.append("مفيش أسماء جديدة تضيفيها.")
            return self.show(chat_id, mid, "\n".join(lines), kb([[btn("⬅️ الطالبات", "m:students")]]))
        lines.append("")
        lines.append("━━━━━━━━━━━━━━")
        lines.append("الأسماء وأكواد الربط:")
        for i, (name, code) in enumerate(added, 1):
            lines.append(f"{ar.num(i)}. {name} — {code}")
        lines.append("")
        lines.append("كل طالبة تكتب كودها للبوت في الخاص مرة واحدة، وبعدها أزرارها تفتح.")
        return self.show(chat_id, mid, "\n".join(lines),
                         kb([[btn("📋 إضافة قايمة تانية", "st:bulk")],
                             [btn("⬅️ الطالبات", "m:students")]]))

    def new_code(self) -> str:
        for _ in range(30):
            code = str(random.randint(100000, 999999))
            if not self.db.code_exists(code):
                return code
        return str(random.randint(1000000, 9999999))

    # ==================== نصوص ====================
    def info_text(self) -> str:
        counts = self.db.counts()
        circles = self.db.circles()
        lines = ["ℹ️ معلومات البوت",
                 "━━━━━━━━━━━━━━",
                 f"📚 الحلقات: {ar.num(len(circles))}",
                 f"👩‍🎓 الطالبات: {ar.num(counts['students'])}",
                 f"🔗 المرتبطات بتليجرام: {ar.num(counts['linked'])}",
                 f"📝 سجلات النهاردة: {ar.num(counts['today'])}",
                 "",
                 "أزرار الطالبة: أتممت الحفظ / المراجعة / التسميع، وسجل الأسبوع.",
                 "المعلمة: تشوف تقارير حلقتها بس.",
                 "الإدارة: تضيف طالبات وحلقات ومعلمات وتشوف كل التقارير.",
                 "",
                 "التاريخ اليوم: " + ar.pretty_date()]
        return "\n".join(lines)

    def circles_text(self) -> str:
        lines = ["📚 الحلقات"]
        for c in self.db.circles():
            students = self.db.students(c["id"])
            linked = len([s for s in students if s["telegram_id"]])
            lines.append(f"• {c['name']} — {ar.num(len(students))} طالبة (مرتبطة: {ar.num(linked)})")
        return "\n".join(lines)

    def teachers_text(self) -> str:
        rows = [s for s in self.db.staff_list() if s["role"] == "teacher"]
        lines = ["🧑‍🏫 المعلمات"]
        if not rows:
            lines.append("مفيش معلمات مضافة لسه.")
        for s in rows:
            lines.append(f"• {s['name']} — {s.get('circle_name') or 'بدون حلقة'} — {ar.num(s['telegram_id'])}")
        return "\n".join(lines)

    def codes_text(self) -> str:
        rows = [s for s in self.db.students() if not s["telegram_id"]]
        lines = [f"🔑 أكواد الربط ({ar.num(len(rows))} طالبة لسه مش مرتبطة)"]
        if not rows:
            lines.append("كل الطالبات مرتبطات ✅")
        for s in rows:
            lines.append(f"• {s['name']} — {s['circle_name']} — {s['code']}")
        if rows:
            lines.append("\nكل طالبة تكتب كودها للبوت مرة واحدة، وبعدها الأزرار بتاعتها تفتح.")
        return "\n".join(lines)

    def students_list(self, circle_id) -> str:
        day = ar.today_str()
        circles = [self.db.circle(circle_id)] if circle_id else self.db.circles()
        out = [f"📋 الطالبات — {ar.pretty_date(day)}", "المفتاح: ✅ حفظ · 🔁 مراجعة · 🎧 تسميع · ⚠️ مش مرتبطة"]
        for c in circles:
            if not c:
                continue
            rows = self.db.circle_day(c["id"], day)
            out.append(f"\n━━━ حلقة {c['name']} ({ar.num(len(rows))}) ━━━")
            if not rows:
                out.append("مفيش طالبات في الحلقة دي.")
                continue
            for r in rows:
                marks = " ".join(KIND_EMOJI[k] if int(r.get(k) or 0) else "·" for k in KINDS)
                link = "" if r["telegram_id"] else " ⚠️"
                out.append(f"• {r['name']} — {marks}{link}")
        return "\n".join(out)

    def student_card(self, student_id: int) -> str:
        s = self.db.student(student_id)
        if not s:
            return "الطالبة مش موجودة."
        counts = self.db.student_counts(student_id, ar.days_back(6), ar.today_str())
        last = self.db.last_record_day(student_id)
        status = "مرتبطة ✅" if s["telegram_id"] else "لسه مش مرتبطة ⚠️"
        if not int(s["active"]):
            status += " — موقوفة ⏸"
        return (f"👩‍🎓 {s['name']}\n"
                f"📚 الحلقة: {s['circle_name']}\n"
                f"الحالة: {status}\n"
                f"🔑 كود الربط: {s['code']}\n"
                f"آخر تسجيل: {ar.pretty_date(last) if last else 'مفيش'}\n"
                "━━━━━━━━━━━━━━\n"
                f"آخر ٧ أيام: حفظ {ar.num(counts['hifz'])} · "
                f"مراجعة {ar.num(counts['murajaa'])} · تسميع {ar.num(counts['tasmee'])}")

    def student_card_kb(self, student_id: int) -> dict:
        s = self.db.student(student_id)
        if not s:
            return kb([[btn("⬅️ رجوع", "st:list")]])
        toggle_text = "▶️ تفعيل" if not int(s["active"]) else "⏸ إيقاف"
        return kb([[btn(toggle_text, f"st:toggle:{student_id}"), btn("🔓 إعادة ربط", f"st:unlink:{student_id}")],
                   [btn("🔗 اربطي حسابي بيها", f"me:link:{student_id}")],
                   [btn("⬅️ الطالبات", "m:students")]])

    def report_today(self, circle_id) -> str:
        day = ar.today_str()
        circles = [self.db.circle(circle_id)] if circle_id else self.db.circles()
        out = [f"📊 تقرير اليوم — {ar.pretty_date(day)}"]
        total = 0
        for c in circles:
            if not c:
                continue
            rows = self.db.circle_day(c["id"], day)
            if not rows:
                continue
            total += len(rows)
            hifz = [r["name"] for r in rows if int(r.get("hifz") or 0)]
            mur = [r for r in rows if int(r.get("murajaa") or 0)]
            tas = [r for r in rows if int(r.get("tasmee") or 0)]
            out.append(f"\n━━━ حلقة {c['name']} ({ar.num(len(rows))} طالبة) ━━━")
            out.append(f"✅ الحفظ: {ar.num(len(hifz))} · 🔁 المراجعة: {ar.num(len(mur))} · 🎧 التسميع: {ar.num(len(tas))}")
            import group_mode
            g_rows = group_mode.day_rows(self, c["id"], day)
            sard = len([r for r in g_rows if int(r["sard"] or 0)])
            out.append(f"📖 تم السرد: {ar.num(sard)} من {ar.num(len(g_rows))}")
            missing = [r["name"] for r in rows if not int(r.get("hifz") or 0)]
            if missing:
                out.append("⏳ لسه ما سجلوش الحفظ: " + "، ".join(missing))
        if total == 0:
            out.append("\nمفيش طالبات مسجلة لسه. ابدئي بإضافة الطالبات من «الطالبات».")
        return "\n".join(out)

    def report_week(self, circle_id) -> str:
        import group_mode
        start, end = ar.days_back(6), ar.today_str()
        week_start, week_end = group_mode.week_bounds()
        circles = [self.db.circle(circle_id)] if circle_id else self.db.circles()
        out = [f"🗓 تقرير الأسبوع ({ar.week_range_label()})"]
        crowned = 0
        for c in circles:
            if not c:
                continue
            rows = self.db.circle_week(c["id"], start, end)
            if not rows:
                continue
            sard = group_mode.week_sard(self, c["id"], week_start, week_end)
            out.append(f"\n━━━ حلقة {c['name']} ━━━")
            late = []
            for r in rows:
                hifz = int(r.get("hifz") or 0)
                days = int(sard.get(int(r["id"]), 0))
                crown = ""
                if days >= 6:
                    crown = " 👑"
                    crowned += 1
                out.append(f"• {r['name']}: سرد {ar.num(days)}/٦{crown} · حفظ {ar.num(hifz)}/٧ · "
                           f"مراجعة {ar.num(int(r.get('murajaa') or 0))} · "
                           f"تسميع {ar.num(int(r.get('tasmee') or 0))}")
                if hifz == 0:
                    late.append(r["name"])
            if late:
                out.append("⚠️ متأخرات (صفر حفظ): " + "، ".join(late))
        if len(out) == 1:
            out.append("\nمفيش بيانات لسه.")
        elif crowned:
            out.append("\n👑 = كمّلت السرد الستة أيام (السبت–الخميس).")
        out.append("")
        out.append(group_mode.deprived_text(self))
        return "\n".join(out)

    def do_remind(self, chat_id: int, mid) -> None:
        day = ar.today_str()
        sent = failed = 0
        for c in self.db.circles():
            for r in self.db.circle_day(c["id"], day):
                if int(r.get("hifz") or 0) or not r["telegram_id"]:
                    continue
                text = (f"🌿 تذكير من حلقة {c['name']}\n"
                        f"لسه مسجلتيش ورد الحفظ النهاردة ({ar.pretty_date(day)}).\n"
                        "أول ما تخلصي، افتحي البوت واضغطي «✅ أتممت ورد الحفظ».")
                try:
                    self.api.send_message(r["telegram_id"], text)
                    sent += 1
                except TelegramError:
                    failed += 1
        self.admin_menu(chat_id, mid=mid,
                        note=f"🔔 اتبعت تذكير لـ {ar.num(sent)} طالبة."
                             + (f" (متعذر: {ar.num(failed)})" if failed else ""))
