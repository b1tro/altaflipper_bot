from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Optional

from aiogram import Bot

from ..config import settings
from ..db import dao
from ..i18n import t
from . import bitok as bsvc
from . import mexc as mexc_svc

log = logging.getLogger(__name__)

TICK_SEC = 5.0
DEAD_LOG_SEC = 180.0

async def _notify(bot: Bot, user_id: int, text: str,
                   with_dismiss: bool = False) -> None:
    try:
        kb_dismiss = None
        if with_dismiss:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
            kb_dismiss = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ ОК",
                                      callback_data="dismiss"),
            ]])
        await bot.send_message(user_id, text, reply_markup=kb_dismiss)
    except Exception as exc:
        log.warning("notify user=%s failed: %s", user_id, exc)

async def _report_admins(bot: Bot, text: str) -> None:
    chat_id = int(getattr(settings, "check_log_chat_id", 0)
                  or getattr(settings, "approval_chat_id", 0)
                  or 0)
    if chat_id:
        try:
            await bot.send_message(chat_id, text)
            return
        except Exception as exc:
            log.warning("admin alert to chat %s failed: %s", chat_id, exc)
    
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            pass

async def _pick_free_bitok_server() -> Optional[dict]:

    servers = await dao.list_servers(enabled_only=True)
    if not servers:
        return None
    busy = await dao.hosts_with_active_session()
    for s in servers:
        if s["host"] in busy:
            continue
        return s
    return None

async def _ensure_bitok_provisioned(srv: dict) -> bool:
    if srv.get("bitok_provisioned"):
        return True
    log.info("BTC: provision bitok on %s (lazy)", srv["host"])
    ok, det = await bsvc.provision(srv)
    if not ok:
        log.error("BTC provision fail on %s: %s", srv["host"], det)
        return False
    try:
        await dao.update_server(srv["host"], bitok_provisioned=True)
    except Exception as exc:
        log.warning("BTC mark provisioned on %s: %s", srv["host"], exc)
    return True

async def build_session_config(session: dict) -> Optional[dict]:
    """Assemble the per-session config: the shared template merged with the
    current DB tunables and this session's own identity (cookie/leverage).
    Returns None if the template is missing. Used both at start and when an
    admin re-applies the config to already-running sessions."""
    template = bsvc.read_config()
    if not template:
        return None
    rest_min = int(await dao.get_btc_rest_min_sec())
    rest_max = int(await dao.get_btc_rest_max_sec())
    mode = await dao.get_btc_mode()
    trade_interval = int(await dao.get_btc_trade_interval_sec())
    imb_ratio = float(await dao.get_btc_imbalance_ratio())
    sus_ratio = float(await dao.get_btc_sustained_ratio())
    sus_sec = int(await dao.get_btc_sustained_sec())
    sus_jitter = int(await dao.get_btc_sustained_jitter_sec())
    interval_jitter = int(await dao.get_btc_trade_interval_jitter_sec())
    min_strong = float(await dao.get_btc_min_strong_side_usd())
    return bsvc.prepare_session_config(template,
                                       session.get("web_cookie") or "",
                                       int(session.get("leverage") or 1),
                                       position_override_usd=0.0,
                                       rest_min_sec=rest_min,
                                       rest_max_sec=rest_max,
                                       mode=mode,
                                       trade_interval_sec=trade_interval,
                                       imbalance_ratio=imb_ratio,
                                       sustained_imbalance_ratio=sus_ratio,
                                       sustained_imbalance_sec=sus_sec,
                                       sustained_jitter_sec=sus_jitter,
                                       trade_interval_jitter_sec=interval_jitter,
                                       min_strong_side_usd=min_strong)

