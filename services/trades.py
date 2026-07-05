"""Сбор истории сделок из служебных лог-маркеров `TRADE_REC {json}` в SQLite.

Торговые скрипты (altaflipper.py, bitokflipper.py) на КАЖДУЮ закрытую сделку
печатают одну строку `TRADE_REC {json}` в свой лог — без всякого I/O/БД на
сервере, чтобы не влиять на скорость торговли. Бот и так тейлит эти логи; здесь
мы вынимаем такие строки и складываем сделки в ЛОКАЛЬНУЮ SQLite-базу бота
(settings.trades_db_path).

Надёжность:
  • запись идемпотентна — `INSERT OR IGNORE` по детерминированному ключу
    `id = "{host}:{rec_id}"`, поэтому повторное чтение того же хвоста лога не
    плодит дублей;
  • SQLite (sync) дёргается через `asyncio.to_thread`, чтобы не блокировать
    event loop бота; внутри — WAL + busy_timeout + per-write соединение,
    плюс threading.Lock на случай параллельных писателей (альта + биток).
"""
from __future__ import annotations

import os
import re
import json
import time
import sqlite3
import asyncio
import logging
import threading
from typing import Any, Optional

from ..config import settings

log = logging.getLogger(__name__)

_RE_TRADE_REC = re.compile(r"TRADE_REC\s+(\{.*\})")

# Поля маркера, которые кладём в строку (порядок = порядок колонок в INSERT).
_FIELDS = (
    "ts", "type", "account", "symbol", "side", "status", "volume",
    "notional_usd", "leverage", "entry_price", "pnl", "total_pnl",
    "duration_sec", "balance_after", "position_id", "trade_count", "config_name",
)

