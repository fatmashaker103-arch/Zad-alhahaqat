"""قاعدة البيانات: SQLite محليًا، PostgreSQL في الاستضافة.

DATABASE_URL فارغ  -> ملف SQLite في data/zad.sqlite3
DATABASE_URL = postgresql://... -> PostgreSQL (Neon وغيرها)
"""
from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

log = logging.getLogger("zad.db")

SEED_CIRCLES = ["البقرة", "آل عمران", "النساء", "المائدة", "الأعراف", "يونس"]


def _normalize(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


class _Conn:
    """غلاف موحّد حول اتصال SQLite أو PostgreSQL."""

    def __init__(self, raw, is_pg: bool):
        self.raw = raw
        self.is_pg = is_pg

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.is_pg else sql

    def q(self, sql: str, params=()) -> List[Dict[str, Any]]:
        cur = self.raw.cursor()
        cur.execute(self._sql(sql), tuple(params))
        rows = cur.fetchall()
        out = []
        for row in rows:
            out.append(dict(row) if not isinstance(row, dict) else row)
        cur.close()
        return out

    def one(self, sql: str, params=()) -> Optional[Dict[str, Any]]:
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params=(), default=None):
        row = self.one(sql, params)
        if not row:
            return default
        value = list(row.values())[0]
        return default if value is None else value

    def run(self, sql: str, params=()) -> int:
        cur = self.raw.cursor()
        cur.execute(self._sql(sql), tuple(params))
        n = cur.rowcount
        cur.close()
        return n