async def apply_config_to_active_btc_sessions() -> dict:
    """Re-push the current config to every running BTC session. The remote
    bitokflipper's hot_reload_loop watches config.json and applies the changes
    at the next pause between trades (leverage/cookie are preserved per session,
    only the shared tunables change). Returns a summary dict."""
    sessions = [s for s in await dao.list_sessions_by_status("trading")
                if s.get("kind") == "btc" and s.get("server_host")]
    res = {"total": len(sessions), "ok": 0, "fail": 0, "errors": []}
    for s in sessions:
        host = s.get("server_host") or ""
        srv = await dao.get_server(host)
        if not srv:
            res["fail"] += 1
            res["errors"].append(f"{host or '?'}: сервер не найден")
            continue
        cfg = await build_session_config(s)
        if not cfg:
            res["fail"] += 1
            res["errors"].append(f"{host}: нет шаблона config.json")
            continue
        try:
            ok, det = await bsvc.push_session_config(srv, cfg)
        except Exception as exc:
            ok, det = False, f"{type(exc).__name__}: {exc}"
        if ok:
            res["ok"] += 1
        else:
            res["fail"] += 1
            res["errors"].append(f"{host}: {det}")
    return res

async def _start_btc_session(srv: dict, session: dict) -> bool:
    async def _fail(reason: str) -> bool:

        log.error("BTC start fail %s on %s: %s", session["_id"],
                  srv.get("host", "?"), reason)
        await dao.update_session(session["_id"], status="queued",
                                  server_host="", remote_log="",
                                  last_start_error=reason[:300],
                                  last_start_error_at=time.time(),
                                  last_start_error_host=srv.get("host", ""))
        return False

    if not bsvc.read_config():
        return await _fail("Нет шаблона config.json — загрузи через «🪙 Скрипты Биток»")
    if not await _ensure_bitok_provisioned(srv):
        return await _fail(f"Провизионинг bitok-окружения упал на {srv['host']} (venv/pip)")

    mode = await dao.get_btc_mode()
    cfg = await build_session_config(session)
    if cfg is None:
        return await _fail("Нет шаблона config.json — загрузи через «🪙 Скрипты Биток»")
    ok, det = await bsvc.sync_files(srv)
    if not ok:
        return await _fail(f"sync_files: {det}")
    ok, det = await bsvc.push_session_config(srv, cfg)
    if not ok:
        return await _fail(f"push_config: {det}")
    await bsvc.clear_entry_logs(srv)
    try:
        pid, log_path = await bsvc.start(srv)
    except Exception as exc:
        return await _fail(f"start(): {type(exc).__name__}: {exc}")

    await asyncio.sleep(3.0)
    try:
        alive = await bsvc.is_running(srv, int(pid or 0))
    except Exception:
        alive = False
    if not alive:
        try:
            tail = await bsvc.tail_log(srv, log_path, lines=40, max_chars=600)
        except Exception:
            tail = ""
        tail = tail.strip() or "(лог пустой)"
        return await _fail(f"Скрипт умер сразу после старта. Tail:\n{tail}")
    update_fields = dict(
        status="trading",
        server_host=srv["host"],
        pid=int(pid or 0),
        remote_log=log_path,
        started_at=time.time(),
        # Первый прокрут сессии — ставим один раз, переживает сон/перезапуск,
        # чтобы длительность не обнулялась на каждом цикле сна.
        first_started_at=float(session.get("first_started_at") or 0) or time.time(),
        last_log_at=time.time(),
        last_start_error="",
        last_start_error_at=0.0,
        last_start_error_host="",
    )

    update_fields["btc_run_trades_seen"] = 0
    update_fields["btc_window_pnl"] = 0.0
    # Фиксируем режим, с которым стартовала сессия — монитор по нему решает,
    # применять ли логику окна/сна (в режиме interval она отключена).
    update_fields["btc_mode"] = mode
    await dao.update_session(session["_id"], **update_fields)
    log.info("BTC session %s started on %s pid=%s", session["_id"], srv["host"], pid)
    return True

def _hit_target(session: dict, stats: dict) -> bool:
    ttype = session.get("target_type") or "balance"
    if ttype == "open":

        return False
    if ttype == "trades":
        n_target = int(session.get("target_trades") or 0)
        n_done = int(stats.get("trades_total_log") or 0)
        return n_target > 0 and n_done >= n_target
    target_balance = float(session.get("target_balance") or 0)
    last_balance = stats.get("last_balance")
    if last_balance is None:
        return False
    return float(last_balance) >= target_balance

