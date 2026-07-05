from __future__ import annotations

import asyncio
import html
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from aiogram import Bot

from ..config import settings
from ..db import dao
from ..i18n import t
from .. import keyboards as kb
from . import ssh
from . import sheets
from .config_builder import build_config, to_json

log = logging.getLogger(__name__)

_RE_BALANCE = re.compile(
    r"(?P<name>\S+)\s+BALANCE IS\s+\$?(?P<bal>[0-9]+(?:\.[0-9]+)?)\$?",
    re.IGNORECASE,
)

_RE_PNL_TOTAL = re.compile(r"итого:\s*([+-]?\d+(?:\.\d+)?)\s*USDT", re.IGNORECASE)

_RE_TRADES_COUNT = re.compile(r"сделок:\s*(\d+)", re.IGNORECASE)

_RE_OPEN_MARKER = re.compile(r"Баланс после открытия")

_RE_CLOSE_MARKER = re.compile(r"Баланс:\s*\$")

_RE_RISK = re.compile(
    r"Position opening is unavailable until risk control"
    r"|Position opening is currently unavailable for your account"
    r"|no longer allowed to open Futures positions"
    r"|platform'?s risk review"
    r"|submit information for risk control removal",
    re.IGNORECASE,
)
_RE_LEVERAGE = re.compile(r"Leverage multiplier must be within", re.IGNORECASE)
_RE_FEE = re.compile(r"MEXC FEE DETECTED", re.IGNORECASE)
_RE_TOKEN_EXPIRED = re.compile(r"ACCOUNT_TOKEN_EXPIRED", re.IGNORECASE)

_RE_FEE_VALUES = re.compile(
    r"MEXC FEE DETECTED\s+\S+\s+taker=([0-9.eE+-]+)\s+maker=([0-9.eE+-]+)",
    re.IGNORECASE,
)
_RE_TARGET = re.compile(
    r"TARGET_BALANCE_REACHED\s+balance=([0-9.]+)\s+target=([0-9.]+)",
    re.IGNORECASE,
)

_RE_TARGET_VISUAL = re.compile(
    r"TARGET\s+BALANCE\s+REACHED:?\s*\$?([0-9.]+)\s*>=\s*\$?([0-9.]+)",
    re.IGNORECASE,
)

_RE_KILL_SWITCH = re.compile(r"KILL_SWITCH\s+total_pnl=", re.IGNORECASE)
_RE_KILL_SWITCH_RU = re.compile(r"══\s*KILL\s+SWITCH\s*:", re.IGNORECASE)

_RE_ACCOUNT_THROTTLED = re.compile(
    r"ACCOUNT_THROTTLED\s+streak=|══\s*ACCOUNT\s+THROTTLED\s*:",
    re.IGNORECASE,
)

_RE_ACCOUNT_THROTTLED_FATAL = re.compile(
    r"ACCOUNT_THROTTLED_FATAL|══\s*ACCOUNT\s+THROTTLED\s*\(FATAL\)",
    re.IGNORECASE,
)

_RE_FIRE_THROTTLED = re.compile(
    r"Ордер отклонён.*Requests are too frequent",
    re.IGNORECASE,
)

_RE_POS_FREQ_LIMITED = re.compile(
    r"ACCOUNT_POS_FREQ_LIMITED|══\s*ACCOUNT\s+POS-FREQ\s+LIMITED",
    re.IGNORECASE,
)

# Сигнал alta об удачном открытии после серии POS-FREQ фейлов — бот снимает вилку.
_RE_POS_FREQ_RECOVERED = re.compile(r"POS_FREQ_RECOVERED", re.IGNORECASE)

_RE_SCRIPT_EXIT = re.compile(
    r"Завершаем работу, закрываем позиции|"
    r"Остановка\.\.\.|"
    r"Итого:\s*сделок\s+\d+\s*\|\s*P&L",
    re.IGNORECASE,
)

# Признаки того, что скрипт ЖИВ (стартовые/торговые строки). Если такая строка
# идёт ПОСЛЕ маркера завершения — значит маркер «протёк» в лог от предыдущего,
# умирающего при рестарте инстанса (оба пишут в один session_<sid>.log), и
# финализировать сессию нельзя — скрипт работает.
_RE_SCRIPT_ALIVE = re.compile(
    r"Готово\. Жду сигнал|"
    r"Подключаемся к биржам|"
    r"Проверяем сессию MEXC|"
    r"Размер контракта|"
    r"плечо .* установлено|"
    r"Спайк|"
    r"bid\s+[\d.]+\s+ask|"
    r"Websocket connected|"
    r"Private WS|"
    r"FLIP-прогрев|"
    r"ACCOUNT_POS_FREQ|POS-FREQ LIMITED",
    re.IGNORECASE,
)


def _script_has_exited(text: str) -> bool:
    """True, только если маркер завершения скрипта — реальный конец прогона.

    Защита от гонки лог-файла при рестарте: старый умирающий инстанс может
    допечатать свой `Завершаем работу...` / `Итого: сделок N | P&L` в уже
    обрезанный лог нового инстанса. Тогда маркер выхода оказывается ВЫШЕ свежих
    стартовых/торговых строк — значит скрипт жив, выход игнорируем."""
    lines = text.splitlines()
    last_exit = -1
    for i, line in enumerate(lines):
        if _RE_SCRIPT_EXIT.search(line):
            last_exit = i
    if last_exit < 0:
        return False
    return not any(_RE_SCRIPT_ALIVE.search(ln) for ln in lines[last_exit + 1:])

# Маркер причины, который бот дописывает в лог скрипта перед kill (ssh.write_kill_marker).
# По нему финализация подставляет конкретную причину вместо общего «script exited».
_RE_KILL_REASON = re.compile(r"══\s*KILL by bot:\s*(.+?)\s*══", re.IGNORECASE)


def _last_kill_reason(text: str) -> str:
    """Последняя причина остановки из маркеров `KILL by bot` в хвосте лога."""
    reason = ""
    for line in text.splitlines():
        m = _RE_KILL_REASON.search(line)
        if m:
            reason = m.group(1).strip()
    return reason

_RE_BALANCE_INSUFFICIENT = re.compile(
    r"BALANCE_INSUFFICIENT\s+need=([0-9.]+)\s+have=([0-9.]+)\s+short=([0-9.]+)\s+recommend=([0-9.]+)",
    re.IGNORECASE,
)

_RE_BALANCE_INSUFFICIENT_LINE = re.compile(
    r"BALANCE_INSUFFICIENT\s+need=",
    re.IGNORECASE,
)

DEAD_LOG_SEC = 60                
WITHDRAW_TOLERANCE_USD = 25.0    
MISMATCH_SUSTAIN_SEC = 60        
FIRE_THROTTLE_TRIGGER = 3        
BALANCE_INSUFFICIENT_LIMIT = 10  
BALANCE_INSUFFICIENT_SEEN_MAX = 50

_servers_state: dict[str, dict] = {}

# Хосты, на которых прямо сейчас крутится detached-цикл планового ребута
# (_reboot_cycle). Пока хост здесь — scheduler_loop его не сканирует и не отдаёт
# ему queued-сессии, и не запускает второй цикл ребута.
_reboot_inflight: set[str] = set()

# Разброс планового ребута между серверами (сек): к интервалу добавляем
# random.uniform(0, REBOOT_JITTER_SEC), чтобы серверы не вставали на паузу разом.
REBOOT_JITTER_SEC = 600
# Сколько ждём подъёма сервера после ребута, прежде чем считать это реальным сбоем.
REBOOT_MAX_WAIT_SEC = 300

def _new_state() -> dict:
    return {
        "session_id": None,
        "log_path": "",
        "remote_config": "",
        "pid": 0,
        "last_log_mtime": 0.0,
        "last_log_seen": 0.0,
        # Плановый ребут: когда хост ребутится в следующий раз и фаза цикла.
        "next_reboot_at": 0.0,
        "reboot_phase": None,      # None | "rebooting"
    }


def _schedule_next_reboot(interval_min: int) -> float:
    """Момент следующего планового ребута: now + интервал + джиттер."""
    return time.time() + interval_min * 60 + random.uniform(0, REBOOT_JITTER_SEC)

def _pos_freq_events(text: str) -> list[tuple[str, int]]:
    """Хиты лимита частоты открытия из хвоста лога: (id, streak).
    id = ts маркера (alta шлёт уникальный ts на каждый хит; если нет — сама
    строка) — дедуп по нему отличает новый хит от перечитки старой строки.
    streak = всего лимитов на текущей задержке (alta сбрасывает только при
    смене задержки), по нему бот решает про стоп (3 в целом на новой задержке)."""
    events: list[tuple[str, int]] = []
    for line in text.splitlines():
        if not _RE_POS_FREQ_LIMITED.search(line):
            continue
        m_ts = re.search(r"\bts=(\d+)", line)
        m_streak = re.search(r"\bstreak=(\d+)", line)
        ev_id = m_ts.group(1) if m_ts else line.strip()
        streak = int(m_streak.group(1)) if m_streak else 1
        events.append((ev_id, streak))
    return events


def _pos_freq_recovered_ids(text: str) -> list[str]:
    """ts-идентификаторы маркеров POS_FREQ_RECOVERED из хвоста лога (для дедупа)."""
    ids: list[str] = []
    for line in text.splitlines():
        if not _RE_POS_FREQ_RECOVERED.search(line):
            continue
        m_ts = re.search(r"\bts=(\d+)", line)
        ids.append(("rec:" + m_ts.group(1)) if m_ts else "rec:" + line.strip())
    return ids

def _balance_insufficient_events(text: str) -> list[tuple[str, float, float, float, float]]:
    events: list[tuple[str, float, float, float, float]] = []
    for line in text.splitlines():
        if not _RE_BALANCE_INSUFFICIENT_LINE.search(line):
            continue
        m = _RE_BALANCE_INSUFFICIENT.search(line)
        try:
            need = float(m.group(1)) if m else 0.0
            have = float(m.group(2)) if m else 0.0
            short = float(m.group(3)) if m else 0.0
            recommend = float(m.group(4)) if m else 0.0
        except ValueError:
            need = have = short = recommend = 0.0
        events.append((line.strip(), need, have, short, recommend))
    return events

async def _notify(bot: Bot, user_id: int, text: str) -> None:
    user = await dao.get_user(user_id)
    if not user or not user.get("notifications", True):
        return
    try:
        await bot.send_message(user_id, text, reply_markup=kb.kb_dismiss())
    except Exception as exc:
        log.warning("notify user %s failed: %s | text=%r", user_id, exc, text[:200])

async def _broadcast_finished_to_all(bot: Bot, text: str,
                                      exclude_user_id: int) -> None:
    from .. import db as dbmod
    try:
        recipients = [u async for u in dbmod.get_db().users.find(
            {"status": "approved",
             "notify_finished_others": {"$ne": False},
             "blocked_bot": {"$ne": True}},
            {"user_id": 1},
        )]
    except Exception as exc:
        log.warning("broadcast finished: recipients fetch failed: %s", exc)
        return

    from aiogram.exceptions import (TelegramRetryAfter, TelegramForbiddenError,
                                     TelegramBadRequest, TelegramAPIError)
    sent = 0
    blocked = 0
    failed = 0
    for u in recipients:
        uid = int(u["user_id"])
        if uid == int(exclude_user_id):
            continue
        try:
            await bot.send_message(uid, text,
                                    reply_markup=kb.kb_finished_broadcast())
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 0.5)
            try:
                await bot.send_message(uid, text,
                                        reply_markup=kb.kb_finished_broadcast())
                sent += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            blocked += 1
            try:
                await dbmod.get_db().users.update_one(
                    {"user_id": uid}, {"$set": {"blocked_bot": True}}
                )
            except Exception:
                pass
        except (TelegramBadRequest, TelegramAPIError):
            failed += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.04)  
    log.info("broadcast finished: sent=%d blocked=%d failed=%d",
             sent, blocked, failed)

async def _report_admins(bot: Bot, text: str) -> None:
    if not settings.trading_results_chat_id:
        return
    try:
        await bot.send_message(settings.trading_results_chat_id, text)
    except Exception as exc:
        log.warning("notify admins failed: %s | text=%r", exc, text[:200])

async def _broadcast_digest_to_all(bot: Bot, text: str) -> tuple[int, int, int]:
    from .. import db as dbmod
    try:
        recipients = [u async for u in dbmod.get_db().users.find(
            {"status": "approved",
             "notify_finished_others": {"$ne": False},
             "blocked_bot": {"$ne": True}},
            {"user_id": 1},
        )]
    except Exception as exc:
        log.warning("daily digest: recipients fetch failed: %s", exc)
        return (0, 0, 0)
    from aiogram.exceptions import (TelegramRetryAfter, TelegramForbiddenError,
                                     TelegramBadRequest, TelegramAPIError)
    sent = blocked = failed = 0
    for u in recipients:
        uid = int(u["user_id"])
        try:
            await bot.send_message(uid, text, reply_markup=kb.kb_finished_broadcast())
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 0.5)
            try:
                await bot.send_message(uid, text, reply_markup=kb.kb_finished_broadcast())
                sent += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            blocked += 1
            try:
                await dbmod.get_db().users.update_one(
                    {"user_id": uid}, {"$set": {"blocked_bot": True}})
            except Exception:
                pass
        except (TelegramBadRequest, TelegramAPIError):
            failed += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.04)
    log.info("daily digest: sent=%d blocked=%d failed=%d", sent, blocked, failed)
    return (sent, blocked, failed)

async def _send_admin_user_digest(bot: Bot, rows: list[dict]) -> None:
    """Дайджест админам: кто на сколько наторговал за последние 24ч (юзер + PNL)."""
    import html as _html
    by_user: dict[int, float] = {}
    for s in rows:
        uid = s.get("user_id")
        if uid is None:
            continue
        pnl = float(s.get("pnl_accumulated") or 0) + float(s.get("last_pnl_total") or 0)
        by_user[int(uid)] = by_user.get(int(uid), 0.0) + pnl
    date_str = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    if not by_user:
        await _report_admins(bot, f"👥 <b>Заработок юзеров за 24ч ({date_str})</b>\n\nНет сделок.")
        return
    lines = [f"👥 <b>Заработок юзеров за 24ч ({date_str})</b>", ""]
    for uid, pnl in sorted(by_user.items(), key=lambda kv: kv[1], reverse=True):
        u = await dao.get_user(uid)
        nick = (u or {}).get("username") or ""
        label = f"@{nick}" if nick else f"id {uid}"
        sign = "+" if pnl >= 0 else "−"
        lines.append(f"{_html.escape(label)} — {sign}${abs(pnl):.2f}")
    lines.append("")
    lines.append(f"💰 Итого: {'+' if sum(by_user.values()) >= 0 else '−'}"
                 f"${abs(sum(by_user.values())):.2f}  ·  👥 {len(by_user)}")
    await _report_admins(bot, "\n".join(lines))

async def _send_daily_digest(bot: Bot) -> None:
    from .. import db as dbmod
    now = time.time()
    since = now - 86400
    try:
        cursor = dbmod.get_db().sessions.find({
            "status": {"$in": ["finished", "stopped", "risk", "blocked"]},
            "finished_at": {"$gte": since},
        })
        rows = [s async for s in cursor]
    except Exception as exc:
        log.warning("daily digest: stats query failed: %s", exc)
        return

    n_sessions = len(rows)
    users = {s.get("user_id") for s in rows if s.get("user_id") is not None}
    n_users = len(users)
    total_pnl = sum(
        float(s.get("pnl_accumulated") or 0) + float(s.get("last_pnl_total") or 0)
        for s in rows
    )

    # Отдельный дайджест админам: кто на сколько наторговал за 24 часа (юзер + PNL).
    # Шлём всегда, независимо от порога пользовательской рассылки.
    try:
        await _send_admin_user_digest(bot, rows)
    except Exception as exc:
        log.warning("admin user digest failed: %s", exc)

    try:
        threshold = await dao.get_daily_digest_min_profit()
    except Exception:
        threshold = 0.0
    if total_pnl <= threshold:
        log.info("daily digest: skipped (pnl=%.2f <= threshold=%.2f)", total_pnl, threshold)
        return

    date_str = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    pnl_str = f"{total_pnl:,.2f}".replace(",", " ")  
    text = (
        f"🎁 <b>Результаты {date_str}</b>\n\n"
        f"🚀 Сессий: <b>{n_sessions}</b>\n"
        f"👥 Человек: <b>{n_users}</b>\n"
        f"💰 PNL: <b>+${pnl_str}</b> 🔥"
    )
    sent, blocked, failed = await _broadcast_digest_to_all(bot, text)
    await _report_admins(
        bot,
        f"✅ Дайджест за {date_str} отправлен всем\n\n"
        f"📤 Доставлено: {sent}\n"
        f"🚫 Заблокировали бота: {blocked}\n"
        f"⚠️ Ошибок: {failed}\n"
        f"💰 PNL за сутки: +${pnl_str}"
    )