_write_lock = threading.Lock()
_schema_ready = False

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id            TEXT PRIMARY KEY,     -- "{host}:{rec_id}" — ключ дедупа
    rec_id        TEXT,                 -- id из маркера (positionId либо ts-symbol-type)
    host          TEXT,                 -- сервер, с которого пришла сделка
    ts            REAL,                 -- unix-время закрытия
    ts_iso        TEXT,                 -- UTC, человекочитаемо
    type          TEXT,                 -- 'alta' | 'warmup' | 'bitok'
    account       TEXT,
    symbol        TEXT,
    side          TEXT,                 -- 'LONG' | 'SHORT'
    status        TEXT,                 -- причина закрытия / статус
    volume        INTEGER,              -- объём в контрактах
    notional_usd  REAL,                 -- объём в USD
    leverage      INTEGER,
    entry_price   REAL,
    pnl           REAL,                 -- реализованный PnL (NULL если неизвестен)
    pnl_known     INTEGER,              -- 1/0
    total_pnl     REAL,                 -- накопленный итог скрипта на момент сделки
    duration_sec  REAL,
    balance_after REAL,
    position_id   TEXT,                 -- MEXC positionId
    trade_count   INTEGER,
    config_name   TEXT,                 -- идентификатор сессии/конфига
    session_id    TEXT,                 -- _id сессии бота (если известна)
    user_id       INTEGER,
    account_idx   INTEGER,
    account_name  TEXT,
    recorded_at   REAL,                 -- когда бот записал строку
    -- ── тестовая торговля (type='test') ─────────────────────────────────
    commission    REAL,                 -- уплаченная комиссия по сделке (оценка)
    pnl_gross     REAL,                 -- PnL без учёта комиссии (для нулевых ≈ pnl)
    pnl_proj      REAL,                 -- проекция PnL по МАКС-объёму токена
    test_account  TEXT                  -- стабильный id тест-аккаунта (имя)
);
CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts);
CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol);
CREATE INDEX IF NOT EXISTS idx_trades_account ON trades(account);
CREATE INDEX IF NOT EXISTS idx_trades_type ON trades(type);
CREATE INDEX IF NOT EXISTS idx_trades_user ON trades(user_id);
CREATE INDEX IF NOT EXISTS idx_trades_session ON trades(session_id);
-- ВНИМАНИЕ: индекс по test_account здесь НЕ создаём. На старой БД колонки
-- ещё нет, и executescript упал бы с "no such column" ДО ALTER-миграции ниже.
-- Индекс создаётся в _ensure_schema уже ПОСЛЕ досоздания колонок.
"""

# Колонки, добавленные после первого релиза схемы. На уже существующей БД
# `CREATE TABLE IF NOT EXISTS` их не создаст — досоздаём через ALTER TABLE.
_MIGRATION_COLUMNS = (
    ("commission", "REAL"),
    ("pnl_gross", "REAL"),
    ("pnl_proj", "REAL"),
    ("test_account", "TEXT"),
)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Создать таблицу/индексы и доставить недостающие колонки на старой БД."""
    conn.executescript(_SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(trades)").fetchall()}
    for col, decl in _MIGRATION_COLUMNS:
        if col not in have:
            conn.execute(f"ALTER TABLE trades ADD COLUMN {col} {decl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_test_acc "
                 "ON trades(test_account)")


def parse_trade_recs(text: str) -> list[dict]:
    """Вытащить все валидные TRADE_REC-маркеры из текста лога."""
    out: list[dict] = []
    for line in (text or "").splitlines():
        m = _RE_TRADE_REC.search(line)
        if not m:
            continue
        try:
            rec = json.loads(m.group(1))
            if isinstance(rec, dict) and rec.get("id"):
                out.append(rec)
        except Exception:
            continue
    return out


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.trades_db_path, timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _insert_rows_sync(rows: list[tuple]) -> int:
    """Синхронная вставка пачки сделок (INSERT OR IGNORE). Возвращает число
    реально добавленных. Никогда не бросает наружу критично — логирует и 0."""
    global _schema_ready
    if not rows:
        return 0
    try:
        with _write_lock:
            conn = _connect()
            try:
                if not _schema_ready:
                    _ensure_schema(conn)
                    _schema_ready = True
                before = conn.total_changes
                conn.executemany(
                    "INSERT OR IGNORE INTO trades ("
                    "id, rec_id, host, ts, ts_iso, type, account, symbol, side, status, "
                    "volume, notional_usd, leverage, entry_price, pnl, pnl_known, total_pnl, "
                    "duration_sec, balance_after, position_id, trade_count, config_name, "
                    "session_id, user_id, account_idx, account_name, recorded_at, "
                    "commission, pnl_gross, pnl_proj, test_account) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    rows,
                )
                conn.commit()
                return conn.total_changes - before
            finally:
                conn.close()
    except Exception as exc:
        log.warning("trades-db: запись %d сделок не удалась: %s", len(rows), exc)
        return 0


def _build_rows(recs: list[dict], host: str,
                session: Optional[dict]) -> list[tuple]:
    rows: list[tuple] = []
    now = time.time()
    sid = session.get("_id") if session else None
    uid = session.get("user_id") if session else None
    aidx = session.get("account_idx") if session else None
    aname = session.get("account_name") if session else None
    # Тестовая торговля: сессия помечена is_test → сделки кладём под type='test'
    # (чтобы не смешивались со статистикой alta/warmup), считаем проекцию по
    # МАКС-объёму токена и комиссию. Скрипт ради этого менять не нужно.
    is_test = bool(session.get("is_test")) if session else False
    pos_max = float(session.get("position_max_usd") or 0) if session else 0.0
    taker = float(session.get("test_taker_fee") or 0) if session else 0.0
    test_acc = aname if is_test else None
    for r in recs:
        rid = str(r.get("id"))
        ts = r.get("ts")
        try:
            ts = float(ts) if ts is not None else now
        except (TypeError, ValueError):
            ts = now
        pnl = r.get("pnl")
        rtype = "test" if is_test else r.get("type")

        commission = pnl_gross = pnl_proj = None
        if is_test:
            notional = r.get("notional_usd")
            try:
                notional = float(notional) if notional is not None else 0.0
            except (TypeError, ValueError):
                notional = 0.0
            # PnL без учёта комиссии: realised от MEXC уже не включает торговую
            # комиссию, поэтому gross == pnl. Если в маркере есть commission —
            # уважаем её (gross = pnl + |commission|).
            rec_comm = r.get("commission")
            try:
                rec_comm = float(rec_comm) if rec_comm is not None else None
            except (TypeError, ValueError):
                rec_comm = None
            if rec_comm is not None:
                commission = abs(rec_comm)
            elif taker > 0 and notional > 0:
                commission = notional * taker * 2.0  # вход + выход
            if pnl is not None:
                pnl_gross = float(pnl)
                # Проекция: PnL линеен по объёму → масштабируем на pos_max.
                if pos_max > 0 and notional > 0:
                    pnl_proj = pnl_gross * (pos_max / notional)
                else:
                    pnl_proj = pnl_gross

        rows.append((
            f"{host}:{rid}", rid, host, ts,
            time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)),
            rtype, r.get("account"), r.get("symbol"), r.get("side"),
            r.get("status"), r.get("volume"), r.get("notional_usd"),
            r.get("leverage"), r.get("entry_price"),
            pnl, 1 if pnl is not None else 0,
            r.get("total_pnl"), r.get("duration_sec"), r.get("balance_after"),
            r.get("position_id"), r.get("trade_count"), r.get("config_name"),
            str(sid) if sid is not None else None, uid, aidx, aname, now,
            commission, pnl_gross, pnl_proj, test_acc,
        ))
    return rows