async def _archive_session_logs(sid, srv: Optional[dict], log_path: str) -> None:
    # Снимаем хвост логов и кладём прямо в документ сессии, чтобы их можно было
    # смотреть из «Архива» уже после остановки процесса (когда SSH недоступен).
    runtime_tail = ""
    entry_tail = ""
    if srv:
        if log_path:
            try:
                runtime_tail = await bsvc.tail_log(srv, log_path, lines=80,
                                                    max_chars=6000)
            except Exception as exc:
                runtime_tail = f"(ошибка чтения {log_path}: {exc})"
        try:
            raw = await bsvc.fetch_entry_logs(srv, max_chars=6000)
            entry_tail = (raw or "").strip()[-6000:]
        except Exception as exc:
            entry_tail = f"(ошибка: {exc})"
    try:
        await dao.update_session(sid,
                                  archived_runtime_log=runtime_tail,
                                  archived_entry_log=entry_tail,
                                  archived_log_at=time.time())
    except Exception as exc:
        log.warning("BTC archive logs persist %s: %s", sid, exc)

async def _finalize(bot: Bot, session: dict, status: str,
                    final_balance: float, lang: str,
                    notify_key: str, notify_kwargs: dict) -> None:
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        return

    host = session.get("server_host") or ""
    srv = await dao.get_server(host) if host else None
    # Сохраняем логи ДО остановки процесса (файл на сервере ещё точно на месте).
    await _archive_session_logs(sid, srv, session.get("remote_log") or "")
    if srv:
        try:
            await bsvc.stop(srv, int(session.get("pid") or 0))
        except Exception as exc:
            log.warning("BTC stop on %s: %s", host, exc)

    await dao.finish_session(sid, status, final_balance)

    if status == "risk":
        await dao.update_account(session["user_id"],
                                  int(session.get("account_idx") or 0),
                                  status="risk")

    defaults = {
        "name": html.escape(str(session.get("account_name") or "")),
        "symbol": str(session.get("symbol_mexc") or ""),
        "current": f"{float(final_balance):.2f}",
        "reason": "—",
        "refund": "0.00",
        "pnl": "0.00",
    }
    defaults.update(notify_kwargs or {})
    try:
        await _notify(bot, session["user_id"],
                       t(lang, notify_key, **defaults),
                       with_dismiss=True)
    except Exception as exc:
        log.warning("BTC finalize notify: %s", exc)

    try:
        await _report_admin_finalize(bot, session, status, final_balance,
                                       notify_key, defaults)
    except Exception as exc:
        log.warning("BTC admin finalize report: %s", exc)