async def profit_snapshot_loop(bot: Bot | None = None) -> None:
    """Каждые 5 минут пишем снимок накопленного PNL — для реального профита за
    окно (3ч/24ч). Первый снимок сразу при старте, чтобы база начала копиться."""
    while True:
        try:
            await dao.record_profit_snapshot()
        except Exception as exc:
            log.warning("profit snapshot tick failed: %s", exc)
        await asyncio.sleep(300)

async def test_alert_loop(bot: Bot) -> None:
    """Каждые 5 минут: если у тест-аккаунта проекция дохода ($/час по max-объёму)
    за последний час превысила порог (dao.get_test_hourly_alert) — DM всем
    админам. Антиспам: не чаще одного алерта на аккаунт в час."""
    from . import trades as trades_svc
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    while True:
        await asyncio.sleep(300)
        try:
            threshold = await dao.get_test_hourly_alert()
            if threshold <= 0:
                continue
            bd = await trades_svc.test_breakdown(3600)
            by_acc = bd.get("by_account") or {}
            if not by_acc:
                continue
            active = await dao.test_active_seconds(3600)
            accounts = {a.get("name"): a for a in await dao.list_test_accounts()}
            now = time.time()
            for name, st in by_acc.items():
                secs = active.get(name, 0.0)
                if secs < 60 or not st.get("trades"):
                    continue
                proj_ph = st["pnl_proj"] / (secs / 3600.0)
                if proj_ph <= threshold:
                    continue
                acc = accounts.get(name)
                if not acc:
                    continue
                last = float(acc.get("last_alert_at") or 0)
                if now - last < 3600:  # антиспам
                    continue
                fact_ph = st["pnl"] / (secs / 3600.0)
                ratio = proj_ph / threshold if threshold > 0 else 0
                fs = "+" if st["pnl"] >= 0 else "-"
                ps = "+" if st["pnl_proj"] >= 0 else "-"
                text = (
                    "🔔 <b>Тест: высокая доходность!</b>\n\n"
                    f"Аккаунт: <b>{html.escape(str(name))}</b>\n"
                    f"Токен: <b>{html.escape(str(acc.get('symbol_mexc') or '—'))}</b> "
                    f"· ×{int(acc.get('leverage') or 0)}\n\n"
                    "За последний час:\n"
                    f"  Факт: {fs}${abs(st['pnl']):.2f} · {fs}${abs(fact_ph):.2f}/ч\n"
                    f"  Проекция: <b>{ps}${abs(st['pnl_proj']):.2f}</b> · "
                    f"<b>{ps}${abs(proj_ph):.2f}/ч</b>\n"
                    f"  Сделок: <b>{st['trades']}</b> · win-rate {st['win_rate']:.0f}%\n\n"
                    f"<i>Порог: ${threshold:.0f}/ч · превышен в {ratio:.1f}×</i>"
                )
                kb_alert = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="📈 Открыть аккаунт",
                                         callback_data=f"adm_test_acc:{int(acc['idx'])}"),
                ]])
                for admin_id in settings.admin_ids:
                    try:
                        await bot.send_message(admin_id, text, parse_mode="HTML",
                                               reply_markup=kb_alert,
                                               disable_web_page_preview=True)
                    except Exception as exc:
                        log.warning("test alert to %s failed: %s", admin_id, exc)
                await dao.update_test_account(int(acc["idx"]), last_alert_at=now)
        except Exception as exc:
            log.warning("test alert loop tick failed: %s", exc)


async def daily_digest_loop(bot: Bot) -> None:
    while True:
        now = datetime.now(timezone.utc)
        target = now.replace(hour=20, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        await asyncio.sleep(max(1.0, (target - now).total_seconds()))
        try:
            await _send_daily_digest(bot)
        except Exception as exc:
            log.warning("daily digest loop tick failed: %s", exc)

async def _fetch_log_tail_block(srv: dict | None, log_path: str | None,
                                lines: int = 40, max_chars: int = 3000) -> str:
    if not srv or not log_path:
        return ""
    try:
        raw = await ssh.tail_log(srv, log_path, lines=lines, max_chars=max_chars)
    except Exception as exc:
        log.warning("tail_log(%s, %s) failed: %s", srv.get("host"), log_path, exc)
        return ""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if len(raw) > max_chars:
        raw = raw[-max_chars:]
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw
    return f"\n\n<b>Последние логи:</b>\n<pre>{html.escape(raw)}</pre>"

def _human_duration(sec: int) -> str:
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec} сек"
    if sec < 3600:
        return f"{sec // 60} мин"
    h, rem = divmod(sec, 3600)
    m = rem // 60
    return f"{h}ч {m}мин"

async def _server_number(host: str) -> int:
    if not host:
        return 0
    servers = await dao.list_servers(enabled_only=False)
    servers.sort(key=lambda s: (s.get("created_at") or 0, s.get("host") or ""))
    for i, s in enumerate(servers, 1):
        if s.get("host") == host:
            return i
    return 0

def _user_label(user: dict | None, user_id: int) -> str:
    user = user or {}
    username = user.get("username") or ""
    full_name = user.get("full_name") or ""
    if username:
        return f"@{username} ({user_id})"
    if full_name:
        return f"{full_name} ({user_id})"
    return str(user_id)

_RE_FINAL_BALANCE = re.compile(
    r"FINAL BALANCE IS\s+\$?(?P<bal>[0-9]+(?:\.[0-9]+)?)\$?",
    re.IGNORECASE,
)

async def _graceful_kill_and_read_final_balance(session: dict,
                                                reason: str = "") -> Optional[float]:
    host = session.get("server_host") or ""
    if not host:
        return None
    log_path = session.get("remote_log") or ""
    try:
        servers = await dao.list_servers(enabled_only=False)
        srv = next((s for s in servers if s["host"] == host), None)
        if not srv:
            return None
        pid = int(session.get("pid") or 0)
        if pid > 0:
            try:
                await ssh.stop_process(srv, pid, reason=reason, log_path=log_path)
            except Exception as exc:
                log.warning("graceful kill: stop_process(%s, pid=%s) failed: %s",
                            host, pid, exc)
        try:
            await ssh.kill_all_scripts(srv)
        except Exception as exc:
            log.warning("graceful kill: kill_all_scripts(%s) failed: %s", host, exc)
        log_path = session.get("remote_log") or ""
        if not log_path:
            return None
        try:
            tail = await ssh.tail_log(srv, log_path, lines=200)
        except Exception as exc:
            log.warning("graceful kill: tail_log failed on %s: %s", host, exc)
            return None
        # Сохраняем хвост лога в сессию, чтобы смотреть его из «Архива» после
        # остановки процесса (SSH к завершённой сессии уже не нужен).
        try:
            await dao.update_session(session["_id"],
                                     archived_runtime_log=(tail or "")[-6000:],
                                     archived_log_at=time.time())
        except Exception as exc:
            log.warning("archive alt log persist failed for %s: %s",
                        session.get("_id"), exc)
        last_val: Optional[float] = None
        for line in tail.splitlines():
            m = _RE_FINAL_BALANCE.search(line)
            if m:
                try:
                    last_val = float(m.group("bal"))
                except ValueError:
                    pass
        return last_val
    except Exception as exc:
        log.exception("graceful kill failed for session %s: %s",
                      session.get("_id"), exc)
        return None

async def _alert_test_stopped(bot: Bot, session: dict, status: str,
                              final_balance: float, reason: str,
                              dur_sec: int) -> None:
    """Тест-прокрут остановился — DM всем админам: почему и что по статистике.

    Тест-сессии не относятся к заработку юзеров, поэтому групповой отчёт
    (_report_admins) для них не шлём. Но админам важно знать, что прокрут встал,
    особенно при технической просадке (упавший скрипт), — поэтому шлём в ЛС с
    причиной и агрегатами по сделкам этой сессии."""
    from . import trades as trades_svc
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    name = session.get("account_name", "") or "—"
    symbol = session.get("symbol_mexc", "") or "—"
    lev = int(session.get("leverage") or 0)
    start_bal = float(session.get("start_balance") or 0)
    reason_l = (reason or "").lower()

    # Классификация остановки для заголовка.
    if "by admin" in reason_l:
        header = "⏸ <b>Тест-прокрут остановлен админом</b>"
        is_manual = True
    elif "script dead" in reason_l or "script exited" in reason_l:
        header = "❗️ <b>Тест-прокрут УПАЛ (технический сбой)</b>"
        is_manual = False
    else:
        header = "🛑 <b>Тест-прокрут остановлен</b>"
        is_manual = False

    # Статистика по этой сессии: берём окно от первого старта (одна сессия на
    # тест-аккаунт в моменте, поэтому by_account[name] = сделки этого прокрута).
    stat_block = "  Сделок не было."
    try:
        window = max(60, dur_sec + 120)
        bd = await trades_svc.test_breakdown(window)
        st = (bd.get("by_account") or {}).get(name)
        if st and st.get("trades"):
            hrs = (dur_sec / 3600.0) if dur_sec > 0 else 0.0
            pnl = float(st.get("pnl") or 0)
            proj = float(st.get("pnl_proj") or 0)
            comm = float(st.get("commission") or 0)
            vol = float(st.get("volume") or 0)
            fact_ph = (pnl / hrs) if hrs > 0 else 0.0
            proj_ph = (proj / hrs) if hrs > 0 else 0.0
            fs = "+" if pnl >= 0 else "-"
            ps = "+" if proj >= 0 else "-"
            stat_block = (
                f"  Факт: {fs}${abs(pnl):.2f} · {fs}${abs(fact_ph):.2f}/ч\n"
                f"  Проекция: <b>{ps}${abs(proj):.2f}</b> · "
                f"<b>{ps}${abs(proj_ph):.2f}/ч</b>\n"
                f"  Сделок: <b>{int(st['trades'])}</b> · "
                f"win-rate {float(st.get('win_rate') or 0):.0f}%\n"
                f"  Объём: ${vol:.2f} · комиссия ${comm:.2f}"
            )
    except Exception as exc:
        log.warning("test stop alert: breakdown failed for %s: %s", name, exc)

    server_host = session.get("server_host") or "—"
    dur_h = _human_duration(dur_sec)

    # Хвост лога — только при не-ручной остановке (при сбое важно увидеть почему).
    log_tail = ""
    if not is_manual:
        try:
            host = session.get("server_host") or ""
            log_path = session.get("remote_log") or ""
            if host and log_path:
                servers = await dao.list_servers(enabled_only=False)
                srv = next((s for s in servers if s["host"] == host), None)
                log_tail = await _fetch_log_tail_block(srv, log_path)
        except Exception as exc:
            log.warning("test stop alert: log tail failed: %s", exc)

    text = (
        f"{header}\n\n"
        f"Аккаунт: <b>{html.escape(str(name))}</b>\n"
        f"Токен: <b>{html.escape(str(symbol))}</b> · ×{lev}\n"
        f"Сервер: <code>{html.escape(str(server_host))}</code>\n"
        f"Сессия: <code>{session['_id']}</code>\n\n"
        f"Причина: {html.escape(reason or status)}\n\n"
        f"За сессию ({dur_h}):\n"
        f"{stat_block}\n"
        f"  Старт-баланс: ${start_bal:.2f} · финал ${float(final_balance):.2f}"
        f"{log_tail}"
    )

    kb_alert = None
    try:
        kb_alert = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📈 Открыть аккаунт",
                                 callback_data=f"adm_test_acc:{int(session['account_idx'])}"),
        ]])
    except Exception:
        pass

    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text, reply_markup=kb_alert,
                                   disable_web_page_preview=True)
        except Exception as exc:
            log.warning("test stop alert to %s failed: %s", admin_id, exc)