class Database:
    def __init__(self, url: Optional[str] = None):
        self.url = _normalize(url if url is not None else os.environ.get("DATABASE_URL", ""))
        self.is_pg = self.url.startswith(("postgresql://", "postgres://"))
        self.path = ""
        if not self.is_pg:
            path = self.url[len("sqlite:///"):] if self.url.startswith("sqlite:///") else self.url
            self.path = path or os.path.join("data", "zad.sqlite3")
            folder = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(folder, exist_ok=True)

    # ---------- اتصال ----------
    @contextmanager
    def connect(self):
        if self.is_pg:
            import psycopg
            from psycopg.rows import dict_row
            raw = psycopg.connect(self.url, connect_timeout=15, row_factory=dict_row)
            conn = _Conn(raw, True)
        else:
            raw = sqlite3.connect(self.path, timeout=20)
            raw.row_factory = sqlite3.Row
            raw.execute("PRAGMA foreign_keys = ON")
            raw.execute("PRAGMA journal_mode = WAL")
            conn = _Conn(raw, False)
        try:
            yield conn
            raw.commit()
        except Exception:
            try:
                raw.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                raw.close()
            except Exception:
                pass

    # ---------- إنشاء الجداول ----------
    def init(self) -> None:
        idcol = "SERIAL PRIMARY KEY" if self.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        statements = [
            f"""CREATE TABLE IF NOT EXISTS circles(
                id {idcol},
                name TEXT NOT NULL UNIQUE,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS students(
                id {idcol},
                name TEXT NOT NULL,
                circle_id INTEGER NOT NULL,
                code TEXT NOT NULL UNIQUE,
                telegram_id BIGINT UNIQUE,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                linked_at TEXT)""",
            f"""CREATE TABLE IF NOT EXISTS staff(
                telegram_id BIGINT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                circle_id INTEGER,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS records(
                id {idcol},
                student_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                day TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(student_id, kind, day))""",
            """CREATE TABLE IF NOT EXISTS sessions(
                telegram_id BIGINT PRIMARY KEY,
                state TEXT,
                payload TEXT,
                updated_at TEXT)""",
            """CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY,
                value TEXT)""",
            """CREATE TABLE IF NOT EXISTS seen_updates(
                update_id BIGINT PRIMARY KEY,
                ts TEXT NOT NULL)""",
            "CREATE INDEX IF NOT EXISTS idx_students_circle ON students(circle_id)",
            "CREATE INDEX IF NOT EXISTS idx_records_day ON records(day)",
            "CREATE INDEX IF NOT EXISTS idx_records_student ON records(student_id)",
        ]
        with self.connect() as c:
            for stmt in statements:
                c.run(stmt)
            for name in SEED_CIRCLES:
                c.run("INSERT INTO circles(name, created_at) VALUES(?,?) ON CONFLICT(name) DO NOTHING",
                      (name, _now()))
        log.info("قاعدة البيانات جاهزة (%s)", "PostgreSQL" if self.is_pg else self.path)

    # ---------- الحلقات ----------
    def circles(self, only_active: bool = True) -> List[Dict]:
        sql = "SELECT * FROM circles"
        if only_active:
            sql += " WHERE active=1"
        sql += " ORDER BY id"
        with self.connect() as c:
            return c.q(sql)

    def circle(self, circle_id: int) -> Optional[Dict]:
        with self.connect() as c:
            return c.one("SELECT * FROM circles WHERE id=?", (circle_id,))

    def add_circle(self, name: str) -> Optional[Dict]:
        with self.connect() as c:
            exists = c.one("SELECT * FROM circles WHERE name=?", (name,))
            if exists:
                return None
            c.run("INSERT INTO circles(name, created_at) VALUES(?,?)", (name, _now()))
            return c.one("SELECT * FROM circles WHERE name=?", (name,))

    # ---------- الطالبات ----------
    def add_student(self, name: str, circle_id: int, code: str) -> int:
        with self.connect() as c:
            c.run("INSERT INTO students(name, circle_id, code, created_at) VALUES(?,?,?,?)",
                  (name, circle_id, code, _now()))
            return int(c.scalar("SELECT id FROM students WHERE code=?", (code,), 0))

    def student(self, student_id: int) -> Optional[Dict]:
        with self.connect() as c:
            return c.one("""SELECT s.*, c.name AS circle_name FROM students s
                            LEFT JOIN circles c ON c.id=s.circle_id WHERE s.id=?""", (student_id,))

    def student_by_code(self, code: str) -> Optional[Dict]:
        with self.connect() as c:
            return c.one("""SELECT s.*, c.name AS circle_name FROM students s
                            LEFT JOIN circles c ON c.id=s.circle_id WHERE s.code=?""", (code,))

    def student_any_by_telegram(self, telegram_id: int) -> Optional[Dict]:
        """حتى لو الطالبة موقوفة — لتمييزها عن الغرباء."""
        with self.connect() as c:
            return c.one("""SELECT s.*, c.name AS circle_name FROM students s
                            LEFT JOIN circles c ON c.id=s.circle_id
                            WHERE s.telegram_id=?""", (telegram_id,))

    def student_by_telegram(self, telegram_id: int) -> Optional[Dict]:
        with self.connect() as c:
            return c.one("""SELECT s.*, c.name AS circle_name FROM students s
                            LEFT JOIN circles c ON c.id=s.circle_id
                            WHERE s.telegram_id=? AND s.active=1""", (telegram_id,))

    def students(self, circle_id: Optional[int] = None, only_active: bool = True) -> List[Dict]:
        sql = """SELECT s.*, c.name AS circle_name FROM students s
                 LEFT JOIN circles c ON c.id=s.circle_id WHERE 1=1"""
        params: List[Any] = []
        if circle_id:
            sql += " AND s.circle_id=?"
            params.append(circle_id)
        if only_active:
            sql += " AND s.active=1"
        sql += " ORDER BY c.id, s.name"
        with self.connect() as c:
            return c.q(sql, params)

    def code_exists(self, code: str) -> bool:
        with self.connect() as c:
            return c.one("SELECT 1 AS x FROM students WHERE code=?", (code,)) is not None

    def link_student(self, code: str, telegram_id: int) -> Optional[Dict]:
        with self.connect() as c:
            row = c.one("SELECT * FROM students WHERE code=? AND active=1", (code,))
            if not row:
                return None
            if row.get("telegram_id") and int(row["telegram_id"]) != int(telegram_id):
                return {"error": "used"}
            other = c.one("SELECT id FROM students WHERE telegram_id=? AND id<>?", (telegram_id, row["id"]))
            if other:
                return {"error": "other"}
            c.run("UPDATE students SET telegram_id=?, linked_at=? WHERE id=?",
                  (telegram_id, _now(), row["id"]))
            return c.one("""SELECT s.*, c.name AS circle_name FROM students s
                            LEFT JOIN circles c ON c.id=s.circle_id WHERE s.id=?""", (row["id"],))

    def set_student_active(self, student_id: int, active: bool) -> None:
        with self.connect() as c:
            c.run("UPDATE students SET active=? WHERE id=?", (1 if active else 0, student_id))

    def reset_student_link(self, student_id: int) -> None:
        with self.connect() as c:
            c.run("UPDATE students SET telegram_id=NULL, linked_at=NULL WHERE id=?", (student_id,))

    def counts(self) -> Dict[str, int]:
        with self.connect() as c:
            return {
                "students": int(c.scalar("SELECT COUNT(*) FROM students WHERE active=1", (), 0)),
                "linked": int(c.scalar("SELECT COUNT(*) FROM students WHERE active=1 AND telegram_id IS NOT NULL", (), 0)),
                "circles": int(c.scalar("SELECT COUNT(*) FROM circles WHERE active=1", (), 0)),
                "today": int(c.scalar("SELECT COUNT(*) FROM records WHERE day=?", (_today(),), 0)),
            }

    # ---------- المعلمات والإدارة ----------
    def staff(self, telegram_id: int) -> Optional[Dict]:
        with self.connect() as c:
            return c.one("""SELECT st.*, c.name AS circle_name FROM staff st
                            LEFT JOIN circles c ON c.id=st.circle_id
                            WHERE st.telegram_id=? AND st.active=1""", (telegram_id,))

    def staff_list(self) -> List[Dict]:
        with self.connect() as c:
            return c.q("""SELECT st.*, c.name AS circle_name FROM staff st
                          LEFT JOIN circles c ON c.id=st.circle_id
                          WHERE st.active=1 ORDER BY st.role DESC, st.name""")

    def add_staff(self, telegram_id: int, name: str, role: str, circle_id: Optional[int] = None) -> None:
        with self.connect() as c:
            c.run("""INSERT INTO staff(telegram_id, name, role, circle_id, created_at)
                     VALUES(?,?,?,?,?)
                     ON CONFLICT(telegram_id) DO UPDATE SET name=?, role=?, circle_id=?, active=1""",
                  (telegram_id, name, role, circle_id, _now(), name, role, circle_id))

    def remove_staff(self, telegram_id: int) -> None:
        with self.connect() as c:
            c.run("UPDATE staff SET active=0 WHERE telegram_id=?", (telegram_id,))

    # ---------- السجلات ----------
    def add_record(self, student_id: int, kind: str, day: str) -> bool:
        with self.connect() as c:
            n = c.run("""INSERT INTO records(student_id, kind, day, created_at) VALUES(?,?,?,?)
                         ON CONFLICT(student_id, kind, day) DO NOTHING""",
                      (student_id, kind, day, _now()))
            return n > 0

    def student_counts(self, student_id: int, start: str, end: str) -> Dict[str, int]:
        with self.connect() as c:
            rows = c.q("""SELECT kind, COUNT(*) AS n FROM records
                          WHERE student_id=? AND day>=? AND day<=? GROUP BY kind""",
                       (student_id, start, end))
        out = {"hifz": 0, "murajaa": 0, "tasmee": 0}
        for row in rows:
            out[row["kind"]] = int(row["n"])
        return out

    def last_record_day(self, student_id: int) -> Optional[str]:
        with self.connect() as c:
            return c.scalar("SELECT MAX(day) FROM records WHERE student_id=?", (student_id,))

    def circle_day(self, circle_id: int, day: str) -> List[Dict]:
        with self.connect() as c:
            return c.q("""SELECT s.id, s.name, s.telegram_id,
                                 SUM(CASE WHEN r.kind='hifz' THEN 1 ELSE 0 END) AS hifz,
                                 SUM(CASE WHEN r.kind='murajaa' THEN 1 ELSE 0 END) AS murajaa,
                                 SUM(CASE WHEN r.kind='tasmee' THEN 1 ELSE 0 END) AS tasmee
                          FROM students s
                          LEFT JOIN records r ON r.student_id=s.id AND r.day=?
                          WHERE s.circle_id=? AND s.active=1
                          GROUP BY s.id, s.name, s.telegram_id
                          ORDER BY s.name""", (day, circle_id))

    def circle_week(self, circle_id: int, start: str, end: str) -> List[Dict]:
        with self.connect() as c:
            return c.q("""SELECT s.id, s.name,
                                 SUM(CASE WHEN r.kind='hifz' THEN 1 ELSE 0 END) AS hifz,
                                 SUM(CASE WHEN r.kind='murajaa' THEN 1 ELSE 0 END) AS murajaa,
                                 SUM(CASE WHEN r.kind='tasmee' THEN 1 ELSE 0 END) AS tasmee
                          FROM students s
                          LEFT JOIN records r ON r.student_id=s.id AND r.day>=? AND r.day<=?
                          WHERE s.circle_id=? AND s.active=1
                          GROUP BY s.id, s.name
                          ORDER BY s.name""", (start, end, circle_id))

    # ---------- الجلسات ----------
    def session(self, telegram_id: int) -> Optional[Dict]:
        with self.connect() as c:
            return c.one("SELECT * FROM sessions WHERE telegram_id=?", (telegram_id,))

    def set_session(self, telegram_id: int, state: str, payload: str = "") -> None:
        with self.connect() as c:
            c.run("""INSERT INTO sessions(telegram_id, state, payload, updated_at) VALUES(?,?,?,?)
                     ON CONFLICT(telegram_id) DO UPDATE SET state=?, payload=?, updated_at=?""",
                  (telegram_id, state, payload, _now(), state, payload, _now()))

    def clear_session(self, telegram_id: int) -> None:
        with self.connect() as c:
            c.run("DELETE FROM sessions WHERE telegram_id=?", (telegram_id,))

    # ---------- إعدادات وتكرار التحديثات ----------
    def setting(self, key: str, default: str = "") -> str:
        with self.connect() as c:
            value = c.scalar("SELECT value FROM settings WHERE key=?", (key,), None)
        return default if value is None else str(value)

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as c:
            c.run("""INSERT INTO settings(key, value) VALUES(?,?)
                     ON CONFLICT(key) DO UPDATE SET value=?""", (key, value, value))

    def first_time(self, update_id: int) -> bool:
        with self.connect() as c:
            n = c.run("""INSERT INTO seen_updates(update_id, ts) VALUES(?,?)
                         ON CONFLICT(update_id) DO NOTHING""", (update_id, _now()))
            return n > 0

    def prune_updates(self, keep_days: int = 3) -> None:
        import datetime
        cutoff = (_now_dt() - datetime.timedelta(days=keep_days)).isoformat(timespec="seconds")
        with self.connect() as c:
            c.run("DELETE FROM seen_updates WHERE ts < ?", (cutoff,))


def _now_dt():
    import datetime
    return datetime.datetime.now()


def _now() -> str:
    return _now_dt().isoformat(timespec="seconds")


def _today() -> str:
    try:
        import ar_utils
        return ar_utils.today_str()
    except Exception:
        import datetime
        return datetime.datetime.now().date().isoformat()
