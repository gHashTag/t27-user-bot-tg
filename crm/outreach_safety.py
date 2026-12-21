"""outreach_safety.py — общий слой безопасности исходящих рассылок.

Портировано из /root/house_bot/outreach_safety.py без ослабления лимитов:
  - MAX_PER_DAY = 25 (базовый суточный лимит на аккаунт)
  - BATCH_SIZE = 8, BATCH_PAUSE_S = 900 (15 минут между пачками)
  - DEGRADE_AT_COUNT = 2 за 7 дней -> снижение лимита до 15
  - STOP_AT_COUNT = 3 за 7 дней -> полный стоп (ручной сброс)
  - PEERFLOOD_PAUSE_HOURS = 48

В отличие от оригинала:
  - использует stdlib zoneinfo (без обязательного pytz);
  - НЕ хардкодит /root/house_bot/outreach_safety.db (путь задаётся через
    OUTREACH_SAFETY_DB_PATH или аргумент db_path);
  - НЕ вызывает init_db() при импорте модуля (явный вызов init_db()).
"""
import os
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("OUTREACH_SAFETY_DB_PATH", os.path.join(BASE_DIR, "outreach_safety.db"))
TZ = ZoneInfo("Asia/Bangkok")

# Не ослаблять без GO владельца.
DEFAULT_MAX_PER_DAY = 25
DEFAULT_BATCH_SIZE = 8
DEFAULT_BATCH_PAUSE_S = 900

FLOOD_WINDOW_DAYS = 7
DEGRADE_AT_COUNT = 2      # 2 флуд-блока за 7 дней -> снизить лимит
DEGRADE_TO_LIMIT = 15
STOP_AT_COUNT = 3         # 3 флуд-блока за 7 дней -> полный стоп
PEERFLOOD_PAUSE_HOURS = 48


def _resolve_path(db_path=None):
    return db_path or os.environ.get("OUTREACH_SAFETY_DB_PATH") or DB_PATH