async def finish_session(bot: Bot, session: dict, status: str,
                         final_balance: float, reason: str = "",
                         log_tail: str = "",
                         suppress_user_notify: bool = False) -> None:
    sid = session["_id"]
    user_id = session["user_id"]

    # Идемпотентность: финализация (возврат залога, комиссия, реф-начисление,
    # статистика) должна примениться РОВНО один раз. Атомарно столбим сессию;
    # повторный вызов (двойной стоп / гонка с планировщиком) выходит сразу,
    # иначе adjust_deposit задвоит возврат и deposit_frozen уйдёт в минус.
    if not await dao.claim_session_finalize(sid):
        log.warning("finish_session %s: повторная финализация — пропускаю "
                    "(залог/возврат/комиссия уже применены)", sid)
        # Если предыдущая финализация упала между claim_session_finalize и
        # dao.finish_session — сессия «зависла» в status='trading', и стоп-кнопки
        # теперь возвращают «уже завершается». Здесь мы дожимаем ТОЛЬКО статус
        # (без депозита/рефа/шитов), чтобы админ и юзер увидели закрытие.
        try:
            fresh = await dao.get_session(sid)
        except Exception:
            fresh = None
        cur_status = ((fresh or session) or {}).get("status")
        if cur_status == "trading":
            await dao.finish_session(sid, status, float(final_balance), reason=reason)
            log.info("finish_session %s: залипший статус дожат %s→%s "
                     "(депозит/реф не трогаем — уже применены)",
                     sid, cur_status, status)
        return

    fresh_bal = await _graceful_kill_and_read_final_balance(session, reason=reason)
    if fresh_bal is not None and fresh_bal >= 0:
        log.info("finish_session %s: final_balance %.4f → %.4f (post-warmup-close)",
                 sid, final_balance, fresh_bal)
        final_balance = fresh_bal
        try:
            await dao.update_session(sid, current_balance=fresh_bal)
            session["current_balance"] = fresh_bal
        except Exception as exc:
            log.warning("update_session(current_balance) failed: %s", exc)

    # Тестовая торговля: сессия не относится к заработку пользователей —
    # пропускаем депозит/реферальные/бонусы/Sheets/уведомления. Просто гасим
    # скрипт, возвращаем тест-аккаунт в free и закрываем сессию.
    if session.get("is_test"):
        # Длительность прокрута — от первого старта скрипта, минус простой ребутов.
        test_dur_sec = max(0, int(time.time() - float(
            session.get("first_started_at") or session.get("started_at")
            or session.get("created_at") or time.time()
        ) - float(session.get("paused_total_sec") or 0)))
        try:
            await dao.update_account(user_id, session["account_idx"],
                                     status="free", balance=float(final_balance))
        except Exception as exc:
            log.warning("finish_session(test) account reset failed: %s", exc)
        await dao.finish_session(sid, status, final_balance, reason=reason)
        log.info("finish_session(test) %s закрыта: %s", sid, status)
        try:
            await _alert_test_stopped(bot, session, status, float(final_balance),
                                      reason, test_dur_sec)
        except Exception as exc:
            log.warning("finish_session(test) admin alert failed: %s", exc)
        return

    freeze = float(session.get("freeze_amount") or 0)
    start_balance = float(session.get("start_balance") or 0)
    pnl_acc = float(session.get("pnl_accumulated") or 0)
    last_pnl = float(session.get("last_pnl_total") or 0)
    profit = pnl_acc + last_pnl
    billable_profit = max(0.0, profit)

    user = await dao.get_user(user_id)

    referrer_uid_raw = (user or {}).get("referrer_user_id")
    referrer_uid_int = int(referrer_uid_raw) if referrer_uid_raw else None
    our_pct, user_pct, ref_pct = await dao.get_effective_split_for_trader(user_id)
    if referrer_uid_int is None:
        take_pct = our_pct
        ref_pct_eff = 0.0
    else:
        take_pct = our_pct + ref_pct
        ref_pct_eff = ref_pct

    target_type = (session.get("target_type") or "balance")
    target_balance = float(session.get("target_balance") or 0)
    start_balance_f = float(session.get("start_balance") or 0)
    target_reached_balance = (
        target_type == "balance"
        and target_balance > start_balance_f
        and float(final_balance) >= target_balance
    )

    if status == "blocked":
        fee = 0.0
        refund = 0.0
    elif target_type == "trades":

        fee = billable_profit * take_pct / 100.0
        refund = freeze - fee
    elif status == "finished" or target_reached_balance:
        
        fee = freeze
        refund = 0.0
    else:
        fee = billable_profit * take_pct / 100.0
        if fee > freeze:
            fee = freeze
        refund = freeze - fee

    if freeze > 0:
        
        await dao.adjust_deposit(user_id, free_delta=refund, frozen_delta=-freeze)

    loss_bonus = 0.0
    if profit < 0:
        loss_bonus = -profit
        try:
            await dao.credit_bonus(user_id, loss_bonus)
        except Exception as exc:
            log.warning("credit_bonus on negative pnl failed for %s: %s", sid, exc)

    if status == "blocked":
        acc_status = "blocked"
    elif status == "risk":
        acc_status = "risk"
    else:
        acc_status = "free"
    cur_acc = await dao.get_account(user_id, session["account_idx"])
    cur_status = (cur_acc or {}).get("status")
    if cur_status == "blocked" and acc_status != "blocked":
        
        await dao.update_account(user_id, session["account_idx"],
                                 balance=final_balance)
    elif cur_status == "risk" and acc_status == "free":
        await dao.update_account(user_id, session["account_idx"],
                                 balance=final_balance)
    else:
        await dao.update_account(user_id, session["account_idx"],
                                 status=acc_status, balance=final_balance)

    if status == "risk":
        check_status = "risk"
    elif status == "blocked":
        check_status = "token_expired"
    else:
        check_status = "ok"
    try:
        await dao.set_account_check_status(user_id, session["account_idx"], check_status)
    except Exception as exc:
        log.warning("set_account_check_status failed: %s", exc)

    await dao.finish_session(sid, status, final_balance, reason=reason)

    try:
        await sheets.append_session_row(
            user=user,
            session=session,
            status=status,
            start_balance=start_balance,
            final_balance=float(final_balance),
            profit=profit,
            our_profit=fee,
        )
    except Exception as exc:
        log.warning("sheets append wrapper failed: %s", exc)

    try:
        await sheets.upsert_user_row(user_id)
    except Exception as exc:
        log.warning("sheets upsert_user_row wrapper failed: %s", exc)

    # Бот отрабатывает ранее выданный бонус (например, компенсацию убытка)
    # своей комиссией — НЕЗАВИСИМО от наличия реферера. Раньше это списание было
    # зашито только в реф-ветку, поэтому у юзеров без реферера bonus_outstanding
    # не уменьшался никогда, и основной баланс навсегда оставался $0 к выводу.
    bonus_offset = 0.0
    if fee > 0:
        try:
            bonus_offset = await dao.consume_bonus_outstanding(user_id, fee)
        except Exception as exc:
            log.warning("consume_bonus_outstanding failed for %s: %s", sid, exc)

    ref_report_line = ""
    if fee > 0 and referrer_uid_int is not None and ref_pct_eff > 0 and take_pct > 0:
        try:
            ref_uid = referrer_uid_int
            referrer = await dao.get_user(ref_uid)

            referral_base = max(0.0, fee - bonus_offset)
            ref_amount = round(referral_base * ref_pct_eff / take_pct, 2)
            ref_label = _user_label(referrer, ref_uid)
            if ref_amount > 0:
                bonus_note = (f"; на погашение бонуса ушло ${bonus_offset:.2f}"
                              if bonus_offset > 0 else "")
                ref_report_line = (
                    f"Реф: {ref_label} — получил ${ref_amount:.2f} "
                    f"({ref_pct_eff:g}% профита, из базы ${referral_base:.2f}{bonus_note})\n"
                )
            elif bonus_offset > 0:
                ref_report_line = (
                    f"Реф: {ref_label} — $0 (вся комиссия ушла на погашение бонуса ${bonus_offset:.2f})\n"
                )
            else:
                ref_report_line = f"Реф: {ref_label} — $0\n"
            if ref_amount > 0:
                await dao.credit_referrer(ref_uid, ref_amount)
                await dao.record_referral_earning(ref_uid, user_id, ref_amount, sid)

                ref_notify_on = (referrer or {}).get("ref_notify", True)
                ref_notify_min = float((referrer or {}).get("ref_notify_min") or 0)
                if ref_notify_on and ref_amount >= ref_notify_min:
                    new_available = float((referrer or {}).get("ref_available") or 0) + ref_amount
                    await _notify(
                        bot, ref_uid,
                        f"🎁 Вам начислено ${ref_amount:.2f} с рефералки.\n"
                        f"Доступно к выводу: ${new_available:.2f}\n\n"
                        f"⚙️ Эти уведомления можно настроить в профиле: отключить "
                        f"или задать минимальную сумму уведомления.",
                    )
        except Exception as exc:
            log.exception("ref credit failed for session %s: %s", sid, exc)

    if referrer_uid_int is not None:
        try:
            our_cut_net = max(0.0, float(fee) - float(ref_amount if 'ref_amount' in locals() else 0.0))
            await dao.incr_influencer_stats(
                referrer_uid_int,
                paid_delta=float(billable_profit),
                bonus_delta=float(loss_bonus),
                our_cut_delta=our_cut_net,
            )
            await sheets.upsert_influencer_row(referrer_uid_int)
        except Exception as exc:
            log.warning("INFLS update failed for ref %s: %s",
                         referrer_uid_int, exc)

    host = session.get("server_host") or ""
    if host:
        _servers_state[host] = _new_state()

    # Длительность прокрута — от первого старта скрипта (first_started_at), не от
    # постановки в очередь (created_at), иначе в статистику попадает ожидание.
    # Простой плановых ребутов (paused_total_sec) тоже вычитаем.
    dur_sec = int(time.time() - float(
        session.get("first_started_at") or session.get("started_at")
        or session.get("created_at") or time.time()
    ) - float(session.get("paused_total_sec") or 0))
    h, rem = divmod(dur_sec, 3600)
    m, s = divmod(rem, 60)
    duration = f"{h:02d}:{m:02d}:{s:02d}"
    stat_field_map = {
        "finished": "stats_sessions_finished",
        "stopped": "stats_sessions_stopped",
        "risk":    "stats_sessions_risk",
        "blocked": "stats_sessions_blocked",
    }
    stat_field = stat_field_map.get(status, "stats_sessions_stopped")
    await dao.increment_account_stats(
        user_id, session["account_idx"],
        status_field=stat_field, profit=profit, duration_sec=dur_sec,
    )

    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")
    target = float(session.get("target_balance") or 0)

    display_final_balance = start_balance + profit

    if suppress_user_notify:
        pass
    elif status == "finished":
        server_n = await _server_number(session.get("server_host") or "")
        human_dur = _human_duration(dur_sec)
        finished_text = t(lang, "session_finished_user",
                          name=name,
                          symbol=symbol,
                          server_n=server_n,
                          profit=f"{profit:.2f}",
                          duration=human_dur,
                          start=f"{start_balance:.2f}",
                          end=f"{display_final_balance:.2f}")
        await _notify(bot, user_id, finished_text)

        try:
            threshold = await dao.get_broadcast_finished_min_profit()
        except Exception:
            threshold = 50.0
        if profit >= threshold:

            asyncio.create_task(_broadcast_finished_to_all(
                bot, finished_text, exclude_user_id=user_id,
            ))
        else:
            log.info("broadcast finished: skipped (profit=%.2f < threshold=%.2f)",
                     profit, threshold)
    elif status == "stopped":
        reason_l = (reason or "").lower()
        if "leverage" in reason_l:
            key = "session_stopped_leverage"
        elif "balance insufficient" in reason_l:
            key = "session_stopped_balance"
        elif "script dead" in reason_l:
            key = "session_error_tech"
        elif "stopped by user" in reason_l:
            key = "session_stopped_by_user"
        elif "stopped by admin" in reason_l:
            key = "session_stopped_by_admin"
        elif "kill switch" in reason_l:
            key = "session_stopped_kill_switch"
        else:
            key = "session_stopped_other"
        if key == "session_stopped_kill_switch":
            
            import re as _re
            m_pnl = _re.search(r"drawdown\s+\$?([+-]?\d+(?:\.\d+)?)", reason or "")
            m_thr = _re.search(r"threshold\s+\$?([+-]?\d+(?:\.\d+)?)", reason or "")
            pnl_str = (f"${float(m_pnl.group(1)):+.2f}"
                       if m_pnl else f"${profit:+.2f}")
            thr_str = (f"${float(m_thr.group(1)):+.2f}" if m_thr else "—")
            await _notify(bot, user_id, t(lang, key,
                                           name=name, symbol=symbol,
                                           current=f"{final_balance:.2f}",
                                           profit=pnl_str,
                                           threshold=thr_str,
                                           refund=f"{refund:.2f}"))
        else:
            await _notify(bot, user_id, t(lang, key,
                                           name=name, symbol=symbol,
                                           current=f"{final_balance:.2f}",
                                           reason=reason or status))
    elif status == "risk":
        await _notify(bot, user_id, t(lang, "session_stopped_risk",
                                       name=name, symbol=symbol,
                                       current=f"{final_balance:.2f}",
                                       reason=reason or status))

    if status != "finished":
        try:
            stop_threshold = await dao.get_broadcast_stopped_min_profit()
        except Exception:
            stop_threshold = 100.0
        if profit >= stop_threshold:
            server_n = await _server_number(session.get("server_host") or "")
            human_dur = _human_duration(dur_sec)
            bcast_text = t(lang, "session_finished_user",
                           name=name, symbol=symbol, server_n=server_n,
                           profit=f"{profit:.2f}", duration=human_dur,
                           start=f"{start_balance:.2f}",
                           end=f"{display_final_balance:.2f}")
            asyncio.create_task(_broadcast_finished_to_all(
                bot, bcast_text, exclude_user_id=user_id,
            ))
        else:
            log.info("broadcast on-terminate (%s): skipped (profit=%.2f < threshold=%.2f)",
                     status, profit, stop_threshold)

    def _econ() -> str:
        if status == "blocked":
            return f"🔒 Залог удержан полностью: ${freeze:.2f}"
        if refund < 0:
            return (
                f"Комиссия (нам): ${fee:.2f}\n"
                f"Доплата с депозита: ${-refund:.2f}"
            )
        return (
            f"Комиссия (нам): ${fee:.2f}\n"
            f"Возврат юзеру: ${refund:.2f}"
        )

    if status == "finished":
        header = "✅ Сессия завершена успешно: <b>finished</b>"
    else:
        header = f"⚠️ Сессия завершена: <b>{status}</b>"
    econ_lines = _econ()

    if target_type == "trades":
        n_target = int(session.get("target_trades") or 0)
        n_done = int(session.get("trade_count_total") or 0)
        target_line = f"Таргет: {n_target} сделок (выполнено {n_done})"
    else:
        target_line = f"Таргет: ${target:.2f}"

    stop_requested_by = ""
    stop_uid = session.get("stop_requested_by_user_id")
    if stop_uid:
        stop_username = session.get("stop_requested_by_username") or ""
        stop_full_name = session.get("stop_requested_by_full_name") or ""
        if stop_username:
            stop_label = f"@{stop_username} ({stop_uid})"
        elif stop_full_name:
            stop_label = f"{stop_full_name} ({stop_uid})"
        else:
            stop_label = str(stop_uid)
        stop_ts = float(session.get("stop_requested_at") or 0)
        stop_when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stop_ts)) if stop_ts else "—"
        stop_requested_by = (
            f"Стоп нажал: {html.escape(stop_label)}\n"
            f"Время стопа: {html.escape(stop_when)}\n"
        )

    if not log_tail and status != "finished":
        try:
            host = session.get("server_host") or ""
            log_path = session.get("remote_log") or ""
            if host and log_path:
                servers = await dao.list_servers(enabled_only=False)
                srv = next((s for s in servers if s["host"] == host), None)
                log_tail = await _fetch_log_tail_block(srv, log_path)
        except Exception as exc:
            log.warning("finish_session: cannot fetch log tail: %s", exc)

    server_host = session.get("server_host") or "—"
    if True:
        await _report_admins(
            bot,
            f"{header}\n"
            f"Причина: {html.escape(reason or status)}\n\n"
            f"Юзер: {_user_label(user, user_id)}\n"
            f"{stop_requested_by}"
            f"Аккаунт: {html.escape(name)}\n"
            f"Токен: {html.escape(symbol)}\n"
            f"Сервер: <code>{html.escape(str(server_host))}</code>\n"
            f"Сессия: <code>{sid}</code>\n\n"
            f"Старт: ${start_balance:.2f}\n"
            f"Финал: ${display_final_balance:.2f}\n"
            f"Профит: ${profit:.2f}\n"
            f"{target_line}\n"
            f"Длительность: {duration}\n"
            f"{econ_lines}\n"
            f"{ref_report_line}"
            f"{log_tail}"
        )

async def _block_for_withdraw(bot: Bot, session: dict,
                              actual_balance: float, expected_balance: float) -> None:

    if not await dao.try_lock_session_for_finalize(session["_id"]):
        log.info("_block_for_withdraw: session %s already locked/finalized, skip",
                 session["_id"])
        return

    delta = expected_balance - actual_balance
    user_id = session["user_id"]
    acc_idx = session["account_idx"]
    name = session.get("account_name", "")
    start_balance = float(session.get("start_balance") or 0)
    freeze = float(session.get("freeze_amount") or 0)

    await finish_session(bot, session, "blocked", float(actual_balance),
                         reason=f"balance mismatch (expected ${expected_balance:.2f}, got ${actual_balance:.2f}, diff ${delta:.2f})")

    await dao.set_account_blocked(
        user_id, acc_idx,
        reason=f"Расхождение баланса ${delta:.2f}",
        start_balance=start_balance,
        last_balance=expected_balance,
        api_balance=actual_balance,
    )

    user = await dao.get_user(user_id)
    lang = (user or {}).get("lang", "ru")
    await _notify(bot, user_id, t(lang, "account_blocked_withdraw",
                                   name=name,
                                   expected=f"{expected_balance:.2f}",
                                   actual=f"{actual_balance:.2f}",
                                   delta=f"{delta:.2f}",
                                   freeze=f"{freeze:.2f}"))

    await _finalize_other_account_sessions(
        bot, user_id, acc_idx, session["_id"],
        reason="account banned (balance mismatch)",
    )
    await dao.update_account(user_id, acc_idx, status="blocked")

async def _finalize_other_account_sessions(bot: Bot, user_id: int,
                                            account_idx: int, exclude_sid,
                                            reason: str) -> None:
    sessions = await dao.list_account_active_sessions(user_id, account_idx)
    for s in sessions:
        if s["_id"] == exclude_sid:
            continue
        if s.get("status") == "trading":
            if not await dao.try_lock_session_for_finalize(s["_id"]):
                continue
        bal = float(s.get("current_balance") or s.get("start_balance") or 0)
        try:
            await finish_session(bot, s, "stopped", bal, reason=reason)
        except Exception as exc:
            log.exception("propagate ban finalize failed for %s: %s", s["_id"], exc)