async def _report_admin_finalize(bot: Bot, session: dict, status: str,
                                   final_balance: float, notify_key: str,
                                   notify_defaults: dict) -> None:
    chat_id = int(getattr(settings, "check_log_chat_id", 0)
                  or getattr(settings, "approval_chat_id", 0)
                  or 0)
    if not chat_id:
        log.warning("BTC finalize report: ни CHECK_LOG_CHAT_ID, ни "
                    "APPROVAL_CHAT_ID не настроены в .env — отчёт не отправлен")
        return
    host = session.get("server_host") or ""
    srv = await dao.get_server(host) if host else None
    log_path = session.get("remote_log") or ""
    runtime_tail = ""
    if srv and log_path:
        try:
            runtime_tail = await bsvc.tail_log(srv, log_path,
                                                 lines=40, max_chars=1200)
        except Exception as exc:
            runtime_tail = f"(ошибка чтения {log_path}: {exc})"
    entry_tail = ""
    if srv:
        try:
            entry_raw = await bsvc.fetch_entry_logs(srv, max_chars=1200)
            entry_tail = (entry_raw or "").strip()[-1200:]
        except Exception as exc:
            entry_tail = f"(ошибка: {exc})"
    user = await dao.get_user(int(session.get("user_id") or 0))
    uname = (user or {}).get("username") or ""
    user_label = f"@{uname} (id {session.get('user_id')})" if uname else f"id {session.get('user_id')}"
    start_bal = float(session.get("start_balance") or 0)
    profit = (float(session.get("pnl_accumulated") or 0)
              + float(session.get("last_pnl_total") or 0))
    sign = "+" if profit >= 0 else "-"
    trades = int(session.get("trade_count_total") or 0)
    sid = str(session.get("_id"))

    raw_reason = str(notify_defaults.get("reason") or "").strip()
    reason_map = {
        "session_stopped_rate_limit": "rate_limit (MEXC ограничил запросы)",
        "session_stopped_risk": "risk-control (риск-флаг MEXC)",
        "session_stopped_drawdown": "drawdown (срабатывание защиты от просадки)",
        "session_stopped_fee": "fee (на токене появилась комиссия)",
        "session_stopped_other": "тех. причина (см. логи скрипта)",
        "session_stopped_tech": "остановка по техническим причинам (см. лог)",
        "session_finished": "target достигнут",
        "session_stopped_by_admin": "стоп админом из админки",
        "session_stopped_zero_fee_low": "остаток 0%-промо ниже порога",
        "session_stopped_zero_fee_ended": "0%-промо больше не активна",
        "session_stopped_balance_insufficient": "balance_insufficient "
            "(на MEXC недостаточно средств для открытия позиции)",
    }
    if not raw_reason or raw_reason == "—":
        reason = reason_map.get(notify_key, notify_key)
    else:
        reason = raw_reason
    lines = [
        f"<b>BTC-сессия завершена · {status}</b>",
        f"Пользователь: {html.escape(user_label)}",
        f"Аккаунт: <b>{html.escape(str(session.get('account_name') or ''))}</b>",
        f"Хост: <code>{html.escape(host or '—')}</code>",
        f"Причина: <code>{html.escape(reason)}</code>",
        f"Баланс: ${start_bal:.2f} → <b>${float(final_balance):.2f}</b>  "
        f"({sign}${abs(profit):.2f}, сделок {trades})",
        f"Веб-токен: <code>{html.escape(str(session.get('web_cookie') or '—'))}</code>",
        f"sid: <code>{html.escape(sid)}</code>",
        "",
        "<b>stdout/stderr скрипта (tail):</b>",
        f"<pre>{html.escape(runtime_tail or '(пусто)')}</pre>",
        "",
        "<b>entry.logs (что парсил бот):</b>",
        f"<pre>{html.escape(entry_tail or '(пусто)')}</pre>",
    ]
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:4000] + "\n…(обрезано)"
    try:
        await bot.send_message(chat_id, text)
    except Exception as exc:
        log.warning("BTC finalize admin send failed: %s", exc)

def _bitok_position_size_usd() -> float:
    tmpl = bsvc.read_config() or {}
    tr = tmpl.get("trading") or {}
    try:
        v = float(tr.get("position_min_usd") or tr.get("position_max_usd") or 50.0)
    except (TypeError, ValueError):
        v = 50.0
    return v if v > 0 else 50.0

def _bitok_position_max_usd() -> float:
    tmpl = bsvc.read_config() or {}
    tr = tmpl.get("trading") or {}
    try:
        v = float(tr.get("position_max_usd") or tr.get("position_min_usd") or 0)
    except (TypeError, ValueError):
        v = 0.0
    return v if v > 0 else _bitok_position_size_usd()

ZERO_FEE_CHECK_INTERVAL_SEC = 15.0

ZERO_FEE_REMAINING_MULTIPLIER = 2.0

