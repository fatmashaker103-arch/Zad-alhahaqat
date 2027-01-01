"""وضع الجروب: جروب واحد لكل حلقات «زاد الحلقات القرآنية».

- كل حلقة ليها موعد (أيام + ساعة) وسورة، محفوظين في جدول meetings.
- البوت بينزّل في الجروب رسالتين لكل حلقة:
  (١) قبل الحلقة بنص ساعة: الحضور والغياب + أدوار التسميع بالترتيب.
  (٢) كشف الحلقة: أسماء الطالبات، وكل واحدة تدوس «تم السرد» باسمها.
- كل تسجيل بيتم باسم اللي داس فعلًا: بناخد from.id من الضغطة ونطابقه
  بالطالبة المرتبطة، فمحدش يقدر يعلّم عن زميلته.
- مفيش أي أوامر إدارة في الجروب: الإدارة كلها من الخاص، ومن رقم الإدارة بس.
"""
from __future__ import annotations

import datetime
import json
import logging
import re

import ar_utils as ar
from telegram_api import TelegramError, btn, kb

log = logging.getLogger("zad.group")

LEAD_MINUTES = 30
DEFAULT_DAILY_TIME = "07:00"
DEFAULT_DAILY_DAYS = "5,6,0,1,2,3"  # السبت للخميس
DEFAULT_WEEKLY_TIME = "21:00"
DEPRIVED_LIMIT = 3  # ٣ أيام أو أقل في ٦ = محرومة
K_SARD = "sard"
K_PRESENT = "att_p"
K_ABSENT = "att_a"
K_TURN = "turn"
K_READ = "read"
MAX_TEXT = 3500