async def _block_for_fee(bot: Bot, session: dict, last_balance: float,
                          taker: str = "?", maker: str = "?") -> None:
    if not await dao.try_lock_session_for_finalize(session["_id"]):
        return

    user_id = session["user_id"]
    acc_idx = session["account_idx"]
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")

    freeze = float(session.get("freeze_amount") or 0)
    pnl_acc = float(session.get("pnl_accumulated") or 0)
    last_pnl = float(session.get("last_pnl_total") or 0)
    profit = pnl_acc + last_pnl
    billable = max(0.0, profit)
    user = await dao.get_user(user_id)
    
    referrer_uid_raw = (user or {}).get("referrer_user_id")
    has_referrer = bool(referrer_uid_raw)
    our_pct, _user_pct, ref_pct = await dao.get_effective_split_for_trader(user_id)
    take_pct = our_pct + (ref_pct if has_referrer else 0.0)
    fee_amt = min(billable * take_pct / 100.0, freeze)
    refund = max(0.0, freeze - fee_amt)

    await finish_session(
        bot, session, "stopped", float(last_balance),
        reason=f"MEXC FEE DETECTED on {symbol} taker={taker} maker={maker}",
        suppress_user_notify=True,
    )

    lang = (user or {}).get("lang", "ru")
    profit_str = f"{'+' if profit >= 0 else '−'}${abs(profit):.2f}"
    await _notify(bot, user_id, t(lang, "session_stopped_fee",
                                   name=html.escape(name),
                                   symbol=html.escape(symbol),
                                   taker=taker, maker=maker,
                                   current=f"{float(last_balance):.2f}",
                                   profit=profit_str,
                                   refund=f"{refund:.2f}"))

    await dao.update_account(user_id, acc_idx,
                             status="blocked",
                             blocked_reason=f"MEXC fee on {symbol}",
                             blocked_at=time.time())

    await _finalize_other_account_sessions(
        bot, user_id, acc_idx, session["_id"],
        reason=f"account banned (fee on {symbol})",
    )

    await dao.update_account(user_id, acc_idx, status="blocked")
    try:
        await dao.set_account_check_status(user_id, acc_idx, "no_fee")
    except Exception as exc:
        log.warning("set_account_check_status(no_fee) failed: %s", exc)

async def _start_session(srv: dict, session: dict) -> Optional[dict]:
    user = await dao.get_user(session["user_id"])
    token = await dao.get_token(session["symbol_mexc"])
    account = await dao.get_account(session["user_id"], session["account_idx"])
    if not (token and account and user):
        return None

    cfg = build_config(token, account, session, user=user)
    cfg_json = to_json(cfg)
    remote_name = f"session_{session['_id']}.json"

    remote_path = await ssh.overwrite_config(srv, cfg_json, remote_name)

    # kill_all_scripts гасит ВСЕ скрипты на хосте (модель «1 сервер = 1 сессия»).
    # Если на этом сервере по какой-то причине крутится ЧУЖАЯ сессия — пишем ей в
    # лог причину, чтобы её финализация показала «вытеснена», а не «script exited».
    sid = session["_id"]
    victim_logs: list[str] = []
    try:
        async for other in dbmod_find_trading_on_host(srv["host"]):
            if other["_id"] == sid:
                continue
            lp = other.get("remote_log")
            if lp:
                victim_logs.append(lp)
    except Exception as exc:
        log.warning("start_session: orphan scan on %s failed: %s", srv["host"], exc)
    kill_reason = (f"вытеснен запуском сессии {sid} на том же сервере "
                   f"(1 сервер = 1 сессия)") if victim_logs else ""
    await ssh.kill_all_scripts(srv, reason=kill_reason, log_paths=victim_logs)

    log_name = f"session_{session['_id']}.log"
    pid, log_path = await ssh.start_script(srv, remote_path, log_name)

    await dao.update_session(
        session["_id"],
        status="trading",
        server_host=srv["host"],
        started_at=time.time(),
        # Первый прокрут — ставим один раз, переживает перезапуск скрипта.
        first_started_at=float(session.get("first_started_at") or 0) or time.time(),
        last_log_at=time.time(),
        remote_config=remote_path,
        remote_log=log_path,
        pid=pid,
        balance_insufficient_streak=0,
        balance_insufficient_seen=[],
    )

    now = time.time()
    return {
        "session_id": session["_id"],
        "log_path": log_path,
        "remote_config": remote_path,
        "pid": pid,
        "last_log_mtime": 0.0,
        "last_log_seen": now,
    }

def _parse_log_tail(text: str) -> tuple[Optional[float], Optional[tuple[str, float]], Optional[int]]:
    last_pnl: Optional[float] = None
    last_bal: Optional[tuple[str, float]] = None
    last_trades: Optional[int] = None

    prev_was_close = False
    for line in text.splitlines():
        if _RE_OPEN_MARKER.search(line):
            prev_was_close = False
            continue
        if _RE_CLOSE_MARKER.search(line):
            prev_was_close = True
            continue
        m = _RE_PNL_TOTAL.search(line)
        if m:
            try:
                last_pnl = float(m.group(1))
            except ValueError:
                pass
        m2 = _RE_BALANCE.search(line)
        if m2:
            try:
                if prev_was_close:
                    last_bal = (m2.group("name"), float(m2.group("bal")))
            except ValueError:
                pass
            prev_was_close = False
        m3 = _RE_TRADES_COUNT.search(line)
        if m3:
            try:
                last_trades = int(m3.group(1))
            except ValueError:
                pass
    return last_pnl, last_bal, last_trades

# Лимит частоты открытия позиций — флоу со счётчиком подряд идущих фейлов
# (бот ведёт свой счётчик pos_freq_hits, т.к. alta-streak сбрасывается на
# hot-reload, через который накладывается вилка):
#   • с 1-го фейла → накладываем POS-FREQ вилку (_pos_freq_fork), лог в беседу;
#   • на 3-м фейле (POS_FREQ_NOTIFY_HITS) → ОДНО уведомление юзеру + лог;
#   • любой удачный ордер (маркер POS_FREQ_RECOVERED) → снимаем вилку, счётчик в 0;
#   • на 5-м фейле (POS_FREQ_STOP_HITS) → стоп сессии.
POS_FREQ_SEEN_MAX = 50
POS_FREQ_NOTIFY_HITS = 3
POS_FREQ_STOP_HITS = 5


def _pos_freq_restart_reset() -> dict:
    """Поля сброса POS-FREQ при ПОЛНОМ рестарте скрипта (холодный старт с обрезкой
    лога). Счётчик `pos_freq_hits` намеренно переживает hot-reload «вилки», но не
    должен переживать рестарт: после реконнекта первый же спайк почти всегда ловит
    POS-FREQ, и без сброса каждый рестарт накручивал бы «фейлы подряд» к ложному
    стопу. Дедуп `pos_freq_seen` тоже обнуляем — старые ts-маркеры ушли вместе с
    обрезанным логом."""
    return {"pos_freq_hits": 0, "pos_freq_seen": [], "pos_freq_user_notified": False}


async def _pos_freq_fork(bot: Bot, srv: dict, session: dict) -> None:
    """Накладывает POS-FREQ вилку (из админки) на живую сессию через hot-reload:
    переписывает cooldown'ы в session-конфиге и помечает сессию forked. Та же
    задержка тормозит и прогрев (общий g_cooldown_until в alta). Идемпотентно:
    если сессия уже forked — ничего не делает."""
    if session.get("pos_freq_state") == "forked":
        return
    sid = session["_id"]
    host = session.get("server_host") or ""
    token = await dao.get_token(session.get("symbol_mexc", ""))
    account = await dao.get_account(session["user_id"], session["account_idx"])
    if not (srv and token and account):
        log.warning("pos-freq fork: session %s — нет server/token/account (host=%r)", sid, host)
        return
    delay_min = await dao.get_pos_freq_delay_min_sec()
    delay_max = await dao.get_pos_freq_delay_max_sec()
    if delay_max <= delay_min:
        delay_max = delay_min + 1
    cfg = build_config(token, account, session)
    trading_cfg = cfg.get("trading") or {}
    trading_cfg["cooldown_after_fail_sec"] = delay_min
    trading_cfg["cooldown_after_fail_max_sec"] = float(delay_max)
    trading_cfg["cooldown_after_stop_sec"] = delay_min
    trading_cfg["cooldown_after_stop_max_sec"] = float(delay_max)
    cfg["trading"] = trading_cfg
    try:
        await ssh.overwrite_config(srv, to_json(cfg), f"session_{sid}.json")
    except Exception as exc:
        log.exception("pos-freq fork: overwrite_config %s failed: %s", sid, exc)
        return
    await dao.update_session(sid, pos_freq_state="forked",
                             pos_freq_bumped_min=delay_min,
                             pos_freq_bumped_max=delay_max)
    session.update({"pos_freq_state": "forked",
                    "pos_freq_bumped_min": delay_min,
                    "pos_freq_bumped_max": delay_max})
    log.info("pos-freq fork: session %s on %s → вилка %d–%d сек", sid, host, delay_min, delay_max)


async def _pos_freq_restore(bot: Bot, srv: dict, session: dict) -> None:
    """Снимает POS-FREQ вилку (удачный ордер): откатывает session-конфиг к базе
    токена через hot-reload и обнуляет счётчик/флаг увода."""
    sid = session["_id"]
    host = session.get("server_host") or ""
    token = await dao.get_token(session.get("symbol_mexc", ""))
    account = await dao.get_account(session["user_id"], session["account_idx"])
    # Снимаем флаг вилки в локальном dict ДО build_config, иначе build_config
    # сохранит forked-задержку и откат к базе токена не произойдёт.
    session["pos_freq_state"] = None
    if srv and token and account:
        try:
            await ssh.overwrite_config(srv, to_json(build_config(token, account, session)),
                                       f"session_{sid}.json")
        except Exception as exc:
            log.exception("pos-freq restore: overwrite_config %s failed: %s", sid, exc)
    await dao.update_session(sid, pos_freq_state=None,
                             pos_freq_bumped_min=0, pos_freq_bumped_max=0,
                             pos_freq_hits=0, pos_freq_user_notified=False)
    session.update({"pos_freq_state": None, "pos_freq_hits": 0,
                    "pos_freq_user_notified": False})
    log.info("pos-freq restore: session %s on %s — вилка снята", sid, host)
    user = await dao.get_user(session["user_id"])
    await _report_admins(
        bot,
        f"♻️ POS-FREQ снят — торговля в норме\n\n"
        f"Юзер: {_user_label(user, session['user_id'])}\n"
        f"Аккаунт: {html.escape(session.get('account_name',''))} · "
        f"Токен: {html.escape(session.get('symbol_mexc',''))}\n"
        f"Сессия: <code>{sid}</code>")


async def _pos_freq_notify_user(bot: Bot, srv: dict, session: dict, hits: int) -> None:
    """3-й подряд фейл: одно уведомление юзеру (кнопка ОК есть в _notify) + лог
    в админскую беседу."""
    sid = session["_id"]
    user = await dao.get_user(session["user_id"])
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")
    log_block = await _fetch_log_tail_block(srv, session.get("remote_log"))
    await _notify(
        bot, session["user_id"],
        "⏱ У вас лимиты на аккаунте. Пожалуйста в течении 2х минут "
        "не открывайте никаких сделок!\n\n"
        "Если на этом аккаунте крутится несколько токенов — этот лучше остановить."
    )
    await _report_admins(
        bot,
        f"⏱ POS-FREQ LIMIT — {hits} фейла подряд, юзер уведомлён\n\n"
        f"Юзер: {_user_label(user, session['user_id'])}\n"
        f"Аккаунт: {html.escape(name)} · Токен: {html.escape(symbol)}\n"
        f"Сервер: <code>{html.escape(srv['host'])}</code>\n"
        f"Сессия: <code>{sid}</code>\n\n"
        f"Вилка задержек активна. Ещё 2 фейла подряд → стоп."
        f"{log_block}")


async def _pos_freq_stop(bot: Bot, srv: dict, state: dict, session: dict,
                         hits: int = POS_FREQ_STOP_HITS) -> None:
    """5 фейлов подряд — закрываем сессию с ошибкой, депозит юзеру."""
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        log.info("pos-freq stop: session %s already locked/finalized, skip", sid)
        return
    last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)
    user = await dao.get_user(session["user_id"])
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")

    log_block = await _fetch_log_tail_block(srv, state.get("log_path") or session.get("remote_log"))
    await _notify(
        bot, session["user_id"],
        "🛑 Лимит на аккаунте не отпустил — сессия остановлена, "
        "депозит возвращён. Попробуйте запустить позже."
    )
    await _report_admins(
        bot,
        f"🛑 POS-FREQ LIMIT — {hits} фейлов подряд, сессия остановлена\n\n"
        f"Юзер: {_user_label(user, session['user_id'])}\n"
        f"Аккаунт: {html.escape(name)} · Токен: {html.escape(symbol)}\n"
        f"Сервер: <code>{html.escape(srv['host'])}</code>\n"
        f"Сессия: <code>{sid}</code>\n\n"
        f"Лимит частоты открытия не отпустил после вилки ({hits} фейлов подряд).\n"
        f"Сессия остановлена, депозит возвращён юзеру."
        f"{log_block}")
    await finish_session(bot, session, "stopped", last_balance,
                         reason="POS-FREQ limit persists (5 fails)",
                         log_tail=log_block,
                         suppress_user_notify=True)


async def apply_token_base_config_to_active(symbol_mexc: str) -> tuple[int, int, int]:
    """Применяет текущий базовый конфиг токена (включая базовую вилку задержек)
    ко всем активным сессиям этого токена через перезапись session-конфига +
    hot-reload (без рестарта скрипта).

    Сессии на POS-FREQ вилке НЕ трогаем: повышенная задержка остаётся, а на
    новую базу они откатятся штатным возвратом (_pos_freq_restore тоже берёт
    свежий build_config). Возвращает (applied, skipped_forked, failed)."""
    token = await dao.get_token(symbol_mexc)
    if not token:
        return (0, 0, 0)
    applied = skipped = failed = 0
    for session in await dao.list_sessions_by_status("trading"):
        if session.get("symbol_mexc") != symbol_mexc:
            continue
        sid = session["_id"]
        if session.get("pos_freq_state") == "forked":
            skipped += 1
            log.info("apply token base config: session %s на POS-FREQ вилке — "
                     "пропуск, откатится на новую базу при возврате", sid)
            continue
        host = session.get("server_host") or ""
        srv = await dao.get_server(host) if host else None
        account = await dao.get_account(session["user_id"], session["account_idx"])
        if not (srv and account):
            failed += 1
            log.warning("apply token base config: session %s — нет server/account "
                        "(host=%r)", sid, host)
            continue
        cfg = build_config(token, account, session)
        try:
            await ssh.overwrite_config(srv, to_json(cfg), f"session_{sid}.json")
            applied += 1
            log.info("apply token base config: session %s on %s обновлён", sid, host)
        except Exception as exc:
            failed += 1
            log.exception("apply token base config: overwrite_config %s failed: %s",
                          sid, exc)
    log.info("apply token base config %s: applied=%d skipped_forked=%d failed=%d",
             symbol_mexc, applied, skipped, failed)
    return (applied, skipped, failed)


# Динамический максимум объёма: если у токена включён dyn_max_enabled, применяем
# solo-максимум при 1 активной сессии и base-максимум при 2+. Луп раз в 30 сек
# перевзвешивает и пушит hot-reload только когда эффективный максимум изменился
# (чтобы не долбить биржи одинаковыми overwrite'ами).
DYN_MAX_INTERVAL_SEC = 30
_dyn_max_state: dict[str, float] = {}


def _dyn_max_effective(token: dict, running_count: int) -> Optional[float]:
    """Какой position_max_usd применить для токена при текущем числе активных
    сессий. None — если dyn_max выключен или не задано ни одно значение."""
    if not dao.token_dynamic_max_enabled(token):
        return None
    base_max = dao.token_dynamic_max_base(token)
    solo_max = dao.token_dynamic_max_solo(token)
    if running_count <= 1 and solo_max is not None:
        return solo_max
    if base_max is not None:
        return base_max
    return solo_max