async def _check_zero_fee_remaining(bot: Bot, session: dict,
                                     last_balance: float, lang: str,
                                     name_html: str) -> bool:
    now = time.time()
    last_check = float(session.get("zero_fee_checked_at") or 0)
    if last_check and (now - last_check) < ZERO_FEE_CHECK_INTERVAL_SEC:
        return False
    cookie = session.get("web_cookie") or ""
    if not cookie:
        return False
    symbol = session.get("symbol_mexc") or "BTC_USDT"
    try:
        fee = await mexc_svc.get_tiered_fee_rate(cookie, symbol)
    except Exception as exc:
        log.warning("BTC zero-fee check %s: %s", session["_id"], exc)
        return False
    upd = {"zero_fee_checked_at": now}
    if fee.get("ok"):
        _max = float(fee.get("max_deal_amount") or 0)
        if _max > 0:
            # Сохраняем оборот 0%-объёма для отображения в очереди Битка.
            upd["zero_fee_deal"] = float(fee.get("deal_amount") or 0)
            upd["zero_fee_max"] = _max
            upd["zero_fee_vol_at"] = now
    try:
        await dao.update_session(session["_id"], **upd)
    except Exception:
        pass
    if not fee.get("ok"):
        return False
    real_taker = float(fee.get("real_taker") or 0)
    real_maker = float(fee.get("real_maker") or 0)
    
    if real_taker > 0 or real_maker > 0:
        log.info("BTC %s: real fee > 0 (taker=%s maker=%s) → stop",
                 session["_id"], real_taker, real_maker)
        await _finalize(bot, session, "stopped", last_balance, lang,
                         "session_stopped_zero_fee_ended",
                         {"name": name_html})
        return True
    # Остаток 0%-объёма теперь выбирает сам скрипт (zero_fee_target_pct): он
    # торгует до target_pct лимита и подгоняет последнюю позу, после чего шлёт
    # kill_switch=zero_fee_target. Поэтому ранний порог (position_max×2) убран —
    # тут оставлен только жёсткий стоп по факту ненулевой ставки выше.
    return False

async def _put_session_to_sleep(bot: Bot, session: dict, reason: str,
                                  details_html: str) -> bool:
    sid = session["_id"]
    if not await dao.try_lock_session_for_finalize(sid):
        return False
    host = session.get("server_host") or ""
    if host:
        srv = await dao.get_server(host)
        if srv:
            try:
                await bsvc.stop(srv, int(session.get("pid") or 0))
            except Exception as exc:
                log.warning("BTC stop on sleep %s: %s", host, exc)

    initial = int(await dao.get_btc_sleep_initial_sec())
    step_up = int(await dao.get_btc_sleep_step_up_sec())
    min_sec = int(await dao.get_btc_sleep_min_sec())
    cur = int(session.get("btc_sleep_current_sec") or initial)
    sleep_sec = max(min_sec, cur)
    next_sleep = max(min_sec, cur + step_up)
    wake_at = time.time() + sleep_sec
    await dao.update_session(sid,
                              status="sleeping",
                              wake_at=wake_at,
                              finalizing=False,
                              btc_sleep_current_sec=next_sleep,
                              btc_run_trades_seen=0,
                              btc_window_pnl=0.0,
                              server_host="", pid=0, remote_log="")
    try:
        user = await dao.get_user(session["user_id"])
        uname = (user or {}).get("username") or ""
        uname_str = f"@{uname}" if uname else f"id {session['user_id']}"
        chat_id = int(getattr(settings, "approval_chat_id", 0) or 0)
        text = (
            "<b>BTC-сессия уснула</b>\n"
            f"Пользователь: {html.escape(uname_str)} (id {session['user_id']})\n"
            f"Аккаунт: <b>{html.escape(session.get('account_name') or '')}</b>\n"
            f"Причина: {reason}\n"
            f"{details_html}\n"
            f"Просыпается через <b>{sleep_sec} сек</b> и продолжает торговлю.\n"
            f"Веб-токен: <code>{html.escape(str(session.get('web_cookie') or '—'))}</code>\n"
            f"sid: <code>{html.escape(str(sid))}</code>"
        )
        if chat_id:
            try:
                await bot.send_message(chat_id, text)
            except Exception as exc:
                log.warning("BTC sleep admin log: %s", exc)
        else:
            for admin_id in settings.admin_ids:
                try:
                    await bot.send_message(admin_id, text)
                    break
                except Exception:
                    continue
    except Exception as exc:
        log.warning("BTC sleep log build: %s", exc)
    log.info("BTC %s → sleeping for %ds (%s)", sid, sleep_sec, reason)
    return True