def _conn(db_path=None):
    conn = sqlite3.connect(_resolve_path(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path=None):
    conn = _conn(db_path)
    c = conn.cursor()
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS flood_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            script TEXT NOT NULL,
            error_type TEXT NOT NULL,
            sent_before INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS pause_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            paused_until TEXT,
            reason TEXT
        );

        CREATE TABLE IF NOT EXISTS stop_flag (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            stopped INTEGER NOT NULL DEFAULT 0,
            reason TEXT,
            ts TEXT
        );

        CREATE TABLE IF NOT EXISTS daily_limit_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            current_limit INTEGER NOT NULL,
            updated_at TEXT,
            reason TEXT
        );

        CREATE TABLE IF NOT EXISTS daily_sent (
            date TEXT NOT NULL,
            script TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (date, script)
        );

        CREATE TABLE IF NOT EXISTS audience_runs (
            audience TEXT PRIMARY KEY,
            last_run_ts TEXT,
            last_sent INTEGER,
            last_skipped INTEGER,
            last_unavailable INTEGER,
            queue_remaining INTEGER
        );

        CREATE TABLE IF NOT EXISTS contact_outcomes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            script TEXT NOT NULL,
            phone TEXT NOT NULL,
            status TEXT NOT NULL,
            ts TEXT NOT NULL
        );
        """
    )
    c.execute("INSERT OR IGNORE INTO pause_state (id, paused_until, reason) VALUES (1, NULL, NULL)")
    c.execute("INSERT OR IGNORE INTO stop_flag (id, stopped, reason, ts) VALUES (1, 0, NULL, NULL)")
    conn.commit()
    conn.close()


def now_bkk():
    return datetime.now(TZ)


def is_quiet_hours(now, quiet_start, quiet_end):
    h = now.hour
    if quiet_start > quiet_end:
        return h >= quiet_start or h < quiet_end
    return quiet_start <= h < quiet_end


def set_daily_limit(max_per_day, db_path=None):
    """Гарантирует, что daily_limit_state существует; при первом запуске сид = max_per_day."""
    conn = _conn(db_path)
    c = conn.cursor()
    c.execute("SELECT current_limit FROM daily_limit_state WHERE id = 1")
    row = c.fetchone()
    if row is None:
        c.execute(
            "INSERT INTO daily_limit_state (id, current_limit, updated_at, reason) VALUES (1, ?, ?, ?)",
            (max_per_day, now_bkk().isoformat(), "seed"),
        )
        conn.commit()
    conn.close()


def get_effective_limit(max_per_day, db_path=None):
    """Действующий дневной лимит = min(max_per_day, текущий сниженный лимит в БД)."""
    set_daily_limit(max_per_day, db_path=db_path)
    conn = _conn(db_path)
    row = conn.execute("SELECT current_limit FROM daily_limit_state WHERE id = 1").fetchone()
    conn.close()
    current = row["current_limit"] if row else max_per_day
    return min(max_per_day, current)


def get_stop_flag(db_path=None):
    conn = _conn(db_path)
    row = conn.execute("SELECT stopped, reason, ts FROM stop_flag WHERE id = 1").fetchone()
    conn.close()
    if row is None:
        return False, None
    return bool(row["stopped"]), row["reason"]


def get_pause_until(db_path=None):
    conn = _conn(db_path)
    row = conn.execute("SELECT paused_until FROM pause_state WHERE id = 1").fetchone()
    conn.close()
    if row is None or not row["paused_until"]:
        return None
    return datetime.fromisoformat(row["paused_until"])


def get_today_sent(script, db_path=None):
    today = now_bkk().strftime("%Y-%m-%d")
    conn = _conn(db_path)
    row = conn.execute(
        "SELECT count FROM daily_sent WHERE date = ? AND script = ?", (today, script)
    ).fetchone()
    conn.close()
    return row["count"] if row else 0


def increment_today_sent(script, n=1, db_path=None):
    today = now_bkk().strftime("%Y-%m-%d")
    conn = _conn(db_path)
    conn.execute(
        """INSERT INTO daily_sent (date, script, count) VALUES (?, ?, ?)
           ON CONFLICT(date, script) DO UPDATE SET count = count + excluded.count""",
        (today, script, n),
    )
    conn.commit()
    conn.close()


def hours_since_last_run(audience, db_path=None):
    conn = _conn(db_path)
    row = conn.execute(
        "SELECT last_run_ts FROM audience_runs WHERE audience = ?", (audience,)
    ).fetchone()
    conn.close()
    if row is None or not row["last_run_ts"]:
        return None
    last = datetime.fromisoformat(row["last_run_ts"])
    return (now_bkk() - last).total_seconds() / 3600.0


def record_run_end(audience, script, sent, skipped, unavailable, queue_remaining, db_path=None):
    conn = _conn(db_path)
    conn.execute(
        """INSERT INTO audience_runs (audience, last_run_ts, last_sent, last_skipped, last_unavailable, queue_remaining)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(audience) DO UPDATE SET
             last_run_ts=excluded.last_run_ts, last_sent=excluded.last_sent,
             last_skipped=excluded.last_skipped, last_unavailable=excluded.last_unavailable,
             queue_remaining=excluded.queue_remaining""",
        (audience, now_bkk().isoformat(), sent, skipped, unavailable, queue_remaining),
    )
    conn.commit()
    conn.close()


def record_contact_outcome(script, phone, status, db_path=None):
    conn = _conn(db_path)
    conn.execute(
        "INSERT INTO contact_outcomes (script, phone, status, ts) VALUES (?, ?, ?, ?)",
        (script, phone, status, now_bkk().isoformat()),
    )
    conn.commit()
    conn.close()


def preflight(audience, script, max_per_day, quiet_start, quiet_end, min_hours_between_runs=72,
              pool_mode=False, db_path=None, now=None):
    """Возвращает dict: {ok: bool, reason: str|None, effective_limit: int, already_sent_today: int}."""
    now = now or now_bkk()

    stopped, stop_reason = get_stop_flag(db_path=db_path)
    if stopped:
        return {"ok": False, "reason": f"Рассылка остановлена (флаг stop_flag): {stop_reason}",
                "effective_limit": 0, "already_sent_today": 0}

    paused_until = get_pause_until(db_path=db_path)
    if paused_until and now < paused_until:
        left = paused_until - now
        return {"ok": False,
                "reason": f"Пауза после флуд-блока активна ещё {left.total_seconds() / 3600:.1f} ч (до {paused_until.isoformat()})",
                "effective_limit": 0, "already_sent_today": 0}

    if is_quiet_hours(now, quiet_start, quiet_end):
        return {"ok": False, "reason": f"Тихий час Bangkok ({quiet_start}:00–{quiet_end}:00), сейчас {now.strftime('%H:%M')}",
                "effective_limit": 0, "already_sent_today": 0}

    hsr = hours_since_last_run(audience, db_path=db_path)
    if hsr is not None and hsr < min_hours_between_runs:
        return {"ok": False,
                "reason": f"С прошлой рассылки аудитории '{audience}' прошло {hsr:.1f} ч (< {min_hours_between_runs} ч)",
                "effective_limit": 0, "already_sent_today": 0}

    if pool_mode:
        return {"ok": True, "reason": None, "effective_limit": max_per_day, "already_sent_today": 0}

    effective_limit = get_effective_limit(max_per_day, db_path=db_path)
    already_sent = get_today_sent(script, db_path=db_path)
    if already_sent >= effective_limit:
        return {"ok": False, "reason": f"Дневной лимит уже достигнут ({already_sent}/{effective_limit})",
                "effective_limit": effective_limit, "already_sent_today": already_sent}

    return {"ok": True, "reason": None, "effective_limit": effective_limit, "already_sent_today": already_sent}


def record_flood(script, error_type, sent_before, db_path=None):
    """Логирует флуд-событие, проверяет окно 7 дней, применяет деградацию/стоп/паузу."""
    conn = _conn(db_path)
    ts = now_bkk().isoformat()
    conn.execute(
        "INSERT INTO flood_log (ts, script, error_type, sent_before) VALUES (?, ?, ?, ?)",
        (ts, script, error_type, sent_before),
    )
    conn.commit()

    since = (now_bkk() - timedelta(days=FLOOD_WINDOW_DAYS)).isoformat()
    count_7d = conn.execute(
        "SELECT COUNT(*) AS n FROM flood_log WHERE ts >= ?", (since,)
    ).fetchone()["n"]

    actions = [f"Флуд-событие #{count_7d} за последние {FLOOD_WINDOW_DAYS} дн. (тип: {error_type}, скрипт: {script})"]

    if error_type == "PeerFloodError":
        paused_until = (now_bkk() + timedelta(hours=PEERFLOOD_PAUSE_HOURS)).isoformat()
        conn.execute(
            "UPDATE pause_state SET paused_until = ?, reason = ? WHERE id = 1",
            (paused_until, f"PeerFloodError в {script} в {ts}"),
        )
        actions.append(f"Установлена пауза на {PEERFLOOD_PAUSE_HOURS} ч, до {paused_until}")

    if count_7d >= STOP_AT_COUNT:
        conn.execute(
            "UPDATE stop_flag SET stopped = 1, reason = ?, ts = ? WHERE id = 1",
            (f"{count_7d} флуд-блоков за {FLOOD_WINDOW_DAYS} дн. — авто-стоп", ts),
        )
        actions.append(f"ПОЛНАЯ ОСТАНОВКА: {count_7d} флуд-блоков за {FLOOD_WINDOW_DAYS} дн. Нужен ручной перезапуск (сброс stop_flag).")
    elif count_7d >= DEGRADE_AT_COUNT:
        conn.execute(
            """INSERT INTO daily_limit_state (id, current_limit, updated_at, reason) VALUES (1, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET current_limit=excluded.current_limit,
                 updated_at=excluded.updated_at, reason=excluded.reason""",
            (DEGRADE_TO_LIMIT, ts, f"{count_7d} флуд-блоков за {FLOOD_WINDOW_DAYS} дн. — авто-снижение лимита"),
        )
        actions.append(f"Дневной лимит снижен до {DEGRADE_TO_LIMIT} ({count_7d} флуд-блоков за {FLOOD_WINDOW_DAYS} дн.)")

    conn.commit()
    conn.close()
    return actions


def manual_reset_stop(db_path=None):
    """Ручной сброс полной остановки. Вызывается только человеком, не автоматикой."""
    conn = _conn(db_path)
    conn.execute("UPDATE stop_flag SET stopped = 0, reason = NULL, ts = NULL WHERE id = 1")
    conn.commit()
    conn.close()


def manual_set_stop(reason: str, db_path=None):
    """Ручная аварийная остановка — тот же stop_flag, что и авто-стоп после 3 флуд-блоков."""
    conn = _conn(db_path)
    conn.execute(
        "UPDATE stop_flag SET stopped = 1, reason = ?, ts = ? WHERE id = 1",
        (reason, now_bkk().isoformat()),
    )
    conn.commit()
    conn.close()