async def store_trades_from_log(text: str, *, host: str,
                                session: Optional[dict] = None) -> int:
    """Распарсить хвост лога и идемпотентно записать новые сделки в SQLite.
    Возвращает число РЕАЛЬНО добавленных сделок. Не блокирует event loop."""
    recs = parse_trade_recs(text)
    if not recs:
        return 0
    rows = _build_rows(recs, host, session)
    inserted = await asyncio.to_thread(_insert_rows_sync, rows)
    if inserted:
        log.info("trades-db: host=%s новых сделок=%d", host, inserted)
    return inserted


# Период фоновой чистки старых сделок (фикс. 3 часа). Сам порог хранения
# (в минутах) настраивается в админке: dao.get_trades_retention_min().
TRADES_CLEANUP_INTERVAL_SEC = 3 * 3600


def _purge_older_than_sync(cutoff_ts: float) -> int:
    """Удалить строки со временем закрытия старше cutoff_ts. Возвращает число
    удалённых. Никогда не бросает наружу."""
    try:
        if not os.path.exists(settings.trades_db_path):
            return 0
        with _write_lock:
            conn = _connect()
            try:
                cur = conn.execute("DELETE FROM trades WHERE ts < ?", (cutoff_ts,))
                deleted = cur.rowcount or 0
                conn.commit()
                return deleted
            finally:
                conn.close()
    except sqlite3.OperationalError as exc:
        # Таблицы ещё нет (ни одной сделки не записано) — это норма.
        if "no such table" in str(exc).lower():
            return 0
        log.warning("trades-db: чистка не удалась: %s", exc)
        return 0
    except Exception as exc:
        log.warning("trades-db: чистка не удалась: %s", exc)
        return 0


async def purge_old_trades(retention_min: int) -> int:
    """Удалить сделки старше retention_min минут. 0 = ничего не удалять."""
    if retention_min <= 0:
        return 0
    cutoff = time.time() - retention_min * 60
    deleted = await asyncio.to_thread(_purge_older_than_sync, cutoff)
    if deleted:
        log.info("trades-db: удалено старых сделок=%d (старше %d мин)",
                 deleted, retention_min)
    return deleted


