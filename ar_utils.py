"""أدوات عربية: أرقام، تواريخ، تنسيق."""
from __future__ import annotations

import datetime as _dt
from typing import Optional

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Africa/Cairo")
except Exception:  # pragma: no cover
    TZ = _dt.timezone(_dt.timedelta(hours=2), "EET")

WEEKDAYS = {
    0: "الاثنين", 1: "الثلاثاء", 2: "الأربعاء", 3: "الخميس",
    4: "الجمعة", 5: "السبت", 6: "الأحد",
}
MONTHS = {
    1: "يناير", 2: "فبراير", 3: "مارس", 4: "أبريل", 5: "مايو", 6: "يونيو",
    7: "يوليو", 8: "أغسطس", 9: "سبتمبر", 10: "أكتوبر", 11: "نوفمبر", 12: "ديسمبر",
}

_ARABIC_INDIC = "٠١٢٣٤٥٦٧٨٩"
_LATIN = "0123456789"
_TO_AR = str.maketrans(_LATIN, _ARABIC_INDIC)
_TO_EN = str.maketrans(_ARABIC_INDIC, _LATIN)


def num(value) -> str:
    """يحوّل الرقم لأرقام عربية للعرض."""
    return str(value).translate(_TO_AR)


def normalize_digits(text: str) -> str:
    """يحوّل أي أرقام عربية/فارسية لأرقام لاتينية ويزيل المسافات."""
    if not text:
        return ""
    text = text.translate(_TO_EN)
    text = text.replace("۰", "0").replace("۱", "1").replace("۲", "2").replace("۳", "3")
    text = text.replace("۴", "4").replace("۵", "5").replace("۶", "6").replace("۷", "7")
    text = text.replace("۸", "8").replace("۹", "9")
    return "".join(ch for ch in text if not ch.isspace())


def now() -> _dt.datetime:
    return _dt.datetime.now(TZ)


def today() -> _dt.date:
    return now().date()


def today_str() -> str:
    return today().isoformat()


def days_back(n: int) -> str:
    """تاريخ قبل n يوم بصيغة ISO (لبداية نطاق)."""
    return (today() - _dt.timedelta(days=n)).isoformat()


def pretty_date(day: Optional[str] = None) -> str:
    d = _dt.date.fromisoformat(day) if day else today()
    return f"{WEEKDAYS[d.weekday()]} {num(d.day)} {MONTHS[d.month]} {num(d.year)}"


def short_date(day: str) -> str:
    d = _dt.date.fromisoformat(day)
    return f"{num(d.day)} {MONTHS[d.month]}"


def week_range_label() -> str:
    start = today() - _dt.timedelta(days=6)
    return f"{short_date(start.isoformat())} – {short_date(today().isoformat())}"