async def apply_dynamic_max_to_active(symbol_mexc: str) -> tuple[int, int, int]:
    """Пересчитывает эффективный dyn-max для токена по числу активных (trading+
    sleeping) сессий и, если он изменился, переписывает session-конфиг всем этим
    сессиям через hot-reload. Возвращает (applied, skipped, failed)."""
    token = await dao.get_token(symbol_mexc)
    if not token or not dao.token_dynamic_max_enabled(token):
        # Забываем предыдущее применённое значение, чтобы после повторного
        # включения флага снова пушнули актуальный максимум.
        _dyn_max_state.pop(symbol_mexc, None)
        return (0, 0, 0)

    running, _ = await count_token_active(symbol_mexc)
    eff = _dyn_max_effective(token, running)
    if eff is None:
        return (0, 0, 0)

    prev = _dyn_max_state.get(symbol_mexc)
    if prev is not None and abs(prev - eff) < 1e-9:
        return (0, 0, 0)

    applied = skipped = failed = 0
    for session in await dao.list_sessions_by_status("trading", "sleeping"):
        if session.get("symbol_mexc") != symbol_mexc:
            continue
        if session.get("is_test"):
            skipped += 1
            continue
        sid = session["_id"]
        host = session.get("server_host") or ""
        srv = await dao.get_server(host) if host else None
        account = await dao.get_account(session["user_id"], session["account_idx"])
        if not (srv and account):
            failed += 1
            log.warning("dyn-max %s: session %s — нет server/account (host=%r)",
                        symbol_mexc, sid, host)
            continue
        cfg = build_config(token, account, session, running_count=running)
        try:
            await ssh.overwrite_config(srv, to_json(cfg), f"session_{sid}.json")
            applied += 1
        except Exception as exc:
            failed += 1
            log.exception("dyn-max %s: overwrite_config %s failed: %s",
                          symbol_mexc, sid, exc)

    _dyn_max_state[symbol_mexc] = eff
    log.info("dyn-max %s: running=%d → position_max_usd=%.2f (applied=%d skipped=%d failed=%d)",
             symbol_mexc, running, eff, applied, skipped, failed)
    return (applied, skipped, failed)


async def dynamic_max_loop() -> None:
    """Фоновый цикл: раз в DYN_MAX_INTERVAL_SEC перевзвешивает dyn-max по всем
    токенам с включённым флагом."""
    while True:
        try:
            for tok in await dao.list_tokens(enabled_only=False):
                if not dao.token_dynamic_max_enabled(tok):
                    continue
                sym = tok.get("symbol_mexc")
                if not sym:
                    continue
                try:
                    await apply_dynamic_max_to_active(sym)
                except Exception:
                    log.exception("dyn-max tick failed for %s", sym)
        except Exception:
            log.exception("dyn-max loop iteration failed")
        await asyncio.sleep(DYN_MAX_INTERVAL_SEC)


async def count_token_active(symbol_mexc: str) -> tuple[int, int]:
    """Сколько сессий токена сейчас в работе (скрипт крутится: trading/sleeping)
    и сколько ждут в очереди (queued/claiming). Для подтверждения смены режима."""
    running = 0
    for s in await dao.list_sessions_by_status("trading", "sleeping"):
        if s.get("symbol_mexc") == symbol_mexc:
            running += 1
    queued = 0
    for s in await dao.list_sessions_by_status("queued", "claiming"):
        if s.get("symbol_mexc") == symbol_mexc:
            queued += 1
    return running, queued


async def apply_coin_m_switch_to_active(symbol_mexc: str) -> tuple[int, int]:
    """Применяет смену режима (COIN-M вкл/выкл) ко всем работающим сессиям токена:
    переписывает session-конфиг (новые символы/флаг из build_config) и ставит
    флаг coin_m_switch. Скрипт сам доторгует текущую сделку, выйдет в простое по
    смене символа, а монитор перезапустит его на новом контракте (не считая
    крэшем). Возвращает (помечено, ошибок). Очередь/новые подхватят режим сами."""
    token = await dao.get_token(symbol_mexc)
    if not token:
        return (0, 0)
    applied = failed = 0
    # Только trading: их скрипт живой и его нянчит монитор (он и перезапустит по
    # флагу). sleeping/очередь подхватят режим сами через build_config при
    # возобновлении/старте — флаг им не нужен.
    for session in await dao.list_sessions_by_status("trading"):
        if session.get("symbol_mexc") != symbol_mexc:
            continue
        sid = session["_id"]
        host = session.get("server_host") or ""
        srv = await dao.get_server(host) if host else None
        account = await dao.get_account(session["user_id"], session["account_idx"])
        if not (srv and account):
            failed += 1
            log.warning("coin-m switch: session %s — нет server/account (host=%r)", sid, host)
            continue
        cfg = build_config(token, account, session)
        try:
            await ssh.overwrite_config(srv, to_json(cfg), f"session_{sid}.json")
            await dao.update_session(sid, coin_m_switch=True)
            applied += 1
            log.info("coin-m switch: session %s on %s помечена на смену режима", sid, host)
        except Exception as exc:
            failed += 1
            log.exception("coin-m switch: overwrite_config %s failed: %s", sid, exc)
    log.info("coin-m switch %s: applied=%d failed=%d", symbol_mexc, applied, failed)
    return (applied, failed)


async def apply_pos_freq_delay_to_active() -> tuple[int, int, int]:
    """Применяет новую POS-FREQ вилку (из админки) ко всем активным сессиям,
    которые СЕЙЧАС на вилке (pos_freq_state == forked) — переписывает их
    cooldown'ы на новые значения через hot-reload. Не-forked сессии не трогаем:
    у них вилка не активна и применится при следующем хите лимита.
    Возвращает (applied, skipped, failed)."""
    delay_min = await dao.get_pos_freq_delay_min_sec()
    delay_max = await dao.get_pos_freq_delay_max_sec()
    if delay_max <= delay_min:
        delay_max = delay_min + 1

    applied = skipped = failed = 0
    for session in await dao.list_sessions_by_status("trading"):
        if session.get("pos_freq_state") != "forked":
            skipped += 1
            continue
        sid = session["_id"]
        host = session.get("server_host") or ""
        srv = await dao.get_server(host) if host else None
        token = await dao.get_token(session.get("symbol_mexc", ""))
        account = await dao.get_account(session["user_id"], session["account_idx"])
        if not (srv and token and account):
            failed += 1
            log.warning("apply pos-freq delay: session %s — нет server/token/account "
                        "(host=%r)", sid, host)
            continue
        cfg = build_config(token, account, session)
        trading_cfg = cfg.get("trading") or {}
        trading_cfg["cooldown_after_fail_sec"] = delay_min
        trading_cfg["cooldown_after_fail_max_sec"] = float(delay_max)
        trading_cfg["cooldown_after_stop_sec"] = delay_min
        trading_cfg["cooldown_after_stop_max_sec"] = float(delay_max)
        cfg["trading"] = trading_cfg
        try:
            await ssh.overwrite_config(srv, to_json(cfg), f"session_{sid}.json")
            await dao.update_session(sid, pos_freq_bumped_min=delay_min,
                                     pos_freq_bumped_max=delay_max)
            applied += 1
            log.info("apply pos-freq delay: session %s on %s → вилка %d–%d сек",
                     sid, host, delay_min, delay_max)
        except Exception as exc:
            failed += 1
            log.exception("apply pos-freq delay: overwrite_config %s failed: %s", sid, exc)
    log.info("apply pos-freq delay: applied=%d skipped=%d failed=%d (вилка %d–%d)",
             applied, skipped, failed, delay_min, delay_max)
    return (applied, skipped, failed)