async def trades_cleanup_loop() -> None:
    """Фоновый цикл: каждые 3 часа удаляет сделки старше порога из админки."""
    from ..db import dao
    while True:
        try:
            retention_min = await dao.get_trades_retention_min()
            await purge_old_trades(retention_min)
        except Exception as exc:
            log.warning("trades-db: cleanup loop tick failed: %s", exc)
        await asyncio.sleep(TRADES_CLEANUP_INTERVAL_SEC)


# ───────────────────────── Агрегаты для отчёта в админке ────────────────────
# Считаем по сделкам из SQLite. PnL/win-rate — только по строкам с известным
# PnL (pnl_known=1); объём/длительность — по всем. Тип ('alta'|'warmup'|'bitok'
# либо None=все) фильтрует все секции.
_TYPES = ("alta", "warmup", "bitok", "test")


def _summary_sync(cutoff_ts: float, trade_type: Optional[str],
                  top_n: int = 5) -> dict:
    where = []
    params: list[Any] = []
    if cutoff_ts > 0:
        where.append("ts >= ?")
        params.append(cutoff_ts)
    if trade_type in _TYPES:
        where.append("type = ?")
        params.append(trade_type)
    else:
        # Общий отчёт (тип не задан) — это статистика торговли пользователей.
        # Тестовые сделки (type='test') в неё не входят, у них свой экран.
        where.append("type <> 'test'")
    wsql = ("WHERE " + " AND ".join(where)) if where else ""

    out: dict[str, Any] = {"trades": 0, "empty": True}
    try:
        if not os.path.exists(settings.trades_db_path):
            return out
        with _write_lock:
            conn = _connect()
            try:
                cur = conn.cursor()

                row = cur.execute(
                    "SELECT count(*), "
                    "  COALESCE(SUM(pnl_known),0), "
                    "  COALESCE(SUM(CASE WHEN pnl_known THEN pnl ELSE 0 END),0), "
                    "  COALESCE(SUM(notional_usd),0), "
                    "  SUM(CASE WHEN pnl_known AND pnl>0 THEN 1 ELSE 0 END), "
                    "  SUM(CASE WHEN pnl_known AND pnl<=0 THEN 1 ELSE 0 END), "
                    "  AVG(CASE WHEN pnl_known THEN pnl END), "
                    "  AVG(notional_usd), AVG(duration_sec), "
                    "  MIN(ts), MAX(ts) "
                    f"FROM trades {wsql}", params).fetchone()

                total = int(row[0] or 0)
                if total == 0:
                    return out
                known = int(row[1] or 0)
                wins = int(row[4] or 0)
                out.update({
                    "empty": False,
                    "trades": total,
                    "known": known,
                    "pnl_total": float(row[2] or 0),
                    "volume_total": float(row[3] or 0),
                    "wins": wins,
                    "losses": int(row[5] or 0),
                    "avg_pnl": float(row[6]) if row[6] is not None else 0.0,
                    "avg_volume": float(row[7]) if row[7] is not None else 0.0,
                    "avg_duration": float(row[8]) if row[8] is not None else 0.0,
                    "win_rate": (wins / known * 100.0) if known else 0.0,
                    "min_ts": float(row[9]) if row[9] is not None else 0.0,
                    "max_ts": float(row[10]) if row[10] is not None else 0.0,
                })

                def _grouped(col: str, limit: Optional[int]) -> list[dict]:
                    q = (f"SELECT {col}, count(*), "
                         "COALESCE(SUM(CASE WHEN pnl_known THEN pnl ELSE 0 END),0), "
                         "AVG(CASE WHEN pnl_known THEN pnl END), "
                         "SUM(CASE WHEN pnl_known AND pnl>0 THEN 1 ELSE 0 END), "
                         "COALESCE(SUM(pnl_known),0), "
                         "COALESCE(SUM(notional_usd),0) "
                         f"FROM trades {wsql} GROUP BY {col} ORDER BY 3 DESC")
                    if limit:
                        q += f" LIMIT {int(limit)}"
                    res = []
                    for r in cur.execute(q, params).fetchall():
                        kn = int(r[5] or 0)
                        res.append({
                            "key": r[0], "trades": int(r[1] or 0),
                            "pnl": float(r[2] or 0),
                            "avg_pnl": float(r[3]) if r[3] is not None else 0.0,
                            "wins": int(r[4] or 0), "known": kn,
                            "win_rate": (int(r[4] or 0) / kn * 100.0) if kn else 0.0,
                            "volume": float(r[6] or 0),
                        })
                    return res

                out["by_token"] = _grouped("symbol", top_n)
                out["by_type"] = _grouped("type", None)
                out["by_side"] = _grouped("side", None)
                out["by_host"] = _grouped("host", None)
                out["top_accounts"] = _grouped("account", top_n)

                best = cur.execute(
                    "SELECT pnl, symbol FROM trades "
                    f"{wsql + (' AND ' if wsql else 'WHERE ')}pnl_known=1 "
                    "ORDER BY pnl DESC LIMIT 1", params).fetchone()
                worst = cur.execute(
                    "SELECT pnl, symbol FROM trades "
                    f"{wsql + (' AND ' if wsql else 'WHERE ')}pnl_known=1 "
                    "ORDER BY pnl ASC LIMIT 1", params).fetchone()
                out["best"] = {"pnl": float(best[0]), "symbol": best[1]} if best else None
                out["worst"] = {"pnl": float(worst[0]), "symbol": worst[1]} if worst else None
                return out
            finally:
                conn.close()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return out
        log.warning("trades-db: summary failed: %s", exc)
        return out
    except Exception as exc:
        log.warning("trades-db: summary failed: %s", exc)
        return out