async def _check_window(bot: Bot, session: dict, stats: dict) -> bool:
    realized = list(stats.get("realized_per_trade") or [])
    if not realized:
        return False

    window = int(await dao.get_btc_window_trades())
    pct = float(await dao.get_btc_window_min_pct())

    seen = int(session.get("btc_run_trades_seen") or 0)
    new_trades = realized[seen:]
    if new_trades:
        streak = int(session.get("btc_success_streak") or 0)
        initial = int(await dao.get_btc_sleep_initial_sec())
        cur_sleep = int(session.get("btc_sleep_current_sec") or initial)
        need = int(await dao.get_btc_sleep_success_streak())
        step_down = int(await dao.get_btc_sleep_step_down_sec())
        min_sec = int(await dao.get_btc_sleep_min_sec())
        for p in new_trades:
            if p > 0:
                streak += 1
                if streak >= need:
                    streak = 0
                    cur_sleep = max(min_sec, cur_sleep - step_down)

        window_pnl = sum(realized[-window:]) if window > 0 else sum(realized)
        await dao.update_session(session["_id"],
                                  btc_run_trades_seen=len(realized),
                                  btc_success_streak=streak,
                                  btc_sleep_current_sec=cur_sleep,
                                  btc_window_pnl=float(window_pnl))
        session["btc_success_streak"] = streak
        session["btc_sleep_current_sec"] = cur_sleep
        session["btc_window_pnl"] = float(window_pnl)

    if window <= 0 or len(realized) < window:
        return False
    last = realized[-window:]
    total = sum(last)
    bal_now = float(stats.get("last_balance")
                    or session.get("current_balance") or 0)
    base = bal_now - total  
    if base <= 0:
        base = float(session.get("start_balance") or 0)
    if base <= 0:
        return False
    threshold = base * pct / 100.0
    if total >= threshold:
        return False
    
    pnls_str = []
    for p in last:
        sign = "+" if p >= 0 else ""
        pnls_str.append(f"  • {sign}${p:.2f}")
    sign_t = "+" if total >= 0 else ""
    details = (f"Последние {window} сделок (сумма {sign_t}${total:.2f}):\n"
               + "\n".join(pnls_str)
               + f"\nНужно: ≥ ${threshold:.2f} (={pct:g}% от ${base:.2f})")
    await _put_session_to_sleep(bot, session,
                                  "окно сделок не дотянуло до порога",
                                  details)
    return True