def _parse_leverage_limit(text: str) -> int:
    """Достаём максимальное допустимое плечо из ответа MEXC. Формат бывает
    «upper limit 50 and lower limit 1» (макс первым) — поэтому предпочитаем явный
    'upper limit N', иначе берём максимум чисел из строки про лимит плеча."""
    m = re.search(r"upper limit\s*(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    seg = re.search(r"leverage multiplier must be within[^\n]*", text, re.IGNORECASE)
    if seg:
        nums = [int(n) for n in re.findall(r"\d+", seg.group(0))]
        if nums:
            return max(nums)
    return 0


async def _handle_leverage_limit(bot: Bot, srv: dict, state: dict,
                                 session: dict, text: str) -> None:
    """Лимит плеча всплыл во время прокрута: останавливаем сессию и пишем юзеру
    ТОЧНЫЙ максимум (если распознали)."""
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        log.info("leverage_limit: session %s already locked/finalized, skip", sid)
        return
    bal = float(session.get("current_balance") or session.get("start_balance") or 0)
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")
    limit = _parse_leverage_limit(text)
    if limit > 0:
        await _notify(bot, session["user_id"],
                      t(lang, "session_stopped_leverage_limit",
                        name=html.escape(name), symbol=html.escape(symbol),
                        current=f"{bal:.2f}", limit=limit))
    else:
        await _notify(bot, session["user_id"],
                      t(lang, "session_stopped_leverage",
                        name=html.escape(name), symbol=html.escape(symbol),
                        current=f"{bal:.2f}", reason="Leverage multiplier limit"))
    await finish_session(
        bot, session, "stopped", bal,
        reason=(f"Leverage multiplier limit (max {limit}x)" if limit
                else "Leverage multiplier limit"),
        suppress_user_notify=True)


async def _handle_token_expired(bot: Bot, srv: dict, state: dict, session: dict) -> None:
    """Альта не смогла прочитать комиссию N раз подряд (fee_watch) — расцениваем
    как просроченный токен (web_cookie). Останавливаем сессию, помечаем аккаунт
    token_expired (НЕ блокируем — поправимо заменой токена) и просим юзера
    обновить токен."""
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        log.info("token_expired: session %s already locked/finalized, skip", sid)
        return
    last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")

    log_block = await _fetch_log_tail_block(srv, state.get("log_path") or session.get("remote_log"))
    await _notify(bot, session["user_id"],
                  t(lang, "session_stopped_token_expired", name=html.escape(name)))
    await _report_admins(
        bot,
        f"🔑 Токен просрочен — сессия остановлена\n\n"
        f"Юзер: {_user_label(user, session['user_id'])}\n"
        f"Аккаунт: {html.escape(name)} · Токен: {html.escape(symbol)}\n"
        f"Сервер: <code>{html.escape(srv['host'])}</code>\n"
        f"Сессия: <code>{sid}</code>\n\n"
        f"fee_watch не смог прочитать комиссию — почти всегда это протухшая "
        f"web_cookie. Юзеру отправлена просьба обновить токен."
        f"{log_block}")
    try:
        await dao.set_account_check_status(session["user_id"], session["account_idx"],
                                           "token_expired")
    except Exception as exc:
        log.warning("token_expired: set_account_check_status failed: %s", exc)
    await finish_session(bot, session, "stopped", last_balance,
                         reason="token expired (fee_watch could not read fee)",
                         log_tail=log_block,
                         suppress_user_notify=True)


async def _handle_throttled(bot: Bot, srv: dict, state: dict, session: dict) -> None:
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        log.info("throttle: session %s already locked/finalized, skip", sid)
        return
    last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")

    log_block = await _fetch_log_tail_block(srv, state.get("log_path") or session.get("remote_log"))
    await _notify(bot, session["user_id"], t(lang, "session_stopped_throttled",
                                              name=name,
                                              current=f"{last_balance:.2f}"))
    await finish_session(bot, session, "stopped", last_balance,
                         reason="Account throttled by MEXC",
                         log_tail=log_block,
                         suppress_user_notify=True)

async def _bump_cooldown(bot: Bot, srv: dict, state: dict, session: dict) -> None:
    sid = session["_id"]
    
    from pymongo import ReturnDocument
    from .. import db as dbmod
    locked = await dbmod.get_db().sessions.find_one_and_update(
        {"_id": sid, "cooldown_bumped_at": {"$exists": False}, "status": "trading"},
        {"$set": {"cooldown_bumped_at": time.time()}},
        return_document=ReturnDocument.AFTER,
    )
    if not locked:
        log.info("bump_cooldown: session %s уже забампена или не trading, skip", sid)
        return
    session.update(locked)

    new_cd = await dao.get_rate_limit_cooldown_sec()
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")

    token = await dao.get_token(symbol)
    account = await dao.get_account(session["user_id"], session["account_idx"])
    if not (token and account):
        log.warning("bump_cooldown: missing token/account for session %s", sid)
        return
    cfg = build_config(token, account, session)
    trading_cfg = cfg.get("trading") or {}

    old_cd = int(trading_cfg.get("cooldown_after_stop_sec") or 3)
    trading_cfg["cooldown_after_stop_sec"] = int(new_cd)
    trading_cfg["cooldown_after_stop_max_sec"] = 0.0
    cfg["trading"] = trading_cfg
    remote_name = f"session_{sid}.json"
    try:
        await ssh.overwrite_config(srv, to_json(cfg), remote_name)
    except Exception as exc:
        log.exception("bump_cooldown: overwrite_config failed: %s", exc)
        
        await dao.update_session(sid, cooldown_bumped_at=None)
        return

    await dao.update_session(sid,
                              cooldown_bumped_old=old_cd,
                              cooldown_bumped_new=int(new_cd))

    log.info("bump_cooldown: session %s on %s: %d → %d sec",
             sid, srv["host"], old_cd, new_cd)

    await _notify(bot, session["user_id"],
                  t(lang, "session_cooldown_bumped",
                    name=html.escape(name),
                    symbol=html.escape(symbol),
                    old=old_cd, new=int(new_cd)))

    await _report_admins(
        bot,
        f"⏱ Поменяли рейт лимит аккаунту\n\n"
        f"Юзер: {_user_label(user, session['user_id'])}\n"
        f"Аккаунт: {html.escape(name)} · Токен: {html.escape(symbol)}\n"
        f"Сервер: <code>{html.escape(srv['host'])}</code>\n"
        f"Сессия: <code>{sid}</code>\n\n"
        f"cooldown_after_fail_sec: {old_cd} → {new_cd}\n"
        f"Триггер: 4-й хит rate-limit в окне 3 мин (open/close)\n\n"
        f"Сессия продолжает работу с новой задержкой"
    )

async def _escalate_after_bump(bot: Bot, srv: dict, state: dict, session: dict) -> None:
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        log.info("escalate_after_bump: session %s already locked, skip", sid)
        return
    last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")
    symbol = session.get("symbol_mexc", "")
    old_cd = int(session.get("cooldown_bumped_old") or 0)
    new_cd = int(session.get("cooldown_bumped_new") or 0)

    log_block = await _fetch_log_tail_block(srv, state.get("log_path") or session.get("remote_log"))

    await _notify(bot, session["user_id"],
                  t(lang, "session_stopped_rate_limit_persistent",
                    name=html.escape(name),
                    symbol=html.escape(symbol),
                    current=f"{last_balance:.2f}",
                    new_cd=new_cd))

    grace_sec = await dao.get_rate_limit_grace_sec()
    grace_min = max(1, grace_sec // 60)
    await _report_admins(
        bot,
        f"🛑 Rate-limit не отпустил — сессия остановлена\n\n"
        f"Юзер: {_user_label(user, session['user_id'])}\n"
        f"Аккаунт: {html.escape(name)} · Токен: {html.escape(symbol)}\n"
        f"Сервер: <code>{html.escape(srv['host'])}</code>\n"
        f"Сессия: <code>{sid}</code>\n\n"
        f"{grace_min} минут назад подняли задержку {old_cd} → {new_cd} сек,\n"
        f"но MEXC всё равно продолжает отказывать в ордерах.\n\n"
        f"Сессия завершена, депозит возвращён юзеру"
    )

    await finish_session(bot, session, "stopped", last_balance,
                         reason=f"rate-limit persistent after cooldown bump {old_cd}→{new_cd}",
                         log_tail=log_block,
                         suppress_user_notify=True)

async def _handle_balance_insufficient(bot: Bot, srv: dict, state: dict,
                                        session: dict, need: float, have: float,
                                        short: float, recommend: float) -> None:
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        log.info("balance_insufficient: session %s already locked/finalized, skip", sid)
        return
    last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    name = session.get("account_name", "")

    log_block = await _fetch_log_tail_block(srv, state.get("log_path") or session.get("remote_log"))
    await _notify(bot, session["user_id"], t(lang, "session_stopped_balance_low",
                                              name=name,
                                              need=f"{need:.2f}",
                                              have=f"{have:.2f}",
                                              short=f"{short:.2f}",
                                              recommend=f"{recommend:.2f}"))
    await finish_session(bot, session, "stopped", last_balance,
                         reason=f"balance insufficient (low funds): need=${need:.2f} have=${have:.2f}",
                         log_tail=log_block,
                         suppress_user_notify=True)

async def _restart_after_balance_insufficient(bot: Bot, srv: dict, state: dict,
                                              session: dict, streak: int,
                                              need: float, have: float) -> None:
    sid = session["_id"]
    last_pnl = float(session.get("last_pnl_total") or 0)
    pnl_acc_old = float(session.get("pnl_accumulated") or 0)
    new_acc = pnl_acc_old + last_pnl
    prev_script_trades = int(session.get("last_trades_script") or 0)
    new_carryover = int(session.get("trade_count_carryover") or 0) + prev_script_trades

    await dao.update_session(
        sid,
        pnl_accumulated=new_acc,
        last_pnl_total=0.0,
        last_trades_script=0,
        trade_count_carryover=new_carryover,
        last_log_at=time.time(),
        **_pos_freq_restart_reset(),
    )
    session.update(_pos_freq_restart_reset())

    try:
        await ssh.kill_all_scripts(srv)
        pid, log_path = await ssh.start_script(srv, state["remote_config"],
                                               f"session_{sid}.log")
        state["pid"] = pid
        state["log_path"] = log_path
        state["last_log_mtime"] = 0.0
        state["last_log_seen"] = time.time()
        await dao.update_session(sid, pid=pid, remote_log=log_path,
                                 last_log_at=time.time())
        log.info(
            "balance_insufficient: session %s streak=%d/%d, restarted script on %s "
            "(need=%.2f have=%.2f)",
            sid, streak, BALANCE_INSUFFICIENT_LIMIT, srv["host"], need, have,
        )
    except Exception as exc:
        log.exception("balance_insufficient restart failed: %s", exc)
        last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)
        await finish_session(bot, session, "stopped", last_balance,
                             reason=f"balance insufficient restart failed: {exc}")

async def _carry_over_pnl_for_restart(session: dict, **extra) -> float:
    """Переносит PnL/счётчик сделок текущего скрипта в накопители сессии перед
    перезапуском (рестарт после смерти ИЛИ плановый ребут), чтобы возобновлённый
    скрипт продолжил копить без потери/двойного счёта:
    pnl_accumulated += last_pnl_total, last_pnl_total→0, last_trades_script→0,
    trade_count_carryover += last_trades_script. Возвращает новый pnl_accumulated.
    `extra` — доп. поля для update_session (напр. restart_count=1)."""
    sid = session["_id"]
    new_acc = float(session.get("pnl_accumulated") or 0) + float(session.get("last_pnl_total") or 0)
    new_carryover = int(session.get("trade_count_carryover") or 0) + int(session.get("last_trades_script") or 0)
    pf_reset = _pos_freq_restart_reset()
    await dao.update_session(
        sid,
        pnl_accumulated=new_acc,
        last_pnl_total=0.0,
        last_trades_script=0,
        trade_count_carryover=new_carryover,
        last_log_at=time.time(),
        **pf_reset,
        **extra,
    )
    session.update({
        "pnl_accumulated": new_acc,
        "last_pnl_total": 0.0,
        "last_trades_script": 0,
        "trade_count_carryover": new_carryover,
        **pf_reset,
    })
    return new_acc

async def _handle_dead_script(bot: Bot, srv: dict, state: dict, session: dict) -> None:
    sid = session["_id"]
    restart_count = int(session.get("restart_count") or 0)
    last_balance = float(session.get("current_balance") or session.get("start_balance") or 0)

    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")

    # Плановая смена режима COIN-M: скрипт сам вышел в простое (доторговав сделку),
    # чтобы перезапуститься на новом контракте. Это НЕ крэш — рестартим
    # безусловно, не трогая бюджет restart_count, и снимаем флаг.
    if session.get("coin_m_switch"):
        try:
            await ssh.kill_all_scripts(srv)
            pid, log_path = await ssh.start_script(srv, state["remote_config"],
                                                   f"session_{sid}.log")
            state["pid"] = pid
            state["log_path"] = log_path
            state["last_log_mtime"] = 0.0
            state["last_log_seen"] = time.time()
            await dao.update_session(sid, pid=pid, remote_log=log_path,
                                     coin_m_switch=False,
                                     **_pos_freq_restart_reset())
            session.update(_pos_freq_restart_reset())
        except Exception as exc:
            log.exception("coin-m switch restart failed: %s", exc)
            await dao.update_session(sid, coin_m_switch=False)
            await finish_session(bot, session, "stopped", last_balance,
                                 reason=f"coin-m switch restart failed: {exc}")
        return

    if restart_count == 0:

        new_acc = await _carry_over_pnl_for_restart(session, restart_count=1)

        old_log_path = state.get("log_path") or session.get("remote_log")
        log_block = await _fetch_log_tail_block(srv, old_log_path)
        try:
            await ssh.kill_all_scripts(srv)
            pid, log_path = await ssh.start_script(srv, state["remote_config"],
                                                   f"session_{sid}.log")
            state["pid"] = pid
            state["log_path"] = log_path
            state["last_log_mtime"] = 0.0
            state["last_log_seen"] = time.time()
            await dao.update_session(sid, pid=pid, remote_log=log_path)
        except Exception as exc:
            log.exception("restart failed: %s", exc)
            await finish_session(bot, session, "stopped", last_balance,
                                 reason=f"script dead, restart failed: {exc}",
                                 log_tail=log_block)
            return

        await _report_admins(
            bot,
            f"🔁 Рестарт скрипта\n\n"
            f"Юзер: {_user_label(user, session['user_id'])}\n"
            f"Аккаунт: {html.escape(session.get('account_name',''))}\n"
            f"Токен: {html.escape(session.get('symbol_mexc',''))}\n"
            f"Сессия: <code>{sid}</code>\n"
            f"Сервер: {srv['host']}\n\n"
            f"Лог молчал > {DEAD_LOG_SEC} сек\n"
            f"Старт: ${float(session.get('start_balance') or 0):.2f}\n"
            f"Последний баланс: ${last_balance:.2f}\n"
            f"P&L накопленный: ${new_acc:+.2f}"
            f"{log_block}"
        )
    else:
        
        log_block = await _fetch_log_tail_block(srv, state.get("log_path") or session.get("remote_log"))
        await finish_session(bot, session, "stopped", last_balance,
                             reason="script dead after restart",
                             log_tail=log_block)

async def _scan_server(bot: Bot, srv: dict, state: dict) -> None:
    sid = state.get("session_id")
    if not sid:
        return
    session = await dao.get_session(sid)
    if not session or session.get("status") != "trading":

        log.warning("scan: session %s on %s is not trading anymore (status=%s) — killing leftover script",
                    sid, srv["host"], session.get("status") if session else "missing")
        try:
            await ssh.kill_all_scripts(srv)
        except Exception as exc:
            log.warning("kill_all_scripts(%s) failed: %s", srv["host"], exc)
        _servers_state[srv["host"]] = _new_state()
        return

    log_path = state.get("log_path") or session.get("remote_log") or ""
    if not log_path:
        return

    try:
        mtime = await ssh.log_mtime(srv, log_path)
    except Exception:
        mtime = 0.0
    if mtime > 0:
        state["last_log_mtime"] = mtime
        state["last_log_seen"] = max(state.get("last_log_seen", 0), mtime)

    try:
        text = await ssh.tail_log(srv, log_path, lines=settings.log_tail_lines)
    except Exception as exc:
        log.warning("tail_log failed on %s: %s", srv["host"], exc)
        text = ""

    # История сделок: вынимаем служебные TRADE_REC-маркеры из хвоста лога и
    # идемпотентно пишем в коллекцию trades (дубликаты отсекает upsert по id).
    if text:
        try:
            from . import trades as trades_svc
            await trades_svc.store_trades_from_log(text, host=srv["host"], session=session)
        except Exception as exc:
            log.warning("store_trades(alta) on %s: %s", srv["host"], exc)

    # Переподхват после рестарта бота: один раз дочитываем большой хвост лога,
    # чтобы не потерять сделки, закрывшиеся пока бот был недоступен (обычный
    # тик читает лишь последние строки). Маркеры идемпотентны — дубли отсекутся.
    if state.get("needs_backfill"):
        state["needs_backfill"] = False
        try:
            from . import trades as trades_svc
            big = await ssh.tail_log(srv, log_path, lines=20000, max_chars=2_000_000)
            if big:
                n = await trades_svc.store_trades_from_log(
                    big, host=srv["host"], session=session)
                log.info("backfill trades on %s session %s: новых=%s",
                         srv["host"], sid, n)
        except Exception as exc:
            log.warning("backfill store on %s: %s", srv["host"], exc)

    async def _try_terminate(action) -> None:
        if not await dao.try_lock_session_for_finalize(sid):
            log.info("terminate: session %s already locked/finalized, skip", sid)
            return
        await action()

    if not text:
        
        age = time.time() - (state.get("last_log_seen") or 0)
        if age > DEAD_LOG_SEC:
            log.warning("script appears dead on %s (idle %.0fs)", srv["host"], age)
            await _handle_dead_script(bot, srv, state, session)
        return

    if _RE_FEE.search(text):
        last_bal = float(session.get("current_balance") or session.get("start_balance") or 0)
        m_fee = _RE_FEE_VALUES.search(text)
        taker = m_fee.group(1) if m_fee else "?"
        maker = m_fee.group(2) if m_fee else "?"

        await _block_for_fee(bot, session, last_bal, taker, maker)
        return
    if _RE_TOKEN_EXPIRED.search(text):
        await _handle_token_expired(bot, srv, state, session)
        return
    if _RE_RISK.search(text):
        bal = float(session.get("current_balance") or session.get("start_balance") or 0)
        await _try_terminate(lambda: finish_session(bot, session, "risk", bal,
                                                    reason="risk control verification required"))
        return
    if _RE_LEVERAGE.search(text):
        await _handle_leverage_limit(bot, srv, state, session, text)
        return

    if _RE_TARGET.search(text) or _RE_TARGET_VISUAL.search(text):
        log.info("legacy TARGET marker on %s ignored — финализацию решает бот по P&L",
                 srv["host"])

    # Лимит частоты открытия позиций (счётчик подряд фейлов в pos_freq_hits):
    # с 1-го фейла накладываем вилку (_pos_freq_fork), на 3-м — одно увед юзеру,
    # на 5-м — стоп. Удачный ордер (POS_FREQ_RECOVERED) снимает вилку и обнуляет
    # счётчик. Дедуп фейлов и recovery — по pos_freq_seen.
    from pymongo import ReturnDocument
    from .. import db as dbmod
    seen = set(session.get("pos_freq_seen") or [])

    rec_new = [r for r in _pos_freq_recovered_ids(text) if r not in seen]
    if rec_new:
        locked = await dbmod.get_db().sessions.find_one_and_update(
            {"_id": sid, "status": "trading"},
            {"$push": {"pos_freq_seen": {"$each": rec_new, "$slice": -POS_FREQ_SEEN_MAX}}},
            return_document=ReturnDocument.AFTER,
        )
        if locked:
            session.update(locked)
            if session.get("pos_freq_state") == "forked" or int(session.get("pos_freq_hits") or 0) > 0:
                await _pos_freq_restore(bot, srv, session)

    pf_new = [(i, s) for (i, s) in _pos_freq_events(text) if i not in seen]
    if pf_new:
        new_ids = [i for i, _ in pf_new]
        prev = int(session.get("pos_freq_hits") or 0)
        hits = prev + len(pf_new)
        locked = await dbmod.get_db().sessions.find_one_and_update(
            {"_id": sid, "status": "trading"},
            {"$push": {"pos_freq_seen": {"$each": new_ids, "$slice": -POS_FREQ_SEEN_MAX}},
             "$set": {"pos_freq_hits": hits}},
            return_document=ReturnDocument.AFTER,
        )
        if not locked:
            return
        session.update(locked)
        # Вилка с 1-го фейла (идемпотентно).
        await _pos_freq_fork(bot, srv, session)
        if hits >= POS_FREQ_STOP_HITS:
            await _pos_freq_stop(bot, srv, state, session, hits)
            return
        # Ровно одно уведомление юзеру при пересечении порога.
        if prev < POS_FREQ_NOTIFY_HITS <= hits and not session.get("pos_freq_user_notified"):
            await dao.update_session(sid, pos_freq_user_notified=True)
            session["pos_freq_user_notified"] = True
            await _pos_freq_notify_user(bot, srv, session, hits)
        return

    if _RE_ACCOUNT_THROTTLED_FATAL.search(text):
        await _handle_throttled(bot, srv, state, session)
        return

    bumped_at = session.get("cooldown_bumped_at")
    if _RE_ACCOUNT_THROTTLED.search(text) and not bumped_at:
        await _bump_cooldown(bot, srv, state, session)
        return

    bal_events = _balance_insufficient_events(text)
    if bal_events:
        seen_prev = list(session.get("balance_insufficient_seen") or [])
        seen_set = set(seen_prev)
        new_events = [event for event in bal_events if event[0] not in seen_set]

        if new_events:
            streak = int(session.get("balance_insufficient_streak") or 0) + len(new_events)
            seen_new = (seen_prev + [event[0] for event in new_events])[-BALANCE_INSUFFICIENT_SEEN_MAX:]
            _, need, have, short, recommend = new_events[-1]
            await dao.update_session(
                sid,
                balance_insufficient_streak=streak,
                balance_insufficient_seen=seen_new,
                last_log_at=time.time(),
            )
            session.update(
                balance_insufficient_streak=streak,
                balance_insufficient_seen=seen_new,
            )

            if streak >= BALANCE_INSUFFICIENT_LIMIT:
                await _handle_balance_insufficient(bot, srv, state, session,
                                                    need, have, short, recommend)
                return

            pid = int(state.get("pid") or session.get("pid") or 0)
            running = True
            if _script_has_exited(text):
                running = False
            elif pid > 0:
                try:
                    running = await ssh.is_running(srv, pid)
                except Exception as exc:
                    log.warning("balance_insufficient: is_running(%s, pid=%s) failed: %s",
                                srv["host"], pid, exc)

            if not running:
                await _restart_after_balance_insufficient(bot, srv, state, session,
                                                          streak, need, have)
                return

            log.info(
                "balance_insufficient: session %s streak=%d/%d, script is still running",
                sid, streak, BALANCE_INSUFFICIENT_LIMIT,
            )
        else:

            if int(session.get("balance_insufficient_streak") or 0) < BALANCE_INSUFFICIENT_LIMIT:
                if _script_has_exited(text):
                    _, need, have, _, _ = bal_events[-1]
                    await _restart_after_balance_insufficient(
                        bot, srv, state, session,
                        int(session.get("balance_insufficient_streak") or 0),
                        need, have,
                    )
                    return
                log.info("balance_insufficient: no new events for session %s, ignore stale tail", sid)
    if _RE_KILL_SWITCH.search(text) or _RE_KILL_SWITCH_RU.search(text):
        bal = float(session.get("current_balance") or session.get("start_balance") or 0)
        await _try_terminate(lambda: finish_session(bot, session, "stopped", bal,
                                                    reason="Kill switch (drawdown)"))
        return

    age = time.time() - (state.get("last_log_seen") or 0)
    if age > DEAD_LOG_SEC:
        log.warning("script appears dead on %s (idle %.0fs)", srv["host"], age)
        await _handle_dead_script(bot, srv, state, session)
        return

    last_pnl, last_bal, last_trades = _parse_log_tail(text)
    updates: dict = {}
    now_ts = time.time()

    if last_pnl is not None:

        is_restart = (last_trades is not None
                      and last_trades < int(session.get("last_trades_script") or 0))
        if is_restart:
            prev_pnl = float(session.get("last_pnl_total") or 0)
            new_acc = float(session.get("pnl_accumulated") or 0) + prev_pnl
            updates["pnl_accumulated"] = new_acc
            log.info("script restart on %s (trades %d→%d): pnl_acc %.4f += %.4f = %.4f",
                     srv["host"], int(session.get("last_trades_script") or 0),
                     last_trades, float(session.get("pnl_accumulated") or 0),
                     prev_pnl, new_acc)
        updates["last_pnl_total"] = last_pnl

    if last_trades is not None:
        prev_script = int(session.get("last_trades_script") or 0)
        carryover = int(session.get("trade_count_carryover") or 0)
        if last_trades < prev_script:
            carryover += prev_script
            updates["trade_count_carryover"] = carryover
        if last_trades > prev_script or last_trades < prev_script:
            updates["last_trades_script"] = last_trades
        
        if last_trades > prev_script:
            delta = last_trades - prev_script
            events = list(session.get("trade_events_recent") or [])
            events = [float(ts) for ts in events if now_ts - float(ts) <= 3600]
            events.extend([now_ts] * delta)
            updates["trade_events_recent"] = events
            if int(session.get("balance_insufficient_streak") or 0) != 0:
                updates["balance_insufficient_streak"] = 0
        new_total = carryover + last_trades
        if int(session.get("trade_count_total") or 0) != new_total:
            updates["trade_count_total"] = new_total

    if last_bal is not None:
        name, bal_val = last_bal
        await dao.update_account_balance_by_name(name or session.get("account_name", ""),
                                                  bal_val)
        updates["current_balance"] = bal_val
        updates["last_log_at"] = time.time()

        start = float(session.get("start_balance") or 0)
        pnl_acc = float(updates.get("pnl_accumulated", session.get("pnl_accumulated") or 0))
        total_pnl = float(updates.get("last_pnl_total", session.get("last_pnl_total") or 0))
        expected = start + pnl_acc + total_pnl
        delta = expected - bal_val  
        mismatch_first = session.get("mismatch_first_seen_at")

        if False and delta > WITHDRAW_TOLERANCE_USD:

            if not mismatch_first:
                updates["mismatch_first_seen_at"] = now_ts
                log.warning("mismatch detected on %s: bal=%.2f expected=%.2f diff=%.2f — ждём %d сек",
                            srv["host"], bal_val, expected, delta, MISMATCH_SUSTAIN_SEC)
            elif now_ts - float(mismatch_first) >= MISMATCH_SUSTAIN_SEC:
                
                if updates:
                    await dao.update_session(sid, **updates)
                log.warning("withdraw confirmed on %s: bal=%.2f expected=%.2f diff=%.2f sustained=%.0fs",
                            srv["host"], bal_val, expected, delta, now_ts - float(mismatch_first))
                session.update(updates)
                await _block_for_withdraw(bot, session, bal_val, expected)
                return
            else:
                log.info("mismatch still on %s: bal=%.2f expected=%.2f diff=%.2f age=%.0fs",
                         srv["host"], bal_val, expected, delta, now_ts - float(mismatch_first))
        else:
            
            if abs(delta) > WITHDRAW_TOLERANCE_USD:
                log.info("balance mismatch on %s (check disabled): bal=%.2f expected=%.2f diff=%.2f",
                         srv["host"], bal_val, expected, delta)

    # Глобальный лимит времени прокрута: если задан и превышен с момента старта
    # скрипта (started_at) — останавливаем сессию (не считается достижением цели).
    max_run_min = await dao.get_session_max_run_min()
    if max_run_min > 0:
        started_run = float(session.get("first_started_at")
                            or session.get("started_at") or 0)
        # Простой плановых ребутов не входит в лимит прокрута.
        paused_total = float(session.get("paused_total_sec") or 0)
        if started_run > 0 and (time.time() - started_run - paused_total) >= max_run_min * 60:
            if updates:
                await dao.update_session(sid, **updates)
                session.update(updates)
            final_bal = float(session.get("current_balance") or 0)
            log.info("max run time reached on %s: %.0fs (paused %.0fs) >= %d min",
                     srv["host"], time.time() - started_run - paused_total,
                     paused_total, max_run_min)
            await _try_terminate(lambda: finish_session(
                bot, session, "stopped", final_bal,
                reason=f"лимит времени прокрута ({max_run_min} мин)"))
            return

    target_type = (session.get("target_type") or "balance")

    if target_type == "trades":
        target_trades = int(session.get("target_trades") or 0)
        trades_done = int(updates.get("trade_count_total",
                                       session.get("trade_count_total") or 0))
        if target_trades > 0 and trades_done >= target_trades:
            if updates:
                await dao.update_session(sid, **updates)
                session.update(updates)
            final_bal = float(session.get("current_balance") or 0)
            log.info("trades target reached on %s: %d >= %d",
                     srv["host"], trades_done, target_trades)
            await _try_terminate(lambda: finish_session(
                bot, session, "finished", final_bal,
                reason=f"trades target reached ({trades_done}/{target_trades})"))
            return
    else:

        start = float(session.get("start_balance") or 0)
        target_profit = float(session.get("target_profit") or 0)
        if target_profit <= 0:
            target_profit = max(0.0, float(session.get("target_balance") or 0) - start)
        pnl_acc_now = float(updates.get("pnl_accumulated", session.get("pnl_accumulated") or 0))
        last_pnl_now = float(updates.get("last_pnl_total", session.get("last_pnl_total") or 0))
        real_profit = pnl_acc_now + last_pnl_now
        if target_profit > 0 and real_profit >= target_profit:
            if updates:
                await dao.update_session(sid, **updates)
                session.update(updates)
            final_bal = float(session.get("current_balance") or 0)
            log.info("target reached on %s by P&L: profit=%.4f >= target_profit=%.4f",
                     srv["host"], real_profit, target_profit)
            await _try_terminate(lambda: finish_session(bot, session, "finished", final_bal))
            return

    if updates:
        await dao.update_session(sid, **updates)

    if _script_has_exited(text):
        bal = float(session.get("current_balance") or session.get("start_balance") or 0)
        log_block = await _fetch_log_tail_block(srv, log_path)
        kill_reason = _last_kill_reason(text)
        if kill_reason:
            reason = f"script exited: {kill_reason}"
        else:
            # Маркера бота нет → скрипт убит вне бота (ручной kill / ребут ОС /
            # OOM / падение SSH-сессии). Фиксируем это явно.
            reason = "script exited (внешний сигнал — не инициирован ботом)"
        log.info("script exit marker on %s — финалим stopped (%s)",
                 srv["host"], reason)
        await _try_terminate(lambda: finish_session(
            bot, session, "stopped", bal,
            reason=reason,
            log_tail=log_block,
        ))
        return

# Захват сессии из очереди сериализуем: несколько освободившихся серверов в
# одном тике идут через gather одновременно, а проверка пер-токенного лимита в
# claim_next_queued_session не атомарна с самим claim. Без блокировки два сервера
# могли бы взять по сессии одного токена и превысить лимит.
_claim_lock = asyncio.Lock()

async def _assign_queued_to_free_server(bot: Bot, srv: dict, state: dict) -> None:

    async with _claim_lock:
        sess = await dao.claim_next_queued_session(srv["host"])
    if not sess:
        return
    sid = sess["_id"]
    log.info("assign: claimed session %s for %s", sid, srv["host"])
    try:
        new_state = await _start_session(srv, sess)
    except Exception as exc:
        log.exception("start session %s failed on %s: %s — возвращаю в queued",
                      sid, srv["host"], exc)
        await dao.release_claimed_session(sid)
        return
    if new_state:
        state.update(new_state)
        log.info("assign: started session %s on %s pid=%s",
                 sid, srv["host"], new_state.get("pid"))
        return

    # _start_session вернул None только когда нет token/account/user (см. его гард).
    # Это НЕУСТРАНИМО (аккаунт/токен удалён) — НЕ возвращаем в очередь, иначе сессия
    # вечно бунсится claimed→queued и, будучи самой старой, морит всю очередь за
    # собой. Завершаем с возвратом депозита.
    account = await dao.get_account(sess["user_id"], sess["account_idx"])
    token = await dao.get_token(sess.get("symbol_mexc", ""))
    user = await dao.get_user(sess["user_id"])
    if account and token and user:
        # причина оказалась временной — вернём в очередь как раньше
        log.warning("assign: _start_session None for %s on %s (временно) — в queued",
                    sid, srv["host"])
        await dao.release_claimed_session(sid)
        return

    miss = ", ".join(n for n, ok in (("account", account), ("token", token),
                                     ("user", user)) if not ok)
    log.warning("assign: session %s неустранима (нет %s) — отменяю с возвратом депозита",
                sid, miss)
    # снимаем привязку к серверу, чтобы finish не пытался зря лезть по SSH
    sess["server_host"] = ""
    await dao.update_session(sid, server_host="")
    last_bal = float(sess.get("current_balance") or sess.get("start_balance") or 0)
    try:
        await finish_session(bot, sess, "stopped", last_bal,
                             reason=f"невозможно запустить: нет {miss}")
        await _report_admins(
            bot,
            f"⚠️ Сессия <code>{sid}</code> отменена и убрана из очереди — "
            f"нет {html.escape(miss)} (аккаунт/токен удалён?). Депозит возвращён "
            f"юзеру <code>{sess.get('user_id')}</code>.")
    except Exception as exc:
        # не зацикливаемся: если finish упал, паркуем сессию вне очереди
        log.exception("assign: cancel of %s failed: %s — паркую в stopped", sid, exc)
        await dao.update_session(sid, status="stopped",
                                 stop_reason=f"невозможно запустить: нет {miss}")

async def _reboot_cycle(bot: Bot, srv: dict, state: dict, interval_min: int) -> None:
    """Плановый ребут сервера с паузой/продолжением активной сессии.

    Активная сессия НЕ возвращается в общую очередь и НЕ завершается: она
    остаётся привязанной к этому хосту, скрипт мягко гасится, сервер ребутится, и
    после подъёма та же сессия возобновляется на том же сервере. Очередь не
    трогается — пока хост в _reboot_inflight, scheduler_loop его не сканирует и не
    отдаёт ему queued-сессии. Время простоя копится в paused_total_sec, чтобы не
    съедать лимит времени прокрута. Запускается detached-таской."""
    host = srv["host"]
    pause_started = time.time()
    state["reboot_phase"] = "rebooting"
    sid = state.get("session_id")
    session = await dao.get_session(sid) if sid else None
    active = bool(session and session.get("status") == "trading")
    try:
        if active:
            await dao.update_session(sid, paused_for_reboot=True)
            await _carry_over_pnl_for_restart(session)
            try:
                await ssh.kill_all_scripts(srv)
            except Exception as exc:
                log.warning("reboot: kill_all_scripts(%s) failed: %s", host, exc)

        try:
            await ssh.reboot(srv)
            await dao.update_server(host, last_reboot=time.time())
        except Exception as exc:
            log.warning("reboot: ssh.reboot(%s) failed: %s", host, exc)

        up = await ssh.wait_until_up(srv, max_wait_sec=REBOOT_MAX_WAIT_SEC, poll_sec=4)
        if not up:
            log.warning("reboot: %s не поднялся за %d сек", host, REBOOT_MAX_WAIT_SEC)
            if active:
                last_bal = float(session.get("current_balance")
                                 or session.get("start_balance") or 0)
                await _report_admins(
                    bot,
                    f"⛔️ Сервер {host} не поднялся после планового ребута "
                    f"за {REBOOT_MAX_WAIT_SEC} сек — сессия <code>{sid}</code> остановлена.")
                await finish_session(bot, session, "stopped", last_bal,
                                     reason="сервер не поднялся после планового ребута")
            _servers_state[host] = _new_state()
            _servers_state[host]["next_reboot_at"] = _schedule_next_reboot(interval_min)
            return

        if active:
            downtime = time.time() - pause_started
            paused_total = float(session.get("paused_total_sec") or 0) + downtime
            await dao.update_session(sid, paused_total_sec=paused_total,
                                     paused_for_reboot=False)
            session["paused_total_sec"] = paused_total
            try:
                new_state = await _start_session(srv, session)
            except Exception as exc:
                log.exception("reboot: возобновление сессии %s на %s упало: %s",
                              sid, host, exc)
                last_bal = float(session.get("current_balance")
                                 or session.get("start_balance") or 0)
                await finish_session(bot, session, "stopped", last_bal,
                                     reason=f"возобновление после ребута упало: {exc}")
                _servers_state[host] = _new_state()
                _servers_state[host]["next_reboot_at"] = _schedule_next_reboot(interval_min)
                return
            if new_state:
                # сохраняем расписание ребутов, обновляя рантайм-поля сессии
                state.update(new_state)
                num = await _server_number(host)
                await _report_admins(
                    bot,
                    f"♻️ Плановый ребут сервера №{num} ({host}) — "
                    f"сессия <code>{sid}</code> продолжена "
                    f"(простой {int(downtime)} сек).")
            else:
                # token/account/user пропали — не роняем сессию здесь, дальше её
                # подхватит штатный _scan_server → _handle_dead_script.
                log.warning("reboot: _start_session вернул None для %s на %s — "
                            "оставляю на штатное восстановление", sid, host)
        state["next_reboot_at"] = _schedule_next_reboot(interval_min)
        state["reboot_phase"] = None
    finally:
        state["reboot_phase"] = None
        _reboot_inflight.discard(host)

async def manual_reboot_server(srv: dict) -> bool:
    host = srv["host"]
    state = _servers_state.setdefault(host, _new_state())
    sid = state.get("session_id")

    if sid:
        
        await dao.update_session(sid, status="queued", server_host="",
                                  remote_config="", remote_log="", pid=0)

    try:
        await ssh.kill_all_scripts(srv)
    except Exception:
        pass
    try:
        await ssh.reboot(srv)
        await dao.update_server(host, last_reboot=time.time())
    except Exception:
        pass

    _servers_state[host] = _new_state()
    up = await ssh.wait_until_up(srv, max_wait_sec=180, poll_sec=4)
    return up


async def restart_session_script(bot: Bot, session: dict) -> bool:
    """Перезапуск СКРИПТА активной alta-сессии без ребута ОС и без потери сессии:
    переносим накопленный PnL и заново стартуем (_start_session пересобирает
    конфиг из свежей базы токена + личных параметров и поднимает процесс заново).
    Так применяются обновления, требующие рестарта (новый код .py, tick_size,
    ws_ping и т.п.). Сессия остаётся той же (sid/first_started_at сохраняются).
    Хост на время рестарта кладём в _reboot_inflight, чтобы scheduler_loop не
    вмешался. Возвращает True при успехе."""
    sid = session["_id"]
    host = session.get("server_host") or ""
    if not host:
        return False
    if host in _reboot_inflight:
        log.info("restart_session: host %s занят (reboot inflight) — пропуск %s", host, sid)
        return False
    srv = await dao.get_server(host)
    if not srv:
        return False
    _reboot_inflight.add(host)
    try:
        await _carry_over_pnl_for_restart(session)
        try:
            new_state = await _start_session(srv, session)
        except Exception as exc:
            log.exception("restart_session %s на %s упал: %s", sid, host, exc)
            return False
        if not new_state:
            log.warning("restart_session: _start_session вернул None для %s", sid)
            return False
        st = _servers_state.setdefault(host, _new_state())
        st.update(new_state)
        log.info("restart_session: %s на %s перезапущена pid=%s",
                 sid, host, new_state.get("pid"))
        return True
    finally:
        _reboot_inflight.discard(host)


async def restart_all_active_sessions(bot: Bot) -> tuple[int, int]:
    """Перезапускает скрипты всех активных alta-сессий (kind != btc).
    Возвращает (ok, failed). BTC-сессии не трогаем — у них свой механизм."""
    ok = failed = 0
    for session in await dao.list_sessions_by_status("trading"):
        if session.get("kind") == "btc":
            continue
        if await restart_session_script(bot, session):
            ok += 1
        else:
            failed += 1
    log.info("restart_all_active_sessions: ok=%d failed=%d", ok, failed)
    return (ok, failed)


async def requeue_orphan_sessions() -> int:
    """Возвращает в очередь alt-сессии в статусе trading/claiming, чей server_host
    не среди ВКЛЮЧЁННЫХ серверов (сервер удалён/переименён/отключён) либо пуст —
    их скрипт реально нигде не крутится, а scheduler_loop их не сканирует.
    Ставим им приоритет: created_at сдвигаем ниже самой ранней очередной сессии,
    чтобы свободный сервер забрал их ПЕРВЫМИ (claim сортирует по created_at ↑).
    Возвращает число возвращённых сессий. Вызывается по кнопке в админ-серверах."""
    known = {(s.get("host") or "") for s in await dao.list_servers()}

    active = await dao.list_sessions_by_status("trading", "claiming")
    orphans = [s for s in active
               if (s.get("kind") or "alt") != "btc"
               and (s.get("server_host") or "") not in known]
    if not orphans:
        return 0
    orphans.sort(key=lambda s: float(s.get("created_at") or 0))
    orphan_ids = {s["_id"] for s in orphans}

    queued = [s for s in await dao.list_sessions_by_status("queued", "claiming")
              if (s.get("kind") or "alt") != "btc" and s["_id"] not in orphan_ids]
    base = min((float(s.get("created_at") or 0) for s in queued), default=time.time())

    n = len(orphans)
    for i, s in enumerate(orphans):
        host = s.get("server_host") or ""
        # created_at строго раньше самой ранней очередной, порядок между собой
        # сохраняем (старшая — раньше).
        new_created = base - (n - i)
        await dao.update_session(s["_id"], status="queued", server_host="",
                                 remote_config="", remote_log="", pid=0,
                                 created_at=new_created)
        if host:
            _servers_state.pop(host, None)
        log.warning("requeue orphan: session %s (host=%r) → queued, приоритет created_at=%.0f",
                    s["_id"], host, new_created)
    return n

def _server_assignable(srv: dict) -> bool:
    """Можно ли отдавать серверу сессии из очереди. Сервер со статусом FAIL
    (не провижен/битый) НЕ берём: иначе start_script «успешно» поднимает мёртвый
    процесс (нет venv/скрипта), сессия становится trading, занимает слот лимита
    токена и через ~2 мин добивается до stopped — а реальная очередь голодает.
    Пустой/неизвестный/OK статус считаем пригодным (не пере-блокируем)."""
    return not str(srv.get("status") or "").strip().upper().startswith("FAIL")

async def scheduler_loop(bot: Bot) -> None:
    while True:
        try:
            servers = await dao.list_servers()

            busy_hosts = await dao.hosts_with_active_session()
            for srv in servers:
                host = srv["host"]
                st = _servers_state.setdefault(host, _new_state())
                if host in busy_hosts and not st.get("session_id"):

                    async for s in dbmod_find_trading_on_host(host):
                        st["session_id"] = s["_id"]
                        st["log_path"] = s.get("remote_log", "")
                        st["remote_config"] = s.get("remote_config", "")
                        st["pid"] = int(s.get("pid") or 0)
                        st["last_log_seen"] = float(s.get("last_log_at") or time.time())
                        # Переподхват после рестарта бота — на первом скане
                        # дочитаем большой хвост, чтобы подтянуть сделки,
                        # закрывшиеся во время простоя.
                        st["needs_backfill"] = True
                        break

            reboot_interval_min = await dao.get_server_reboot_interval_min()

            tasks = []
            for srv in servers:
                host = srv["host"]
                state = _servers_state.setdefault(host, _new_state())

                # Хост в процессе планового ребута — не сканируем и не отдаём ему
                # queued-сессии (его ведёт detached _reboot_cycle).
                if host in _reboot_inflight:
                    continue

                if reboot_interval_min > 0:
                    if not state.get("next_reboot_at"):
                        # Первичная инициализация расписания — не ребутим сразу.
                        state["next_reboot_at"] = _schedule_next_reboot(reboot_interval_min)
                    elif time.time() >= state["next_reboot_at"]:
                        _reboot_inflight.add(host)
                        asyncio.create_task(
                            _reboot_cycle(bot, srv, state, reboot_interval_min))
                        continue

                if state.get("session_id"):
                    tasks.append(_scan_server(bot, srv, state))
                elif _server_assignable(srv):
                    tasks.append(_assign_queued_to_free_server(bot, srv, state))
                # иначе сервер нездоров (FAIL) — очередь ему не отдаём, чтобы он
                # не «съедал» слоты лимита токена мёртвыми стартами.
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        except Exception as exc:
            log.exception("scheduler tick failed: %s", exc)
        await asyncio.sleep(settings.scheduler_tick_sec)

async def dbmod_find_trading_on_host(host: str):
    from .. import db as dbmod

    async for s in dbmod.get_db().sessions.find(
        {"status": "trading", "server_host": host, "kind": {"$ne": "btc"}}
    ):
        yield s


# ── Управление сессиями токена (пауза прокрута / выключение / лимит) ──────────

async def requeue_session_to_queue(bot: Bot, session: dict) -> bool:
    """Снимает alt-сессию с сервера и возвращает в КОНЕЦ очереди, не завершая её:
    мягко гасим скрипт на хосте, переносим накопленный PnL (как при рестарте),
    обнуляем привязку к серверу и ставим created_at=now, чтобы она встала
    последней. Сессия НЕ финализируется (залог/комиссия не трогаются) — позже
    свободный сервер подхватит её снова. Возвращает True при успехе."""
    sid = session["_id"]
    host = session.get("server_host") or ""
    if host and host in _reboot_inflight:
        log.info("requeue %s: host %s занят (reboot inflight) — пропуск", sid, host)
        return False
    if host:
        _reboot_inflight.add(host)
    try:
        await _carry_over_pnl_for_restart(session)
        if host:
            srv = await dao.get_server(host)
            if srv:
                try:
                    await ssh.kill_all_scripts(
                        srv,
                        reason="возврат сессии в очередь",
                        log_paths=[session.get("remote_log") or ""])
                except Exception as exc:
                    log.warning("requeue: kill_all_scripts(%s) failed: %s", host, exc)
        await dao.update_session(
            sid, status="queued", server_host="", remote_config="",
            remote_log="", pid=0, claimed_at=0.0, created_at=time.time(),
        )
        if host:
            _servers_state[host] = _new_state()
        log.info("requeue %s (host=%r) → queued (в конец очереди)", sid, host)
        return True
    finally:
        if host:
            _reboot_inflight.discard(host)


async def stop_token_scroll(bot: Bot, symbol: str) -> int:
    """«Остановить прокрут»: ставим лимит токена = 0 (прокрут остановлен) и
    возвращаем все его торгующие/захватываемые сессии в очередь — они ждут там,
    пока админ не выставит лимит > 0. Возвращает число возвращённых сессий."""
    await dao.set_token_max_concurrent(symbol, 0)
    return await enforce_token_concurrency(bot, symbol, 0)


async def disable_token_sessions(bot: Bot, symbol: str) -> int:
    """«Выключить сессии»: завершаем все живые сессии токена (торгующие И
    стоящие в очереди) с возвратом залога и уведомлением юзерам, что остановил
    администратор. Возвращает число завершённых сессий."""
    n = 0
    for s in await dao.list_token_active_sessions(symbol):
        sid = s["_id"]
        if s.get("status") == "trading" and not await dao.try_lock_session_for_finalize(sid):
            continue
        final_balance = float(s.get("current_balance") or s.get("start_balance") or 0)
        try:
            await finish_session(bot, s, "stopped", final_balance,
                                 reason="stopped by admin")
            n += 1
        except Exception as exc:
            log.exception("disable_token_sessions: finish %s failed: %s", sid, exc)
    return n


async def enforce_token_concurrency(bot: Bot, symbol: str, cap: int) -> int:
    """Если торгующих сессий токена больше нового лимита cap — возвращаем в
    очередь ИЗБЫТОК, начиная с самых поздно запущенных. cap=0 (прокрут
    остановлен) → в очередь уходят ВСЕ торгующие сессии токена. Возвращает
    сколько ушло в очередь."""
    keep = max(0, cap)
    trading = await dao.list_token_trading_sessions(symbol)  # новейшие первыми
    excess = trading[:max(0, len(trading) - keep)]
    n = 0
    for s in excess:
        if await requeue_session_to_queue(bot, s):
            n += 1
    if n:
        log.info("enforce_conc %s: cap=%d, в очередь ушло %d сессий", symbol, cap, n)
    return n


# ── Авто-режим лимита одновременных сессий по $/час ──────────────────────────
AUTO_CONC_INTERVAL_SEC = 300  # пересчёт лимита раз в 5 минут
_AUTO_CONC_WINDOW_SEC = 3600  # окно «средний $/час» = последний час

# Токены, по которым авто сейчас сидит на фолбэк-константе (нет статы за час).
# Нужен только чтобы логировать ПЕРЕХОДЫ (на константу / обратно), а не спамить
# одинаковыми строками каждые 5 минут.
_auto_fallback_state: dict[str, bool] = {}


async def apply_auto_concurrency(bot: Bot) -> None:
    """Для токенов в авто-режиме: берём ту же сводку по токенам, что и экран
    статистики, — среднюю за час (суммарный PnL «нормальных» сессий ÷ их число).
    Если стата есть — выставляем лимит по лестнице auto_tiers. Если статы за час
    нет (нет нормальных сессий) — откатываемся на фолбэк-константу (ручной лимит,
    стоявший на момент включения авто); как стата появится — снова считаем по
    лестнице. Ручной режим (manual) не трогаем вообще."""
    tokens = await dao.list_tokens(enabled_only=False)
    auto_tokens = [t for t in tokens if dao.token_concurrency_mode(t) == "auto"]
    if not auto_tokens:
        return
    by_token = await dao.get_token_hour_summary()
    for tok in auto_tokens:
        sym = tok.get("symbol_mexc")
        if not sym:
            continue
        # Лимит 0 = админ остановил прокрут вручную → авто его не оживляет.
        if dao.token_concurrency_cap(tok) == 0:
            continue
        stat = by_token.get(sym) or {}
        sessions = int(stat.get("sessions") or 0)
        old_cap = dao.token_concurrency_cap(tok)
        was_fallback = _auto_fallback_state.get(sym, False)

        if sessions > 0:
            # Стата есть → считаем по лестнице.
            avg_per_hour = float(stat.get("avg") or 0.0)
            new_cap = dao.auto_cap_for_profit(dao.token_auto_tiers(tok), avg_per_hour)
            if was_fallback:
                log.info("auto-conc %s: стата появилась (средняя/час=%.2f, "
                         "сессий=%d) - возвращаю авто-лимит по лестнице (%d серверов)",
                         sym, avg_per_hour, sessions, new_cap)
                _auto_fallback_state[sym] = False
            if new_cap != old_cap:
                await dao.set_token_max_concurrent(sym, new_cap)
                log.info("auto-conc %s: средняя/час=%.2f - лимит %s-%s",
                         sym, avg_per_hour, old_cap, new_cap)
        else:
            # Статы нет → фолбэк-константа. Если константа = 0 — поднимаем до 1,
            # иначе авто-режим сам себя обесточит (cap=0 → на след. тике пропустим
            # токен и статистике неоткуда будет взяться).
            new_cap = dao.token_auto_fallback_cap(tok)
            if new_cap == 0:
                new_cap = 1
            if not was_fallback:
                log.warning("auto-conc %s: нет статы за час (0 нормальных сессий) "
                            "- перевожу на константу %d серверов", sym, new_cap)
                _auto_fallback_state[sym] = True
            if new_cap != old_cap:
                await dao.set_token_max_concurrent(sym, new_cap)
                log.info("auto-conc %s: константа - лимит %s-%s",
                         sym, old_cap, new_cap)
        await enforce_token_concurrency(bot, sym, new_cap)


async def _broadcast_hot_token(bot: Bot, symbol: str, sessions: int,
                                avg: float, max_vol: float) -> tuple[int, int, int]:
    """Рассылка «🔥 Горячий токен» всем одобренным юзерам, у которых не отключён
    флаг notify_hot_tokens и не выставлен blocked_bot. Текст — на языке юзера
    (fallback ru). Возвращает (sent, blocked, failed)."""
    from .. import db as dbmod
    try:
        recipients = [u async for u in dbmod.get_db().users.find(
            {"status": "approved",
             "notify_hot_tokens": {"$ne": False},
             "blocked_bot": {"$ne": True}},
            {"user_id": 1, "lang": 1},
        )]
    except Exception as exc:
        log.warning("hot-token broadcast: recipients fetch failed: %s", exc)
        return (0, 0, 0)

    from aiogram.exceptions import (TelegramRetryAfter, TelegramForbiddenError,
                                     TelegramBadRequest, TelegramAPIError)

    def _amount(v: float) -> str:
        return f"{'+' if v >= 0 else '-'}${abs(v):.2f}"

    def _build(lang: str) -> tuple[str, "InlineKeyboardMarkup"]:
        if max_vol > 0:
            max_line = t(lang, "hot_token_max_proj", vol=f"{max_vol:g}")
        else:
            max_line = t(lang, "hot_token_max_unknown")
        text = t(lang, "hot_token_broadcast",
                 symbol=html.escape(str(symbol)),
                 sessions=int(sessions),
                 avg=_amount(avg),
                 max_line=max_line)
        return text, kb.kb_hot_token_broadcast(lang)

    sent = blocked = failed = 0
    for u in recipients:
        uid = int(u["user_id"])
        lang = (u.get("lang") or "ru")
        text, kb_alert = _build(lang)
        try:
            await bot.send_message(uid, text, parse_mode="HTML",
                                   reply_markup=kb_alert,
                                   disable_web_page_preview=True)
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 0.5)
            try:
                await bot.send_message(uid, text, parse_mode="HTML",
                                       reply_markup=kb_alert,
                                       disable_web_page_preview=True)
                sent += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            blocked += 1
            try:
                await dbmod.get_db().users.update_one(
                    {"user_id": uid}, {"$set": {"blocked_bot": True}})
            except Exception:
                pass
        except (TelegramBadRequest, TelegramAPIError):
            failed += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.04)
    log.info("hot-token %s: sent=%d blocked=%d failed=%d",
             symbol, sent, blocked, failed)
    return (sent, blocked, failed)