async def summary(window_sec: int, trade_type: Optional[str] = None,
                  top_n: int = 5) -> dict:
    """Агрегаты по сделкам за окно window_sec (0 = за всё). Не блокирует loop."""
    cutoff = (time.time() - window_sec) if window_sec > 0 else 0.0
    return await asyncio.to_thread(_summary_sync, cutoff, trade_type, top_n)


def _top_tokens_sync(cutoff_ts: float, min_session_pnl: float,
                     limit: int) -> list[dict]:
    """Топ токенов по СРЕДНЕМУ доходу сессии за окно. Сначала суммируем PnL по
    каждой сессии (по token), отбрасываем сессии с доходом < min_session_pnl,
    затем усредняем оставшиеся по токену. Возвращает [{symbol, avg, sessions}]
    по убыванию среднего. Работает только по локальной истории сделок."""
    try:
        if not os.path.exists(settings.trades_db_path):
            return []
        with _write_lock:
            conn = _connect()
            try:
                rows = conn.execute(
                    "SELECT symbol, AVG(sp) AS avg_sp, COUNT(*) AS n FROM ("
                    "  SELECT symbol, "
                    "    SUM(CASE WHEN pnl_known THEN pnl ELSE 0 END) AS sp "
                    "  FROM trades WHERE ts >= ? AND type <> 'test' "
                    "  GROUP BY COALESCE(session_id, config_name, id), symbol"
                    ") AS s WHERE sp >= ? "
                    "GROUP BY symbol ORDER BY avg_sp DESC LIMIT ?",
                    (cutoff_ts, float(min_session_pnl), int(limit)),
                ).fetchall()
                return [{"symbol": r[0], "avg": float(r[1] or 0),
                         "sessions": int(r[2] or 0)} for r in rows]
            finally:
                conn.close()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("trades-db: top_tokens failed: %s", exc)
        return []
    except Exception as exc:
        log.warning("trades-db: top_tokens failed: %s", exc)
        return []


async def top_tokens_by_avg_session(window_sec: int,
                                    min_session_pnl: float = 50.0,
                                    limit: int = 3) -> list[dict]:
    """Топ токенов по среднему доходу сессии за окно (сессии с доходом меньше
    min_session_pnl не учитываем). Для пользовательской статистики."""
    cutoff = (time.time() - window_sec) if window_sec > 0 else 0.0
    return await asyncio.to_thread(_top_tokens_sync, cutoff,
                                   min_session_pnl, limit)