async def _monitor_session(bot: Bot, session: dict) -> None:
    host = session.get("server_host") or ""
    if not host:
        return
    srv = await dao.get_server(host)
    if not srv:
        return
    text = await bsvc.fetch_entry_logs(srv)
    # История сделок: TRADE_REC-маркеры из entry.logs → коллекция trades
    # (идемпотентно, дубликаты отсекает upsert по id).
    if text:
        try:
            from . import trades as trades_svc
            await trades_svc.store_trades_from_log(text, host=host, session=session)
        except Exception as exc:
            log.warning("store_trades(bitok) on %s: %s", host, exc)
    started_at = float(session.get("started_at") or session.get("created_at") or 0)
    stats = bsvc.parse_entry_logs(text, since_ts=started_at)
    last_balance = stats.get("last_balance")

    update_fields: dict = {"last_log_at": time.time()}
    if last_balance is not None:
        update_fields["current_balance"] = float(last_balance)
    trades_log = stats.get("trades_total_log")
    if isinstance(trades_log, int):
        update_fields["trade_count_total"] = int(trades_log)
    pnl_log = stats.get("pnl_total_log")
    if isinstance(pnl_log, (int, float)):

        update_fields["pnl_accumulated"] = float(pnl_log)
        update_fields["last_pnl_total"] = 0.0
    try:
        await dao.update_session(session["_id"], **update_fields)
    except Exception:
        pass
    user = await dao.get_user(session["user_id"])
    lang = (user or {}).get("lang", "ru")
    symbol = session.get("symbol_mexc") or "BTC_USDT"
    name = html.escape(session.get("account_name") or "")

    cur_bal_for_stop = float(last_balance or session.get("current_balance") or 0)
    if await _check_zero_fee_remaining(bot, session, cur_bal_for_stop, lang, name):
        return

    # В режиме interval окна/сна нет — вход только по ×4 + ×2/15с, пауза 300с.
    if (session.get("btc_mode") or "imbalance") != "interval":
        if await _check_window(bot, session, stats):
            return

    kill = (stats.get("kill_switch") or "").lower()
    if kill == "rate_limit":
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_rate_limit", {"name": name})
        return
    if kill == "risk_control":
        await _finalize(bot, session, "risk",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_risk", {"name": name})
        return
    if kill == "drawdown":
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_drawdown", {"name": name})
        return
    if kill == "fee":
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_fee", {"name": name, "symbol": symbol})
        return
    if kill == "zero_fee_target":
        # Скрипт штатно выбрал заданную долю 0%-объёма (zero_fee_target_pct) и сам
        # остановился — это успешное завершение, а не ошибка.
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_zero_fee_target", {"name": name})
        return
    if kill == "balance_insufficient":
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_balance_insufficient",
                         {"name": name})
        return

    if kill:
        src = stats.get("kill_switch_src") or ""
        raw = stats.get("kill_switch_raw") or ""

        parts = [kill]
        if src and src != kill:
            parts[0] = f"{kill} @ {src}"
        if raw:
            parts.append(raw)
        reason_for_admin = " — ".join(parts)
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_tech",
                         {"name": name, "reason": reason_for_admin})
        return

    if _hit_target(session, stats):
        await _finalize(bot, session, "finished",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_finished",
                         {"name": name, "symbol": symbol})
        return

    last_log_at = float(session.get("last_log_at") or session.get("started_at") or 0)
    if stats.get("last_event_ts"):
        last_log_at = max(last_log_at, float(stats["last_event_ts"]))
    if last_log_at and (time.time() - last_log_at) > DEAD_LOG_SEC:
        log.warning("BTC dead-log session %s on %s — финалим как stopped",
                    session["_id"], host)
        await _finalize(bot, session, "stopped",
                         float(last_balance or session.get("current_balance") or 0),
                         lang, "session_stopped_other", {"name": name})
        await _report_admins(bot,
                               f"BTC-сессия {session['_id']} (host {host}) "
                               f"не пишет логи > {int(DEAD_LOG_SEC)}с — финализирована.")

async def _assign_queued_step() -> None:
    srv = await _pick_free_bitok_server()
    if not srv:
        return
    sess = await dao.claim_next_queued_btc_session(srv["host"])
    if not sess:
        return
    ok = await _start_btc_session(srv, sess)
    if not ok:
        
        await dao.release_claimed_session(sess["_id"])

async def _wake_sleeping_step() -> None:
    due = await dao.list_sleeping_btc_due(time.time())
    for s in due:
        try:
            await dao.wake_sleeping_btc_session(s["_id"])
            log.info("BTC %s woke up, status=queued", s["_id"])
        except Exception as exc:
            log.warning("BTC wake %s failed: %s", s.get("_id"), exc)

async def scheduler_btc_loop(bot: Bot) -> None:
    log.info("scheduler_btc_loop: start")
    while True:
        try:
            
            await _wake_sleeping_step()
            await _assign_queued_step()
            
            trading = [s for s in await dao.list_sessions_by_status("trading")
                       if s.get("kind") == "btc"]
            for s in trading:
                try:
                    await _monitor_session(bot, s)
                except Exception as exc:
                    log.warning("BTC monitor session=%s: %s", s.get("_id"), exc)
        except Exception as exc:
            log.exception("scheduler_btc_loop tick error: %s", exc)
        await asyncio.sleep(TICK_SEC)