ST_MEETING_TIME = "meeting_time"
ST_MEETING_SURAH = "meeting_surah"

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS meetings(
    circle_id INTEGER PRIMARY KEY,
    weekdays TEXT NOT NULL DEFAULT '',
    time_hhmm TEXT NOT NULL DEFAULT '',
    surah TEXT NOT NULL DEFAULT '',
    lead_minutes INTEGER NOT NULL DEFAULT 30,
    updated_at TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS group_members(
    chat_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    is_bot INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL DEFAULT '',
    last_seen TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(chat_id, user_id))""",
]

_ready = set()

def ensure(bot):
    """إنشاء جدول المواعيد مرة واحدة لكل نسخة شغالة."""
    key = id(bot.db)
    if key in _ready:
        return
    with bot.db.connect() as c:
        for stmt in SCHEMA:
            c.run(stmt)
    _ready.add(key)

# ==================== أدوات صغيرة ====================
def chunks(text, size=MAX_TEXT):
    text = text or ""
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        if cut < size // 2:
            cut = size
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    if text:
        yield text

def _answer(bot, cq, text=None):
    try:
        bot.api.answer_callback_query(cq["id"], text)
    except TelegramError:
        pass

def _is_admin(bot, tid):
    return int(tid) in [int(x) for x in bot.admin_ids]

def parse_time(text):
    """يقبل 6:30 م / 18:30 / ٦:٣٠ م / 6:30pm ويرجّع HH:MM."""
    raw = ar.normalize_digits(text or "")
    if not raw:
        return None
    low = raw.lower()
    pm = any(k in low for k in ("pm", "مساء", "بعدالظهر")) or "م" in low
    am = any(k in low for k in ("am", "صباح", "قبلالظهر")) or "ص" in low
    nums = re.findall(r"\d+", raw)
    if not nums:
        return None
    if len(nums) >= 2:
        h, m = int(nums[0]), int(nums[1])
    elif len(nums[0]) >= 3:
        digits = nums[0].zfill(4)[-4:]
        h, m = int(digits[:-2]), int(digits[-2:])
    else:
        h, m = int(nums[0]), 0
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return "%02d:%02d" % (h, m)

def fmt_time(hhmm):
    try:
        h, m = [int(x) for x in (hhmm or "").split(":")[:2]]
    except Exception:  # noqa: BLE001
        return hhmm or "—"
    suffix = "م" if h >= 12 else "ص"
    h12 = h % 12 or 12
    return "%s:%s %s" % (ar.num(h12), ar.num("%02d" % m), suffix)

def parse_days(csv):
    out = []
    for part in (csv or "").split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 6:
            out.append(int(part))
    return sorted(set(out))

def fmt_days(days):
    """أيام الأسبوع بترتيب الحلقة: من السبت."""
    if not days:
        return "من غير موعد"
    if len(days) == 7:
        return "كل يوم"
    ordered = sorted(days, key=lambda d: (d - 5) % 7)
    return " و".join(ar.WEEKDAYS[d] for d in ordered)

# ==================== المواعيد ====================
def meeting(bot, circle_id):
    ensure(bot)
    with bot.db.connect() as c:
        return c.one("SELECT * FROM meetings WHERE circle_id=?", (circle_id,))

def save_meeting(bot, circle_id, weekdays=None, time_hhmm=None, surah=None, lead_minutes=None):
    ensure(bot)
    old = meeting(bot, circle_id) or {}
    wd = weekdays if weekdays is not None else (old.get("weekdays") or "")
    tm = time_hhmm if time_hhmm is not None else (old.get("time_hhmm") or "")
    sr = surah if surah is not None else (old.get("surah") or "")
    try:
        ld = int(lead_minutes if lead_minutes is not None else (old.get("lead_minutes") or LEAD_MINUTES))
    except Exception:  # noqa: BLE001
        ld = LEAD_MINUTES
    now = ar.now().isoformat(timespec="seconds")
    with bot.db.connect() as c:
        c.run(
            """INSERT INTO meetings(circle_id, weekdays, time_hhmm, surah, lead_minutes, updated_at)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(circle_id) DO UPDATE SET
            weekdays=?, time_hhmm=?, surah=?, lead_minutes=?, updated_at=?""",
            (circle_id, wd, tm, sr, ld, now, wd, tm, sr, ld, now),
        )
    return meeting(bot, circle_id)

def meeting_label(bot, circle_id):
    m = meeting(bot, circle_id) or {}
    parts = []
    days = parse_days(m.get("weekdays"))
    if days:
        parts.append(fmt_days(days))
    if m.get("time_hhmm"):
        parts.append(fmt_time(m["time_hhmm"]))
    if m.get("surah"):
        parts.append("📖 " + m["surah"])
    return " — ".join(parts) if parts else "من غير موعد"

# ==================== الجروب ====================
def group_id(bot):
    value = bot.db.setting("group_chat_id", "")
    try:
        return int(value) if value else None
    except Exception:  # noqa: BLE001
        return None

def bind(bot, chat_id, title=""):
    bot.db.set_setting("group_chat_id", str(chat_id))
    bot.db.set_setting("group_title", title or "")

# ==================== أعضاء الجروب ====================
IN_CHAT = ("creator", "administrator", "member", "restricted")
OUT_CHAT = ("left", "kicked")
LIVE_CHECKS = 40

_UPSERT_SQL = """INSERT INTO group_members(chat_id, user_id, name, username, is_bot, status, first_seen, last_seen)
VALUES(?,?,?,?,?,?,?,?)
ON CONFLICT(chat_id, user_id) DO UPDATE SET
name=?, username=?, last_seen=?,
status=CASE WHEN ?<>'' THEN ? ELSE status END"""

def _name_of(user):
    parts = [(user.get("first_name") or "").strip(), (user.get("last_name") or "").strip()]
    return " ".join(p for p in parts if p)[:80]

def _username_of(user):
    value = (user.get("username") or "").strip()
    return ("@" + value) if value else ""

def upsert_members(bot, chat_id, items):
    """تسجيل مجموعة أعضاء في اتصال واحد (أسرع على قاعدة البيانات)."""
    items = [(u, s) for u, s in items if u and u.get("id")]
    if not chat_id or not items:
        return
    ensure(bot)
    now = ar.now().isoformat(timespec="seconds")
    try:
        with bot.db.connect() as c:
            for user, status in items:
                c.run(_UPSERT_SQL, (chat_id, user["id"], _name_of(user), _username_of(user),
                                    1 if user.get("is_bot") else 0, status or "", now, now,
                                    _name_of(user), _username_of(user), now, status or "", status or ""))
    except Exception:  # noqa: BLE001
        log.exception("تعذر تسجيل أعضاء الجروب")

def upsert_member(bot, chat_id, user, status=""):
    upsert_members(bot, chat_id, [(user, status)])

def member_rows(bot, chat_id):
    ensure(bot)
    with bot.db.connect() as c:
        return c.q("SELECT * FROM group_members WHERE chat_id=? ORDER BY name", (chat_id,))

def bot_self_id(bot):
    cached = bot.db.setting("bot_id", "")
    if cached.isdigit():
        return int(cached)
    try:
        me = bot.api.get_me() or {}
    except TelegramError:
        return 0
    if me.get("id"):
        bot.db.set_setting("bot_id", str(me["id"]))
        return int(me["id"])
    return 0

def chat_member_count(bot, chat_id):
    try:
        return int(bot.api.call("getChatMemberCount", chat_id=chat_id))
    except (TelegramError, TypeError, ValueError):
        return None

def fetch_status(bot, chat_id, user_id):
    """حالة العضو من تليجرام. يرجّع (status, user). فاضي معناها مش معروف."""
    try:
        info = bot.api.call("getChatMember", chat_id=chat_id, user_id=user_id) or {}
    except TelegramError as exc:
        log.info("getChatMember فشل (%s): %s", user_id, exc)
        return "", None
    status = info.get("status") or ""
    if status == "restricted" and not info.get("is_member"):
        status = "left"
    return status, (info.get("user") or {"id": user_id})

def on_chat_member(bot, payload):
    """تحديثات chat_member و my_chat_member."""
    chat = payload.get("chat") or {}
    chat_id = chat.get("id")
    if not chat_id or chat.get("type") not in ("group", "supergroup"):
        return
    new = payload.get("new_chat_member") or {}
    user = new.get("user") or {}
    if not user.get("id"):
        return
    status = new.get("status") or ""
    if user.get("is_bot"):
        if int(user["id"]) == bot_self_id(bot) and status in ("administrator", "member"):
            bot.db.set_setting("bot_admin_%s" % chat_id, "1" if status == "administrator" else "0")
        return
    upsert_member(bot, chat_id, user, status)

def _line(rows, limit=25):
    names = []
    for r in rows[:limit]:
        n = (r.get("name") or "").strip()
        if not n:
            n = r.get("username") or str(r.get("user_id") or "")
        names.append(n)
    out = "، ".join(names)
    if len(rows) > limit:
        out += " و%s غيرهم" % ar.num(len(rows) - limit)
    return out

def members_screen(bot, chat_id, mid, refresh=False):
    """شاشة «مين في الجروب» في الخاص."""
    gid = group_id(bot)
    if not gid:
        return bot.show(chat_id, mid, _bind_help(bot), kb([[btn("⬅️ رجوع", "me:menu")]]))
    ensure(bot)
    title = bot.db.setting("group_title", "") or str(gid)
    total = chat_member_count(bot, gid)
    students = bot.db.students()
    linked = [s for s in students if s.get("telegram_id")]
    unlinked = [s for s in students if not s.get("telegram_id")]

    cached = {}
    for row in member_rows(bot, gid):
        cached[int(row["user_id"])] = row.get("status") or ""

    in_group, out_group, unknown, fresh = [], [], [], []
    budget = LIVE_CHECKS
    for s in linked[:60]:
        uid = int(s["telegram_id"])
        status = "" if refresh else cached.get(uid, "")
        if not status and budget > 0:
            status, user = fetch_status(bot, gid, uid)
            budget -= 1
            if user:
                fresh.append((user, status))
        if status in IN_CHAT:
            in_group.append(s)
        elif status in OUT_CHAT:
            out_group.append(s)
        else:
            unknown.append(s)
    if fresh:
        upsert_members(bot, gid, fresh)

    known_ids = set(int(s["telegram_id"]) for s in linked)
    staff_ids = set(int(x["telegram_id"]) for x in bot.db.staff_list())
    seen = [m for m in member_rows(bot, gid) if not int(m.get("is_bot") or 0)]
    strangers = [m for m in seen
                 if int(m["user_id"]) not in known_ids
                 and int(m["user_id"]) not in staff_ids
                 and (m.get("status") or "") in IN_CHAT]

    lines = ["👥 مين في الجروب", "━━━━━━━━━━━━━━", "الجروب: %s" % title]
    if total is None:
        lines.append("عدد الأعضاء: مش ظاهر للبوت ⚠️")
    else:
        lines.append("عدد الأعضاء في تليجرام: %s" % ar.num(total))
    lines.append("━━━━━━━━━━━━━━")
    lines.append("👩‍🎓 مسجلات عندك: %s (مربوطات بحساب: %s · من غير ربط: %s)" % (
        ar.num(len(students)), ar.num(len(linked)), ar.num(len(unlinked))))
    lines.append("• في الجروب: %s" % ar.num(len(in_group)))
    if in_group:
        lines.append("  " + _line(in_group))
    if out_group:
        lines.append("• مسجلات بس مش في الجروب: %s" % ar.num(len(out_group)))
        lines.append("  " + _line(out_group))
    if unknown:
        lines.append("• مش عارفة أتأكد منهم: %s" % ar.num(len(unknown)))
        lines.append("  " + _line(unknown))
    lines.append("━━━━━━━━━━━━━━")
    if strangers:
        lines.append("👤 في الجروب ومش مسجلين عندك: %s" % ar.num(len(strangers)))
        lines.append(_line(strangers))
    else:
        lines.append("👤 في الجروب ومش مسجلين عندك: مفيش حد ظاهر")
    lines.append("")
    lines.append("البوت بيعرف الأعضاء اللي دخلوا أو كتبوا رسالة بعد ما يبقى أدمن، "
                 "واللي لسه ما كتبش ممكن ميبانش. العدد فوق من تليجرام نفسه.")
    if total is None:
        lines.append("رفّعي البوت أدمن في الجروب عشان الأرقام تبقى كاملة.")
    rows = [[btn("🔄 تحديث", "me:members:refresh")], [btn("⬅️ رجوع", "me:menu")]]
    return bot.show(chat_id, mid, "\n".join(lines), kb(rows))

def day_rows(bot, circle_id, day):
    """الطالبات النشطات في الحلقة + حالتهم في يوم معيّن."""
    with bot.db.connect() as c:
        return c.q(
            """SELECT s.id, s.name, s.telegram_id,
            MAX(CASE WHEN r.kind=? THEN 1 ELSE 0 END) AS sard,
            MAX(CASE WHEN r.kind=? THEN 1 ELSE 0 END) AS present,
            MAX(CASE WHEN r.kind=? THEN 1 ELSE 0 END) AS read_ok,
            MAX(CASE WHEN r.kind=? THEN 1 ELSE 0 END) AS absent,
            MAX(CASE WHEN r.kind=? THEN 1 ELSE 0 END) AS turn,
            MAX(CASE WHEN r.kind=? THEN r.id END) AS turn_id
            FROM students s
            LEFT JOIN records r ON r.student_id=s.id AND r.day=?
            WHERE s.circle_id=? AND s.active=1
            GROUP BY s.id, s.name, s.telegram_id
            ORDER BY s.name""",
            (K_SARD, K_PRESENT, K_READ, K_ABSENT, K_TURN, K_TURN, day, circle_id),
        )

# ==================== شكل الرسايل ====================
NAME_EMOJI = ("🌿", "🌸", "🌼", "🌷", "🌙", "⭐", "🍃", "💎", "🕊️", "✨")

def cbtn(text, data, style=None):
    """زرار ملوّن: success أخضر · danger أحمر · primary أزرق."""
    button = btn(text, data)
    if style:
        button["style"] = style
    return button

def _name_emoji(name):
    """إيموجي ثابت لكل طالبة، مش بيتغير من يوم ليوم."""
    total = sum(ord(ch) for ch in (name or ""))
    return NAME_EMOJI[total % len(NAME_EMOJI)]

def _student_line(name, mark):
    return "%s %s %s" % (mark, _name_emoji(name), name)

def _head(circle, m, day):
    parts = [ar.pretty_date(day)]
    if m.get("time_hhmm"):
        parts.append(fmt_time(m["time_hhmm"]))
    if m.get("surah"):
        parts.append(m["surah"])
    return ["📅 " + " · ".join(parts)]

def _circle_head(circle_name):
    return "━━━ حلقة %s ━━━" % circle_name

def roster_text(bot, circle, day):
    rows = day_rows(bot, circle["id"], day)
    m = meeting(bot, circle["id"]) or {}
    done = [r for r in rows if int(r["sard"] or 0)]
    lines = ["📋 كشف حلقة %s" % circle["name"]]
    lines.extend(_head(circle, m, day))
    lines.append("")
    if not rows:
        lines.append("مفيش طالبات مسجلين في الحلقة دي لسه.")
        return "\n".join(lines)
    unlinked = 0
    for r in rows:
        if int(r["sard"] or 0):
            mark = "✅"
        elif r["telegram_id"]:
            mark = "▪️"
        else:
            mark = "⚠️"
            unlinked += 1
        lines.append(_student_line(r["name"], mark))
    lines.append("")
    lines.append("🏆 أتقنت: %s من %s" % (ar.num(len(done)), ar.num(len(rows))))
    if unlinked:
        lines.append("⚠️ = محتاجة كود ربط")
    return "\n".join(lines)

def pre_text(bot, circle, day, when=None):
    when = when or ar.now()
    rows = day_rows(bot, circle["id"], day)
    m = meeting(bot, circle["id"]) or {}
    present = [r for r in rows if int(r["present"] or 0) and not int(r["read_ok"] or 0)]
    read = [r for r in rows if int(r["read_ok"] or 0)]
    absent = [r for r in rows if int(r["absent"] or 0)]
    pending = [r for r in rows
               if not int(r["present"] or 0) and not int(r["read_ok"] or 0) and not int(r["absent"] or 0)]
    turns = sorted([r for r in rows if int(r["turn"] or 0)], key=lambda r: int(r["turn_id"] or 0))

    head = "📝 حلقة %s" % circle["name"]
    left = None
    if m.get("time_hhmm"):
        try:
            h, mi = [int(x) for x in m["time_hhmm"].split(":")[:2]]
            start = datetime.datetime.combine(when.date(), datetime.time(h, mi)).replace(tzinfo=ar.TZ)
            left = int((start - when).total_seconds() // 60)
        except Exception:  # noqa: BLE001
            left = None
    if left is not None and 0 < left <= 90:
        if 20 <= left <= 40:
            head += " · بعد نص ساعة تقريبًا"
        else:
            head += " · فاضل %s دقيقة" % ar.num(left)
    lines = [head]
    lines.extend(_head(circle, m, day))
    lines.append("")
    if not rows:
        lines.append("مفيش طالبات مسجلين في الحلقة دي لسه.")
        return "\n".join(lines)
    for r in rows:
        if int(r["read_ok"] or 0):
            mark = "🗣️"
        elif int(r["present"] or 0):
            mark = "✋"
        elif int(r["absent"] or 0):
            mark = "🚫"
        else:
            mark = "▪️"
        lines.append(_student_line(r["name"], mark))
    lines.append("")
    lines.append("✋ %s · 🗣️ %s · 🚫 %s · ▪️ %s" % (
        ar.num(len(present)), ar.num(len(read)), ar.num(len(absent)), ar.num(len(pending))))
    if turns:
        lines.append("🎧 الترتيب: " + " · ".join(
            "%s. %s" % (ar.num(i), r["name"]) for i, r in enumerate(turns, 1)))
    else:
        lines.append("🎧 الترتيب: لسه فاضي — دوسي «🎧 عايزة أسمّع»")
    return "\n".join(lines)

def roster_kb(circle_id):
    return kb([[cbtn("✅ أتممت الورد", "g:sard:%s" % circle_id, "success")]])

def pre_kb(circle_id):
    return kb([
        [cbtn("✋ سجّل اسمي", "g:att:%s:p" % circle_id, "success"),
         cbtn("🗣️ قرأت", "g:att:%s:r" % circle_id, "primary")],
        [cbtn("🚫 معتذرة", "g:att:%s:a" % circle_id, "danger"),
         cbtn("🎧 عايزة أسمّع", "g:turn:%s" % circle_id, "primary")],
        [btn("↩️ إلغاء دوري", "g:unturn:%s" % circle_id)],
    ])

def post(bot, kind, circle_id, day=None, when=None):
    """تنزيل رسالة في الجروب (كشف أو رسالة ما قبل الحلقة)."""
    gid = group_id(bot)
    if not gid:
        return "الجروب مش مربوط لسه."
    circle = bot.db.circle(circle_id)
    if not circle:
        return "الحلقة مش موجودة."
    day = day or ar.today_str()
    when = when or ar.now()
    if kind == "roster":
        text, markup = roster_text(bot, circle, day), roster_kb(circle_id)
    else:
        text, markup = pre_text(bot, circle, day, when), pre_kb(circle_id)
    first_mid = None
    for index, part in enumerate(chunks(text)):
        sent = bot.api.send_message(gid, part, markup if index == 0 else None)
        if index == 0 and isinstance(sent, dict):
            first_mid = sent.get("message_id")
    if first_mid:
        bot.db.set_setting("msg:%s:%s:%s" % (day, circle_id, kind), str(first_mid))
    return ""

def daily_time(bot):
    value = (bot.db.setting("daily_time", "") or "").strip()
    return value if parse_time(value) else DEFAULT_DAILY_TIME

def daily_days(bot):
    return (bot.db.setting("daily_days", "") or "").strip() or DEFAULT_DAILY_DAYS

def daily_roster_text(bot, day=None):
    """كشف واحد: حلقة حلقة، وتحت كل حلقة أسماء طالباتها، سطر لكل واحدة."""
    day = day or ar.today_str()
    with bot.db.connect() as c:
        rows = c.q(
            """SELECT s.id, s.name, s.circle_id, c.name AS circle,
            MAX(CASE WHEN r.kind=? THEN 1 ELSE 0 END) AS sard
            FROM students s
            LEFT JOIN circles c ON c.id=s.circle_id
            LEFT JOIN records r ON r.student_id=s.id AND r.day=?
            WHERE s.active=1
            GROUP BY s.id, s.name, s.circle_id, c.name
            ORDER BY s.circle_id, s.name""",
            (K_SARD, day),
        )
    lines = ["📋 كشف النهاردة · %s" % ar.pretty_date(day)]
    if not rows:
        lines.append("")
        lines.append("مفيش طالبات مسجلين لسه.")
        return "\n".join(lines)
    done_all = sum(1 for r in rows if int(r["sard"] or 0))
    blocks = []
    for r in rows:
        if not blocks or blocks[-1][0] != r["circle_id"]:
            blocks.append((r["circle_id"], r["circle"] or "—", []))
        blocks[-1][2].append(r)
    for _cid, cname, items in blocks:
        lines.append("")
        lines.append(_circle_head(cname))
        for r in items:
            lines.append(_student_line(r["name"], "✅" if int(r["sard"] or 0) else "▪️"))
    lines.append("")
    lines.append("🏆 أتقنت اليوم: %s من %s" % (ar.num(done_all), ar.num(len(rows))))
    return "\n".join(lines)

def daily_kb():
    return kb([[cbtn("✅ أتممت الورد", "g:daily", "success")]])

def post_daily(bot, day=None, when=None):
    gid = group_id(bot)
    if not gid:
        return "الجروب مش مربوط لسه."
    day = day or ar.today_str()
    text = daily_roster_text(bot, day)
    first_mid = None
    for index, part in enumerate(chunks(text)):
        sent = bot.api.send_message(gid, part, daily_kb() if index == 0 else None)
        if index == 0 and isinstance(sent, dict):
            first_mid = sent.get("message_id")
    if first_mid:
        bot.db.set_setting("msg:%s:daily" % day, str(first_mid))
    return ""

def week_bounds(today=None):
    """أسبوع الحلقة: من السبت للخميس."""
    today = today or ar.today()
    start = today - datetime.timedelta(days=(today.weekday() - 5) % 7)
    return start.isoformat(), (start + datetime.timedelta(days=5)).isoformat()

def week_sard(bot, circle_id, start, end):
    """عدد أيام السرد لكل طالبة في المدى."""
    with bot.db.connect() as c:
        rows = c.q(
            """SELECT s.id AS sid, COUNT(DISTINCT r.day) AS days
            FROM students s JOIN records r
            ON r.student_id=s.id AND r.kind=? AND r.day>=? AND r.day<=?
            WHERE s.circle_id=? AND s.active=1
            GROUP BY s.id""",
            (K_SARD, start, end, circle_id),
        )
    return {int(r["sid"]): int(r["days"]) for r in rows}

def weekly_time(bot):
    value = (bot.db.setting("weekly_time", "") or "").strip()
    return value if parse_time(value) else DEFAULT_WEEKLY_TIME

def week_elapsed(start, end, today=None):
    """عدد الأيام اللي فاتت من الأسبوع (لحد النهاردة) وآخر يوم محسوب."""
    today = today or ar.today()
    start_d = datetime.date.fromisoformat(start)
    end_d = datetime.date.fromisoformat(end)
    last = min(today, end_d)
    if last < start_d:
        return 0, start_d.isoformat()
    return (last - start_d).days + 1, last.isoformat()

def week_deprived(bot, start=None, end=None):
    """المربوطات بالبوت اللي غابوا ٣ أيام أو أكتر في الأسبوع اللي فاتت.

    اللي من غير telegram_id مستبعدات: أصلاً مش قادرين يسجلوا سرد،
    فمينفعش يتحسبوا محرومات.
    """
    if not start or not end:
        start, end = week_bounds()
    elapsed, last = week_elapsed(start, end)
    if elapsed <= 0:
        return []
    with bot.db.connect() as c:
        rows = c.q(
            """SELECT s.id AS sid, s.name AS name, s.created_at AS created_at, c.name AS circle,
            (SELECT COUNT(DISTINCT r.day) FROM records r
             WHERE r.student_id=s.id AND r.kind=? AND r.day>=? AND r.day<=?) AS days
            FROM students s LEFT JOIN circles c ON c.id=s.circle_id
            WHERE s.active=1 AND s.telegram_id IS NOT NULL
            ORDER BY s.circle_id, s.name""",
            (K_SARD, start, last),
        )
    out = []
    for r in rows:
        days = int(r["days"] or 0)
        missed = elapsed - days
        if missed < DEPRIVED_LIMIT:
            continue
        created = str(r.get("created_at") or "")[:10]
        if created and created > start:
            continue  # اتسجلت خلال الأسبوع، مش محسوبة
        out.append({"sid": int(r["sid"]), "name": r["name"], "circle": r["circle"],
                    "days": days, "missed": missed, "elapsed": elapsed})
    return out

def _days_word(n):
    n = int(n)
    if n == 1:
        return "يوم واحد"
    if n == 2:
        return "يومين"
    if 3 <= n <= 10:
        return "%s أيام" % ar.num(n)
    return "%s يوم" % ar.num(n)

def deprived_text(bot, start=None, end=None):
    if not start or not end:
        start, end = week_bounds()
    rows = week_deprived(bot, start, end)
    elapsed, _last = week_elapsed(start, end)
    lines = ["🚫 محرومات من دخول حلقة الأسبوع",
             "الأسبوع: %s – %s · فات منه %s" % (
                 ar.short_date(start), ar.short_date(end), _days_word(elapsed)),
             "اللي ما سجلتش سرد في ٣ أيام أو أكتر (المربوطات بالبوت).",
             "━━━━━━━━━━━━━━"]
    if not rows:
        lines.append("مفيش حد محروم الأسبوع ده ✅")
        return "\n".join(lines)
    current = None
    for r in rows:
        if r["circle"] != current:
            current = r["circle"]
            lines.append("📚 حلقة %s" % (current or "—"))
        lines.append("• %s — غابت %s من %s" % (
            r["name"], ar.num(r["missed"]), ar.num(r["elapsed"])))
    lines.append("")
    lines.append("العدد: %s" % ar.num(len(rows)))
    return "\n".join(lines)

def deprived_message(name, missed):
    return ("🌿 أهلاً %s\n\n"
            "إنتي ما سجلتيش «تم السرد» في %s أيام من الستة الأسبوع ده (السبت–الخميس).\n"
            "وحسب نظام الحلقة، اللي بتغيب ٣ أيام أو أكتر مش بتدخل حلقة الأسبوع.\n\n"
            "فالأسبوع ده مش هتقدري تدخلي الحلقة، وترجعي معانا الأسبوع الجاي إن شاء الله 🌱\n"
            "ابدئي من السبت، وربنا يوفقك." % (name, ar.num(missed)))

# ==================== استقبال رسائل الجروب ====================
def on_group_message(bot, msg):
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    title = chat.get("title") or ""
    sender_user = msg.get("from") or {}
    sender = sender_user.get("id")

    # أي حد بيكتب في الجروب بيتسجل كعضو (لو مش بوت)
    if sender and not sender_user.get("is_bot"):
        upsert_member(bot, chat_id, sender_user, "member")
    for member in msg.get("new_chat_members") or []:
        if not member.get("is_bot"):
            upsert_member(bot, chat_id, member, "member")
    if msg.get("left_chat_member") and not msg["left_chat_member"].get("is_bot"):
        upsert_member(bot, chat_id, msg["left_chat_member"], "left")

    for member in msg.get("new_chat_members") or []:
        if member.get("is_bot"):
            _on_added(bot, chat_id, title, sender)
            return

    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return
    command = text.split()[0].split("@")[0].lower()
    if command not in ("/start", "/help", "/menu"):
        return
    if group_id(bot) == chat_id:
        return bot.send(
            chat_id,
            "أنا شغال هنا ✅\n"
            "الكشف ورسالة الحضور بتنزل لوحدها قبل كل حلقة.\n"
            "الإدارة والمواعيد من الخاص مع البوت.",
        )
    if _is_admin(bot, sender):
        bind(bot, chat_id, title)
        return bot.send(
            chat_id,
            "أهلاً 🌿 أنا بوت «زاد الحلقات».\n"
            "هنا هننزّل كشف الحلقة ورسالة الحضور والتسميع قبل كل حلقة.\n"
            "الإدارة والمواعيد من الخاص مع البوت.",
        )
    return bot.send(chat_id, "البوت ده لحلقات «زاد الحلقات» — الإدارة تربطه من الخاص.")

def _on_added(bot, chat_id, title, sender):
    if _is_admin(bot, sender):
        bind(bot, chat_id, title)
        return bot.send(
            chat_id,
            "أهلاً 🌿 أنا بوت «زاد الحلقات».\n"
            "هنا هننزّل كشف الحلقة ورسالة الحضور والتسميع قبل كل حلقة.\n"
            "الإدارة والمواعيد من الخاص مع البوت.",
        )
    bot.db.set_setting("pending_group_id", str(chat_id))
    bot.db.set_setting("pending_group_title", title or "")
    for admin_id in bot.admin_ids:
        try:
            bot.api.send_message(
                admin_id,
                "اتضفت لجروب «%s».\nلو ده جروب الحلقات، اضغطي الزرار." % (title or chat_id),
                kb([[btn("🔗 اربطي الجروب ده", "me:bind:%s" % chat_id)]]),
            )
        except TelegramError:
            pass

# ==================== أزرار الجروب ====================
def on_group_callback(bot, cq):
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    mid = msg.get("message_id")
    tid = (cq.get("from") or {}).get("id")

    if data.startswith("me:"):
        return _private_menu(bot, cq, tid, chat_id, mid, data)
    if not data.startswith("g:"):
        return

    if chat_id != group_id(bot):
        return _answer(bot, cq, "الرسالة دي مش من جروب الحلقة.")
    if not tid:
        return _answer(bot, cq)

    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "daily":
        student = bot.db.student_by_telegram(tid)
        if not student:
            return _answer(bot, cq, _why_not(bot, tid, 0))
        created = bot.db.add_record(student["id"], K_SARD, ar.today_str())
        _edit(bot, chat_id, mid, daily_roster_text(bot), daily_kb())
        return _answer(bot, cq, "تم تسجيل السرد ✅" if created else "السرد مسجل بالفعل النهاردة")

    try:
        circle_id = int(parts[2])
    except Exception:  # noqa: BLE001
        return _answer(bot, cq)

    circle = bot.db.circle(circle_id)
    if not circle:
        return _answer(bot, cq, "الحلقة دي مش موجودة.")

    day = ar.today_str()
    student = _student_for(bot, tid, circle_id)
    if not student:
        if bot.db.staff(tid):
            return _answer(bot, cq, "الأزرار دي للطالبات 🙂")
        return _answer(bot, cq, _why_not(bot, tid, circle_id))

    if action == "sard":
        created = bot.db.add_record(student["id"], K_SARD, day)
        _edit(bot, chat_id, mid, roster_text(bot, circle, day), roster_kb(circle_id))
        return _answer(bot, cq, "تم تسجيل السرد ✅" if created else "السرد مسجل بالفعل النهاردة")

    if action == "att":
        which = parts[3] if len(parts) > 3 else "p"
        options = {"p": (K_PRESENT, "سجّل اسمي"), "r": (K_READ, "قرأت"), "a": (K_ABSENT, "معتذرة")}
        kind, label = options.get(which, options["p"])
        for other in (K_PRESENT, K_READ, K_ABSENT):
            if other != kind:
                _drop(bot, student["id"], other, day)
        created = bot.db.add_record(student["id"], kind, day)
        _edit(bot, chat_id, mid, pre_text(bot, circle, day), pre_kb(circle_id))
        return _answer(bot, cq, ("تم: %s ✅" % label) if created else ("مسجل بالفعل: %s" % label))

    if action == "turn":
        created = bot.db.add_record(student["id"], K_TURN, day)
        turns = sorted(
            [r for r in day_rows(bot, circle_id, day) if int(r["turn"] or 0)],
            key=lambda r: int(r["turn_id"] or 0),
        )
        order = next((i for i, r in enumerate(turns, 1) if int(r["id"]) == int(student["id"])), None)
        _edit(bot, chat_id, mid, pre_text(bot, circle, day), pre_kb(circle_id))
        if not created:
            return _answer(bot, cq, "اسمك في الدور بالفعل")
        return _answer(bot, cq, "تم ✅ دورك رقم %s" % (ar.num(order) if order else ""))

    if action == "unturn":
        _drop(bot, student["id"], K_TURN, day)
        _edit(bot, chat_id, mid, pre_text(bot, circle, day), pre_kb(circle_id))
        return _answer(bot, cq, "اتشال دورك")

    return _answer(bot, cq)

def _student_for(bot, tid, circle_id):
    student = bot.db.student_by_telegram(tid)
    if not student:
        return None
    if int(student["circle_id"]) != int(circle_id):
        return None
    return student

def _why_not(bot, tid, circle_id):
    any_student = bot.db.student_any_by_telegram(tid)
    if not any_student:
        return "اسمك مش مربوط بالبوت. ابعتيلي كود الربط في الخاص."
    if not int(any_student.get("active", 1)):
        return "حسابك موقوف. كلمي معلمتك."
    return "اسمك مش في الحلقة دي — كلمي معلمتك."

def _drop(bot, student_id, kind, day):
    with bot.db.connect() as c:
        c.run("DELETE FROM records WHERE student_id=? AND kind=? AND day=?", (student_id, kind, day))

def _edit(bot, chat_id, mid, text, markup):
    if not mid:
        return
    try:
        bot.api.edit_message_text(chat_id, mid, text, markup)
    except TelegramError:
        log.info("تعذر تعديل رسالة الجروب %s", mid)

# ==================== الجدولة ====================
def tick(bot):
    """بتتنادى من برّه (GitHub Actions أو cron) كل شوية: بتنزّل اللي جاي وقته."""
    ensure(bot)
    gid = group_id(bot)
    if not gid:
        return "لا يوجد جروب مربوط"
    now = ar.now()
    day = now.date().isoformat()
    done = []

    # كشف النهاردة (السبت–الخميس)
    if now.weekday() in parse_days(daily_days(bot)):
        key_daily = "sent:%s:daily" % day
        try:
            h, mi = [int(x) for x in daily_time(bot).split(":")[:2]]
            due = datetime.datetime.combine(now.date(), datetime.time(h, mi)).replace(tzinfo=ar.TZ)
        except Exception:  # noqa: BLE001
            due = None
        if due and due <= now < due + datetime.timedelta(hours=6) and not bot.db.setting(key_daily):
            if not post_daily(bot, day, now):
                bot.db.set_setting(key_daily, now.isoformat(timespec="seconds"))
                done.append("كشف النهاردة")

    # آخر الخميس: تقرير الأسبوع + رسالة لكل محرومة
    if now.weekday() == 3:
        wk_start, wk_end = week_bounds()
        key_week = "sent:week:%s" % wk_start
        try:
            wh, wm = [int(x) for x in weekly_time(bot).split(":")[:2]]
            week_due = datetime.datetime.combine(now.date(), datetime.time(wh, wm)).replace(tzinfo=ar.TZ)
        except Exception:  # noqa: BLE001
            week_due = None
        if week_due and week_due <= now < week_due + datetime.timedelta(hours=5) and not bot.db.setting(key_week):
            bot.db.set_setting(key_week, now.isoformat(timespec="seconds"))
            report = bot.report_week(None)
            for admin_id in bot.admin_ids:
                try:
                    for part in chunks(report):
                        bot.api.send_message(admin_id, part)
                except TelegramError:
                    log.warning("تعذر إرسال تقرير الأسبوع للإدارة")
            sent = failed = 0
            for row in week_deprived(bot, wk_start, wk_end):
                student = bot.db.student(row["sid"])
                if not student or not student.get("telegram_id"):
                    continue
                try:
                    bot.api.send_message(int(student["telegram_id"]),
                                         deprived_message(student["name"], row["missed"]))
                    sent += 1
                except TelegramError:
                    failed += 1
            done.append("تقرير الأسبوع + %s رسالة" % ar.num(sent))

    daily_sent = bool(bot.db.setting("sent:%s:daily" % day))
    for circle in bot.db.circles():
        m = meeting(bot, circle["id"]) or {}
        days = parse_days(m.get("weekdays"))
        hhmm = m.get("time_hhmm") or ""
        if not days or not hhmm or now.weekday() not in days:
            continue
        try:
            h, mi = [int(x) for x in hhmm.split(":")[:2]]
            start = datetime.datetime.combine(now.date(), datetime.time(h, mi)).replace(tzinfo=ar.TZ)
        except Exception:  # noqa: BLE001
            continue
        try:
            lead = int(m.get("lead_minutes") or LEAD_MINUTES)
        except Exception:  # noqa: BLE001
            lead = LEAD_MINUTES
        pre_at = start - datetime.timedelta(minutes=lead)
        key_pre = "sent:%s:%s:pre" % (day, circle["id"])
        key_ros = "sent:%s:%s:roster" % (day, circle["id"])
        if pre_at <= now < start and not bot.db.setting(key_pre):
            if not post(bot, "pre", circle["id"], day, now):
                bot.db.set_setting(key_pre, now.isoformat(timespec="seconds"))
                done.append("رسالة الحلقة: " + circle["name"])
        if (start <= now < start + datetime.timedelta(minutes=120)
                and not bot.db.setting(key_ros) and not daily_sent):
            if not post(bot, "roster", circle["id"], day, now):
                bot.db.set_setting(key_ros, now.isoformat(timespec="seconds"))
                done.append("الكشف: " + circle["name"])
    return "ok" + (" — " + "، ".join(done) if done else "")

# ==================== الإدارة من الخاص ====================
def _private_menu(bot, cq, tid, chat_id, mid, data):
    if not _is_admin(bot, tid):
        return _answer(bot, cq, "الشاشة دي للإدارة بس.")
    _answer(bot, cq)
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "menu":
        return show_menu(bot, chat_id, mid)

    if action == "deprived":
        return bot.show(chat_id, mid, deprived_text(bot), kb([[btn("⬅️ رجوع", "me:menu")]]))

    if action == "daily":
        error = post_daily(bot)
        if error:
            return bot.show(chat_id, mid, "⚠️ " + error, kb([[btn("⬅️ رجوع", "me:menu")]]))
        return bot.show(chat_id, mid, "✅ كشف النهاردة نزل في الجروب.",
                        kb([[btn("📣 رسايل الجروب", "me:menu")]]))

    if action == "dtime":
        bot.db.set_session(tid, "daily_time", "{}")
        return bot.show(chat_id, mid,
                        "⏰ اكتبي وقت كشف النهاردة.\nمثال: 7 ص أو 07:00",
                        kb([[btn("إلغاء", "me:menu")]]))

    if action == "members":
        return members_screen(bot, chat_id, mid, refresh=(len(parts) > 2 and parts[2] == "refresh"))

    if action == "list":
        return show_schedule(bot, chat_id, mid)

    if action == "bind":
        gid = int(parts[2]) if len(parts) > 2 else None
        if gid:
            title = bot.db.setting("pending_group_title", "")
            bind(bot, gid, title)
            return bot.show(
                chat_id, mid,
                "✅ الجروب بقى مربوط%s.\nهبدأ أنزّل الكشف ورسالة الحلقة في مواعيدها." % ((": " + title) if title else ""),
                kb([[btn("📣 رسايل الجروب", "me:menu")]]),
            )
        return bot.show(chat_id, mid, _bind_help(bot), kb([[btn("⬅️ رجوع", "me:menu")]]))

    if action == "c":
        return circle_screen(bot, chat_id, mid, int(parts[2]))

    if action == "link":
        sid = int(parts[2])
        student = bot.db.student(sid)
        if not student:
            return bot.show(chat_id, mid, "الطالبة دي مش موجودة.", kb([[btn("⬅️ رجوع", "m:students")]]))
        now = ar.now().isoformat(timespec="seconds")
        with bot.db.connect() as c:
            c.run("UPDATE students SET telegram_id=NULL, linked_at=NULL WHERE telegram_id=? AND id<>?", (tid, sid))
            c.run("UPDATE students SET telegram_id=?, linked_at=? WHERE id=?", (tid, now, sid))
        bot.send(chat_id, "✅ حسابك بقى مربوط بـ %s — دلوقتي أزرار الجروب هتتسجل باسمها." % student["name"])
        return bot.show(chat_id, mid, bot.student_card(sid), bot.student_card_kb(sid))

    if action == "d":
        cid, wd = int(parts[2]), int(parts[3])
        m = meeting(bot, cid) or {}
        days = parse_days(m.get("weekdays"))
        if wd in days:
            days.remove(wd)
        else:
            days.append(wd)
        save_meeting(bot, cid, weekdays=",".join(str(d) for d in sorted(days)))
        return circle_screen(bot, chat_id, mid, cid)

    if action == "t":
        cid = int(parts[2])
        bot.db.set_session(tid, ST_MEETING_TIME, json.dumps({"circle_id": cid}))
        return bot.show(
            chat_id, mid,
            "⏰ اكتبي وقت الحلقة.\nمثال: 6:30 م أو 18:30",
            kb([[btn("إلغاء", "me:c:%s" % cid)]]),
        )

    if action == "s":
        cid = int(parts[2])
        bot.db.set_session(tid, ST_MEETING_SURAH, json.dumps({"circle_id": cid}))
        return bot.show(
            chat_id, mid,
            "📖 اكتبي اسم السورة أو الجزء اللي الحلقة فيه.",
            kb([[btn("إلغاء", "me:c:%s" % cid)]]),
        )

    if action == "pick":
        kind = parts[2] if len(parts) > 2 else "roster"
        rows = [[btn(c["name"], "me:post:%s:%s" % (kind, c["id"]))] for c in bot.db.circles()]
        rows.append([btn("⬅️ رجوع", "me:menu")])
        title = "📋 كشف أنهي حلقة؟" if kind == "roster" else "📝 رسالة أنهي حلقة؟"
        return bot.show(chat_id, mid, title, kb(rows))

    if action == "post":
        kind = parts[2]
        cid = int(parts[3])
        error = post(bot, kind, cid)
        if error:
            return bot.show(chat_id, mid, "⚠️ " + error, kb([[btn("⬅️ رجوع", "me:menu")]]))
        circle = bot.db.circle(cid) or {"name": ""}
        what = "الكشف" if kind == "roster" else "رسالة الحلقة"
        return bot.show(
            chat_id, mid,
            "✅ %s نزل في الجروب — حلقة %s" % (what, circle["name"]),
            kb([[btn("📣 رسايل الجروب", "me:menu")]]),
        )

    if action == "report":
        return bot.send(chat_id, report_text(bot))

    return _answer(bot, cq)

def show_menu(bot, chat_id, mid):
    gid = group_id(bot)
    title = bot.db.setting("group_title", "")
    if gid:
        state = "الجروب: %s ✅" % (title or gid)
    else:
        state = "الجروب: مش مربوط ⚠️"
    today = ar.now().weekday()
    lines = ["📣 رسايل الجروب", "━━━━━━━━━━━━━━", state]
    todays = [c for c in bot.db.circles() if today in parse_days((meeting(bot, c["id"]) or {}).get("weekdays"))]
    if todays:
        lines.append("حلقات النهاردة: " + "، ".join(c["name"] for c in todays))
    else:
        lines.append("مفيش حلقات متسجلة النهاردة.")
    lines.append("")
    lines.append("كشف النهاردة بينزل كل يوم %s الساعة %s." % (
        fmt_days(parse_days(daily_days(bot))), fmt_time(daily_time(bot))))
    lines.append("ورسالة الحلقة بتنزل قبل الحلقة بنص ساعة.")
    lines.append("وتقدري تنزّلهم بإيدك من الأزرار.")
    rows = [
        [btn("📋 نزّلي كشف النهاردة", "me:daily"), btn("⏰ وقت الكشف اليومي", "me:dtime")],
        [btn("📋 كشف حلقة", "me:pick:roster"), btn("📝 رسالة الحلقة", "me:pick:pre")],
        [btn("📊 تقرير الجروب", "me:report"), btn("🚫 المحرومات", "me:deprived")],
        [btn("👥 مين في الجروب", "me:members"), btn("📅 مواعيد الحلقات", "me:list")],
        [btn("🔗 ربط الجروب", "me:bind")],
        [btn("⬅️ رجوع", "m:admin")],
    ]
    return bot.show(chat_id, mid, "\n".join(lines), kb(rows))

def show_schedule(bot, chat_id, mid):
    lines = ["📅 مواعيد الحلقات", "━━━━━━━━━━━━━━"]
    rows = []
    for c in bot.db.circles():
        lines.append("• %s — %s" % (c["name"], meeting_label(bot, c["id"])))
        rows.append([btn(c["name"], "me:c:%s" % c["id"])])
    if not rows:
        lines.append("مفيش حلقات لسه.")
    lines.append("")
    lines.append("اختاري حلقة تعدّلي موعدها.")
    rows.append([btn("⬅️ رجوع", "me:menu")])
    return bot.show(chat_id, mid, "\n".join(lines), kb(rows))

def circle_screen(bot, chat_id, mid, circle_id):
    circle = bot.db.circle(circle_id)
    if not circle:
        return bot.show(chat_id, mid, "الحلقة دي مش موجودة.", kb([[btn("⬅️ رجوع", "me:list")]]))
    m = meeting(bot, circle_id) or {}
    days = parse_days(m.get("weekdays"))
    lines = [
        "⚙️ حلقة %s" % circle["name"],
        "━━━━━━━━━━━━━━",
        "الموعد: %s" % meeting_label(bot, circle_id),
        "",
        "دوسي على اليوم تضيفيه أو تشيله:",
    ]
    day_buttons = [btn(("✅ " if d in days else "") + ar.WEEKDAYS[d], "me:d:%s:%s" % (circle_id, d)) for d in range(7)]
    rows = [day_buttons[0:2], day_buttons[2:4], day_buttons[4:6], day_buttons[6:7]]
    rows.append([btn("⏰ الوقت", "me:t:%s" % circle_id), btn("📖 السورة", "me:s:%s" % circle_id)])
    rows.append([btn("⬅️ رجوع", "me:list")])
    return bot.show(chat_id, mid, "\n".join(lines), kb(rows))

def _bind_help(bot):
    gid = group_id(bot)
    if gid:
        return (
            "الجروب الحالي: %s\n\n"
            "لو عايزة تغيّريه: شيلي البوت من الجروب القديم وضيفيه في الجديد، "
            "وهيبعتلك زرار الربط هنا." % (bot.db.setting("group_title", "") or gid)
        )
    return (
        "الجروب مش مربوط لسه.\n\n"
        "١) ضيفي البوت في جروب الحلقة (Add member).\n"
        "٢) هيبعتلك هنا زرار «اربطي الجروب ده» — دوسي عليه."
    )

def on_private_text(bot, chat_id, tid, session, text):
    """خطوات كتابة الوقت والسورة (من الخاص)."""
    state = session.get("state")
    if state == "daily_time":
        hhmm = parse_time(text)
        if not hhmm:
            bot.send(chat_id, "مش فاهمة الوقت 🤔 اكتبيه زي: 7 ص أو 07:00")
            return True
        bot.db.set_setting("daily_time", hhmm)
        bot.db.clear_session(tid)
        bot.send(chat_id, "✅ كشف النهاردة هينزل الساعة %s" % fmt_time(hhmm))
        show_menu(bot, chat_id, None)
        return True
    try:
        payload = json.loads(session.get("payload") or "{}")
    except Exception:  # noqa: BLE001
        payload = {}
    cid = int(payload.get("circle_id") or 0)
    circle = bot.db.circle(cid) if cid else None
    if not circle:
        bot.db.clear_session(tid)
        return bot.admin_menu(chat_id, note="الحلقة مش موجودة، نبدئها من الأول.")

    if state == ST_MEETING_TIME:
        hhmm = parse_time(text)
        if not hhmm:
            bot.send(chat_id, "مش فاهمة الوقت 🤔 اكتبيه زي: 6:30 م أو 18:30")
            return True
        save_meeting(bot, cid, time_hhmm=hhmm)
        bot.db.clear_session(tid)
        bot.send(chat_id, "✅ وقت حلقة %s بقى %s" % (circle["name"], fmt_time(hhmm)))
        circle_screen(bot, chat_id, None, cid)
        return True

    if state == ST_MEETING_SURAH:
        name = " ".join((text or "").split())
        if len(name) < 2:
            bot.send(chat_id, "اكتبي اسم السورة (حرفين على الأقل).")
            return True
        save_meeting(bot, cid, surah=name[:60])
        bot.db.clear_session(tid)
        bot.send(chat_id, "✅ سورة حلقة %s بقت %s" % (circle["name"], name[:60]))
        circle_screen(bot, chat_id, None, cid)
        return True

    bot.db.clear_session(tid)
    return False

# ==================== التقارير ====================
def report_text(bot, day=None):
    day = day or ar.today_str()
    out = ["📊 تقرير الجروب — %s" % ar.pretty_date(day)]
    any_rows = False
    for c in bot.db.circles():
        rows = day_rows(bot, c["id"], day)
        if not rows:
            continue
        any_rows = True
        sard = [r for r in rows if int(r["sard"] or 0)]
        present = [r for r in rows if int(r["present"] or 0) and not int(r["read_ok"] or 0)]
        read = [r for r in rows if int(r["read_ok"] or 0)]
        absent = [r for r in rows if int(r["absent"] or 0)]
        turns = sorted([r for r in rows if int(r["turn"] or 0)], key=lambda r: int(r["turn_id"] or 0))
        out.append("")
        out.append("━━━ حلقة %s (%s طالبة) ━━━" % (c["name"], ar.num(len(rows))))
        out.append("✅ السرد: %s · ✋ سجّلوا: %s · 🗣️ قرأوا: %s · 🚫 معتذرة: %s" % (
            ar.num(len(sard)), ar.num(len(present)), ar.num(len(read)), ar.num(len(absent))))
        if turns:
            out.append("🎧 أدوار التسميع: " + " · ".join(
                "%s. %s" % (ar.num(i), r["name"]) for i, r in enumerate(turns, 1)))
        else:
            out.append("🎧 أدوار التسميع: مفيش")
        missing = [r["name"] for r in rows if not int(r["sard"] or 0)]
        if missing:
            out.append("⏳ لسه ما سردوش: " + "، ".join(missing))
    if not any_rows:
        out.append("\nمفيش طالبات مسجلين لسه.")
    return "\n".join(out)