def _avg_per_trade_active_hour_sync(max_lookback_sec: float) -> dict[str, float]:
    """Средний профит ЗА СДЕЛКУ по токену за «последний активный час» — окно у
    КАЖДОГО токена своё: берём последнюю сделку этого токена и усредняем все его
    сделки за час до неё [last_ts-3600 .. last_ts]. Так затишье по одному токену
    не мешает другим. max_lookback_sec ограничивает, насколько старой может быть
    «последняя сделка» (по умолчанию сутки). Возвращает {symbol: avg_pnl}.
    Только по сделкам с известным PnL."""
    out: dict[str, float] = {}
    try:
        if not os.path.exists(settings.trades_db_path):
            return out
        floor_ts = time.time() - max_lookback_sec if max_lookback_sec > 0 else 0.0
        with _write_lock:
            conn = _connect()
            try:
                for r in conn.execute(
                    "SELECT symbol, AVG(pnl) FROM trades t "
                    "WHERE pnl_known=1 AND type <> 'test' AND ts >= ? "
                    "AND ts >= ("
                    "  SELECT MAX(ts) FROM trades t2 "
                    "  WHERE t2.symbol = t.symbol AND t2.pnl_known=1 "
                    "    AND t2.type <> 'test' AND t2.ts >= ?"
                    ") - 3600 "
                    "GROUP BY symbol",
                    (floor_ts, floor_ts),
                ).fetchall():
                    out[r[0]] = float(r[1] or 0.0)
                return out
            finally:
                conn.close()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return out
        log.warning("trades-db: avg_per_trade_active_hour failed: %s", exc)
        return out
    except Exception as exc:
        log.warning("trades-db: avg_per_trade_active_hour failed: %s", exc)
        return out


async def avg_pnl_per_trade_active_hour(max_lookback_sec: float = 86400.0) -> dict[str, float]:
    """Средний профит за сделку по токену за последний активный час (см.
    _avg_per_trade_active_hour_sync). max_lookback_sec ограничивает, насколько
    далеко в прошлое искать активный час (по умолчанию сутки)."""
    return await asyncio.to_thread(_avg_per_trade_active_hour_sync, max_lookback_sec)


def _session_trade_pnl_sync(cutoff_ts: float) -> list[tuple]:
    """Суммы PnL СДЕЛОК за окно, сгруппированные по (session_id, symbol). Только
    арбитражные сделки (type='alta') — БЕЗ FLIP-прогрева (type='warmup', торгует
    BTC/ETH и не относится к токену сессии) и без тестовых. Сделки без session_id
    отбрасываем. Возвращает [(session_id, symbol, pnl_sum)] — нормальность сессии
    проверяется выше по Mongo."""
    try:
        if not os.path.exists(settings.trades_db_path):
            return []
        with _write_lock:
            conn = _connect()
            try:
                rows = conn.execute(
                    "SELECT session_id, symbol, "
                    "  SUM(CASE WHEN pnl_known THEN pnl ELSE 0 END) AS pnl_sum "
                    "FROM trades "
                    "WHERE ts >= ? AND type = 'alta' "
                    "  AND session_id IS NOT NULL AND session_id <> '' "
                    "GROUP BY session_id, symbol",
                    (cutoff_ts,),
                ).fetchall()
                return [(r[0], r[1], float(r[2] or 0.0)) for r in rows]
            finally:
                conn.close()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("trades-db: session_trade_pnl failed: %s", exc)
        return []
    except Exception as exc:
        log.warning("trades-db: session_trade_pnl failed: %s", exc)
        return []


async def session_trade_pnl_last_hour(window_sec: float = 3600.0) -> list[tuple]:
    """PnL сделок за окно по (session_id, symbol). Для сводки «средняя за час»:
    сумму делим на число НОРМАЛЬНЫХ сессий (проверка статуса — в dao по Mongo)."""
    cutoff = (time.time() - window_sec) if window_sec > 0 else 0.0
    return await asyncio.to_thread(_session_trade_pnl_sync, cutoff)