async def check_hot_tokens_and_broadcast(bot: Bot) -> None:
    """Если рубильник включён — обходим свежий снапшот token_hour_summary и по
    каждому токену, у которого одновременно ≥ min_sessions «нормальных» сессий и
    средняя за час ≥ min_avg_per_hour, шлём уведомление всем юзерам. Антиспам —
    глобальный на токен: hot_token_last_alerts[sym] = ts последнего пинга,
    следующий не раньше чем через cooldown_min минут."""
    if not await dao.get_hot_token_alerts_enabled():
        return
    min_sessions = await dao.get_hot_token_min_sessions()
    min_avg = await dao.get_hot_token_min_avg_per_hour()
    cooldown_sec = await dao.get_hot_token_cooldown_min() * 60
    if min_sessions <= 0 and min_avg <= 0:
        # Оба порога 0 — считаем «не настроено», иначе спамили бы всем токенам.
        return

    by_token = await dao.get_token_hour_summary()
    if not by_token:
        return
    last_alerts = await dao.get_hot_token_last_alerts()
    tokens = await dao.list_tokens(enabled_only=False)
    max_map = {
        tk.get("symbol_mexc"): float(
            ((tk.get("default_config") or {}).get("trading") or {}).get(
                "position_max_usd") or 0)
        for tk in tokens
    }

    now = time.time()
    dirty = False
    for sym, stat in by_token.items():
        try:
            sessions = int(stat.get("sessions") or 0)
            avg = float(stat.get("avg") or 0.0)
        except (TypeError, ValueError):
            continue
        if sessions < min_sessions or avg < min_avg:
            continue
        last = float(last_alerts.get(sym) or 0.0)
        if cooldown_sec > 0 and (now - last) < cooldown_sec:
            continue
        max_vol = float(max_map.get(sym) or 0.0)
        await _broadcast_hot_token(bot, sym, sessions, avg, max_vol)
        last_alerts[sym] = now
        dirty = True
    if dirty:
        await dao.set_hot_token_last_alerts(last_alerts)


async def auto_concurrency_loop(bot: Bot) -> None:
    """Фоновый цикл (раз в 5 минут): пересчитывает снапшот сводки по токенам за
    час (его показывает экран статистики и читает авто-лимит) и применяет
    авто-режим лимита серверов."""
    while True:
        try:
            await dao.refresh_token_hour_summary(_AUTO_CONC_WINDOW_SEC)
            await apply_auto_concurrency(bot)
            await check_hot_tokens_and_broadcast(bot)
        except Exception as exc:
            log.exception("auto_concurrency tick failed: %s", exc)
        await asyncio.sleep(AUTO_CONC_INTERVAL_SEC)