# ── Тестовая торговля: разбивка по аккаунтам и токенам ────────────────────
def _test_breakdown_sync(cutoff_ts: float) -> dict:
    """Агрегаты по сделкам type='test' за окно: разбивка по тест-аккаунтам и по
    токенам. На каждую группу — факт (pnl), проекция по макс-объёму (pnl_proj),
    комиссия, число сделок/побед, средние и границы окна (first/last ts, чтобы
    бот мог посчитать $/час по реальному времени торговли). Возвращает
    {by_account: {...}, by_token: {...}, totals: {...}}."""
    out: dict[str, Any] = {"by_account": {}, "by_token": {}, "totals": {}}
    try:
        if not os.path.exists(settings.trades_db_path):
            return out
        with _write_lock:
            conn = _connect()
            try:
                cur = conn.cursor()

                cols = (
                    "count(*), "
                    "COALESCE(SUM(pnl_known),0), "
                    "COALESCE(SUM(CASE WHEN pnl_known THEN pnl ELSE 0 END),0), "
                    "COALESCE(SUM(pnl_proj),0), "
                    "COALESCE(SUM(commission),0), "
                    "SUM(CASE WHEN pnl_known AND pnl>0 THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN pnl_known AND pnl<=0 THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(notional_usd),0), "
                    "AVG(duration_sec), MIN(ts), MAX(ts)"
                )
                base_where = "WHERE type='test'"
                params: list[Any] = []
                if cutoff_ts > 0:
                    base_where += " AND ts >= ?"
                    params.append(cutoff_ts)

                def _row_to_stat(r: tuple, key: Any) -> dict:
                    known = int(r[1] or 0)
                    wins = int(r[5] or 0)
                    return {
                        "key": key,
                        "trades": int(r[0] or 0),
                        "known": known,
                        "pnl": float(r[2] or 0),
                        "pnl_proj": float(r[3] or 0),
                        "commission": float(r[4] or 0),
                        "wins": wins,
                        "losses": int(r[6] or 0),
                        "volume": float(r[7] or 0),
                        "avg_duration": float(r[8]) if r[8] is not None else 0.0,
                        "avg_pnl": (float(r[2] or 0) / known) if known else 0.0,
                        "win_rate": (wins / known * 100.0) if known else 0.0,
                        "first_ts": float(r[9]) if r[9] is not None else 0.0,
                        "last_ts": float(r[10]) if r[10] is not None else 0.0,
                    }

                trow = cur.execute(f"SELECT {cols} FROM trades {base_where}",
                                   params).fetchone()
                out["totals"] = _row_to_stat(trow, None)
                if int(trow[0] or 0) == 0:
                    return out

                for grp, dst in (("test_account", "by_account"), ("symbol", "by_token")):
                    q = (f"SELECT {grp}, {cols} FROM trades {base_where} "
                         f"GROUP BY {grp} ORDER BY 4 DESC")
                    res = {}
                    for r in cur.execute(q, params).fetchall():
                        key = r[0]
                        if key is None:
                            continue
                        res[key] = _row_to_stat(r[1:], key)
                    out[dst] = res
                return out
            finally:
                conn.close()
    except sqlite3.OperationalError as exc:
        if "no such" in str(exc).lower():
            return out
        log.warning("trades-db: test_breakdown failed: %s", exc)
        return out
    except Exception as exc:
        log.warning("trades-db: test_breakdown failed: %s", exc)
        return out


async def test_breakdown(window_sec: int) -> dict:
    """Разбивка тест-торговли по аккаунтам/токенам за окно (0 = всё время).
    Не блокирует event loop. См. _test_breakdown_sync."""
    cutoff = (time.time() - window_sec) if window_sec > 0 else 0.0
    return await asyncio.to_thread(_test_breakdown_sync, cutoff)
