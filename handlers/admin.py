                  
import asyncio
import html
import io
import json
import time
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BufferedInputFile, CallbackQuery, Document,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

from ..config import settings
from ..db import dao
from ..i18n import t
from .. import keyboards as kb
from ..services import mexc, scheduler as scheduler_svc, scripts as scripts_svc, ssh
from ..services import scheduler_btc as scheduler_btc_svc
from ..services import config_builder
from ..services import trades as trades_svc
from ..ui import render

router = Router()

class AFSM(StatesGroup):
    wait_balance_target = State()
    wait_balance_amount = State()
    wait_frozen_target = State()
    wait_wallet = State()
    wait_token_config = State()
    wait_token_delete = State()
    wait_token_edit_pick = State()
    wait_token_edit_file = State()
    wait_script_replace = State()
    wait_mult = State()
    wait_pct_username = State()
    wait_pct_value = State()
    wait_stop_price = State()
    wait_max_balance_delta = State()
    wait_max_trades = State()
    wait_max_run_min = State()
    wait_reboot_interval_min = State()
    wait_trades_retention_min = State()
    wait_token_help_url = State()
    wait_freeze_per_trade = State()
    wait_btc_min_leverage = State()
    wait_btc_coll_pct = State()
    wait_btc_window_n = State()
    wait_btc_window_pct = State()
    wait_btc_rest = State()
    wait_btc_test_delay = State()
    wait_btc_sleep_init = State()
    wait_btc_sleep_up = State()
    wait_btc_sleep_down = State()
    wait_btc_sleep_min = State()
    wait_btc_pt_interval = State()
    wait_btc_interval_jitter = State()
    wait_btc_imb_ratio = State()
    wait_btc_sus_ratio = State()
    wait_btc_sus_sec = State()
    wait_btc_sus_jitter = State()
    wait_btc_min_strong = State()
    wait_btc_sess_leverage = State()
    wait_grant_stops = State()
    wait_server = State()
    wait_session_stop = State()
    wait_trade_user = State()
    wait_trade_target = State()
    wait_trade_leverage = State()
    wait_test_name = State()
    wait_test_cookie = State()
    wait_test_token = State()
    wait_test_leverage = State()
    wait_test_fee = State()
    wait_test_edit_tok = State()
    wait_test_edit_lev = State()
    wait_test_alert = State()
    wait_ref_min_withdraw = State()
    wait_ref_max_invites = State()
    wait_broadcast_min_profit = State()
    wait_broadcast_stopped_min_profit = State()
    wait_daily_digest_min = State()
    wait_ref_code_bonus = State()
    wait_ref_user_search = State()
    wait_split_default = State()
    wait_user_split_override = State()
    wait_users_search = State()
    wait_user_personal_split = State()
    wait_main_min_withdraw = State()
    wait_broadcast_msg = State()
    wait_broadcast_confirm = State()
    wait_rate_limit_cooldown = State()
    wait_rate_limit_grace = State()
    wait_pos_freq_delay = State()
    wait_warmup_url = State()
    wait_token_field_value = State()
    wait_token_concurrency = State()
    wait_token_tiers = State()
    wait_token_dynmax_base = State()
    wait_token_dynmax_solo = State()
    wait_stats_min_token = State()
    wait_hot_token_min_sessions = State()
    wait_hot_token_min_avg = State()
    wait_hot_token_cooldown = State()
    wait_bonus_amount = State()
    wait_bonus_max_uses = State()
    wait_coupon_amount = State()
    wait_coupon_max_uses = State()

def _check_admin(user_id: int) -> bool:
    return user_id in settings.admin_ids

async def _delete_user_message(msg: Message) -> None:
    try:
        await msg.delete()
    except Exception:
        pass

def _reboot_age_text(last_reboot: float) -> str:
    if not last_reboot:
        return "никогда"
    minutes = max(0, int((time.time() - float(last_reboot)) // 60))
    return f"{minutes} мин назад"

def _server_status_icon(status: str) -> str:
    if status == "OK":
        return "🟢"
    if status.startswith("FAIL"):
        return "🔴"
    return "🟡"

def _server_check_label(label: str) -> str:
    labels = {
        "ssh": "SSH",
        "workdir": "Рабочая папка",
        "script": "altaflipper.py",
        "ws": "mexc_private_ws.py",
        "requirements": "requirements.txt",
        "venv": ".venv",
        "venv_python": "Python в .venv",
        "imports": "Импорты requests/websocket/curl_cffi",
    }
    return labels.get(label, label)

def _server_check_report_lines(report: dict) -> list[str]:
    lines: list[str] = []
    for label, passed, message in report.get("checks", []):
        title = _server_check_label(label)
        if passed:
            lines.append(f"✅ {title}: обнаружено")
        else:
            details = f" ({html.escape(message)})" if message and message != "missing" else ""
            lines.append(f"❌ {title}: не найдено{details}")
    return lines

def _checked_age_text(checked_at: float) -> str:
    if not checked_at:
        return "ещё не проверялся"
    secs = max(0, int(time.time() - float(checked_at)))
    if secs < 60:
        return f"обновлён {secs} сек назад"
    mins = secs // 60
    if mins < 60:
        return f"обновлён {mins} мин назад"
    hours = mins // 60
    return f"обновлён {hours} ч назад"

def _signed_usd(amount: float) -> str:
    sign = "+" if amount >= 0 else "-"
    return f"{sign}${abs(amount):.2f}"

def _pnl_fmt(amount: float) -> str:
    """PNL для отчёта: '700', '-12.5', '0' (целое — без дробей)."""
    r = round(amount, 2)
    if r == int(r):
        return str(int(r))
    return f"{r:g}"

def _plural_sessions(n: int) -> str:
    n = abs(int(n))
    if 11 <= (n % 100) <= 14:
        return "сессий"
    last = n % 10
    if last == 1:
        return "сессия"
    if 2 <= last <= 4:
        return "сессии"
    return "сессий"

def _session_duration(session: dict, now: float) -> str:
    # Длительность считаем от ПЕРВОГО прокрута. first_started_at ставится один
    # раз и переживает сон/перезапуск (у BTC сон убивает скрипт и заново ставит
    # started_at — без этой метки длительность обнулялась бы каждый цикл сна).
    first = session.get("first_started_at")
    if first:
        started = float(first)
    else:
        # Сессия ещё ни разу не стартовала — пока в очереди показываем ноль.
        if session.get("status") in ("queued", "claiming"):
            return "00:00:00"
        started = float(session.get("started_at") or session.get("created_at") or now)
    dur_sec = max(0, int(now - started))
    h, rem = divmod(dur_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"

def _session_trade_windows(session: dict, now: float) -> tuple[int, int, int, int]:
    recent = []
    for ts in session.get("trade_events_recent") or []:
        try:
            value = float(ts)
        except (TypeError, ValueError):
            continue
        if now - value <= 3600:
            recent.append(value)
    total = int(session.get("trade_count_total") or 0)
    return (
        sum(1 for ts in recent if now - ts <= 60),
        sum(1 for ts in recent if now - ts <= 900),
        len(recent),
        total,
    )

ADMIN_TRADE_USERS_PAGE_SIZE = 6

def _load_badge(lang: str, count: int) -> str:

    if count == 0:
        return t(lang, "token_load_empty")
    if count >= 4:
        return t(lang, "token_load_high", n=count)
    return t(lang, "token_load_mid", n=count)

async def _refresh_account_balance(uid: int, acc: dict) -> dict:
    try:
        bal = await mexc.get_balance(acc["web_cookie"])
    except Exception:
        bal = -1.0
    if bal >= 0:
        await dao.update_account(uid, acc["idx"], balance=bal)
        acc = {**acc, "balance": bal}
    return acc

async def _refresh_accounts_balances(uid: int, accounts: list[dict]) -> list[dict]:
    if not accounts:
        return accounts
    return list(await asyncio.gather(
        *(_refresh_account_balance(uid, acc) for acc in accounts)
    ))

def _user_display(user: dict) -> str:
    username = user.get("username") or ""
    if username:
        return f"@{username}"
    return user.get("full_name") or str(user["user_id"])

def _kb_admin_trade_users(lang: str, users: list[dict], page: int, total: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for user in users:
        rows.append([InlineKeyboardButton(
            text=f"{_user_display(user)} | id {user['user_id']}",
            callback_data=f"adm_trade_user:{user['user_id']}",
        )])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_trade_users_pg:{page - 1}"))
    nav.append(InlineKeyboardButton(
        text=f"{page + 1}/{max(1, (total + ADMIN_TRADE_USERS_PAGE_SIZE - 1) // ADMIN_TRADE_USERS_PAGE_SIZE)}",
        callback_data="noop",
    ))
    if (page + 1) * ADMIN_TRADE_USERS_PAGE_SIZE < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_trade_users_pg:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🔎 Ввести @username / ID", callback_data="adm_trade_user_input")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _kb_admin_trade_accounts(lang: str, user_id: int, accounts: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for acc in accounts:
        status = acc.get("status") or "free"
        rows.append([InlineKeyboardButton(
            text=f"#{acc['idx']} {acc.get('name') or ''} | ${float(acc.get('balance') or 0):.2f} | {status}",
            callback_data=f"adm_trade_acc:{user_id}:{acc['idx']}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ К пользователям", callback_data="adm_trade_start")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _kb_admin_trade_tokens(lang: str, tokens_with_load: list[tuple[dict, str]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for tok, badge in tokens_with_load:
        rows.append([InlineKeyboardButton(
            text=f"{tok['symbol_mexc']} — {badge}",
            callback_data=f"adm_trade_tok:{tok['symbol_mexc']}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ К аккаунтам", callback_data="adm_trade_back_accounts")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _kb_admin_trade_confirm(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Запустить", callback_data="adm_trade_go")],
        [InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="admin")],
    ])

SERVERS_PAGE_SIZE = 5

def _build_servers_text(page_servers: list[dict], start_index: int,
                        total: int, page: int, pages: int) -> str:
    online = sum(1 for s in page_servers if not str(s.get("status") or "")
                 .upper().startswith("FAIL"))  # грубая оценка по странице
    head = f"🖥 <b>Серверы</b> · всего {total}"
    if pages > 1:
        head += f" · стр. {page + 1}/{pages}"
    lines = [head, ""]
    for i, s in enumerate(page_servers, start=start_index + 1):
        status = s.get("status") or "—"
        safe_status = html.escape(status)
        reboot_age = _reboot_age_text(float(s.get("last_reboot") or 0.0))
        checked_age = _checked_age_text(float(s.get("status_checked_at") or 0.0))
        icon = _server_status_icon(status)
        enabled = s.get("enabled", True)
        disabled_tag = "" if enabled else "  💤 <b>ОТКЛЮЧЁН</b>"
        lines.append(f"{icon} <b>#{i}</b> "
                     f"<code>{html.escape(s['user'])}@{html.escape(s['host'])}:{s['port']}</code>"
                     f"{disabled_tag}")
        lines.append(f"   {safe_status} <i>({checked_age})</i> · ребут: {reboot_age}")
    lines.append("")
    lines.append("Добавить: <code>host port user password</code>  ·  Удалить: <code>del host</code>")
    return "\n".join(lines)

async def _render_servers_screen(bot: Bot, user_id: int, lang: str, header: str = "",
                                 refresh: bool = False, page: int = 0) -> None:
    servers = await dao.list_servers(enabled_only=False)
    if refresh and servers:
        reports = await asyncio.gather(
            *(ssh.validate(s) for s in servers), return_exceptions=True,
        )
        now = time.time()
        for s, report in zip(servers, reports):
            status = f"FAIL: {report}" if isinstance(report, Exception) else report["status"]
            await dao.update_server(s["host"], status=status, status_checked_at=now)
            s["status"] = status
            s["status_checked_at"] = now

    total = len(servers)
    pages = max(1, (total + SERVERS_PAGE_SIZE - 1) // SERVERS_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    start = page * SERVERS_PAGE_SIZE
    page_servers = servers[start:start + SERVERS_PAGE_SIZE]
    text = _build_servers_text(page_servers, start, total, page, pages)
    if header:
        text = f"{header}\n\n{text}"
    await render(bot, user_id, text,
                 kb.kb_admin_servers(lang, page_servers, start, page, pages, bool(servers)))

_PROVISION_STEPS = ("ssh", "mkdir", "venv", "files", "pip", "verify")
_SYNC_STEPS = ("ssh", "files", "pip")
_STEP_LABELS = {
    "ssh": "SSH",
    "mkdir": "mkdir + папки",
    "venv": ".venv",
    "files": "Файлы (altaflipper.py, mexc_private_ws.py, requirements.txt)",
    "pip": "pip install -r requirements.txt",
    "verify": "Проверка импортов",
}
_STATUS_ICONS = {"pending": "⏸", "start": "⏳", "ok": "✅", "fail": "❌"}
_PROVISION_PIP_TIMEOUT_SEC = 600
_SYNC_PIP_TIMEOUT_SEC = 600

def _render_step_block(steps: tuple[str, ...], state: dict[str, tuple[str, str]]) -> str:
    lines: list[str] = []
    for step in steps:
        status, detail = state.get(step, ("pending", ""))
        icon = _STATUS_ICONS.get(status, "•")
        line = f"{icon} {_STEP_LABELS.get(step, step)}"
        if detail:
            line += f"\n     <i>{html.escape(detail[:240])}</i>"
        lines.append(line)
    return "\n".join(lines)

def _human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.1f} MB"

def _ago(ts: float) -> str:
    if not ts:
        return "никогда"
    secs = max(0, int(time.time() - float(ts)))
    if secs < 60:
        return f"{secs} сек назад"
    if secs < 3600:
        return f"{secs // 60} мин назад"
    if secs < 86400:
        return f"{secs // 3600} ч назад"
    return f"{secs // 86400} д назад"

def _scripts_overview_text() -> str:
    lines = ["📦 <b>Скрипты — последняя версия на боте</b>", ""]
    for name in scripts_svc.SCRIPT_FILES:
        meta = scripts_svc.info(name)
        if not meta:
            lines.append(f"📄 <b>{name}</b>")
            lines.append("   ⚠️ <i>не загружен</i>")
            lines.append("")
            continue
        sha = (meta.get("sha256") or "")[:10]
        size = _human_size(int(meta.get("size") or 0))
        ago = _ago(float(meta.get("uploaded_at") or 0.0))
        lines.append(f"📄 <b>{name}</b>")
        lines.append(f"   {size} · sha256 {sha}… · обновлён {ago}")
        lines.append("")
    if not scripts_svc.all_present():
        lines.append("⚠️ Пока не все файлы загружены — синхронизация и установка")
        lines.append("    на серверы недоступны.")
    else:
        lines.append("Эти файлы автоматически заливаются на новые серверы")
        lines.append("при добавлении. Для существующих — кнопки ниже.")
    return "\n".join(lines)

async def _run_provision_single(
    bot: Bot, user_id: int, lang: str, srv: dict,
    header: str, back_kb, recreate_venv: bool = True,
) -> bool:
    state: dict[str, tuple[str, str]] = {s: ("pending", "") for s in _PROVISION_STEPS}

    async def render_msg() -> None:
        text = f"{header}\n\n{_render_step_block(_PROVISION_STEPS, state)}"
        try:
            await render(bot, user_id, text, back_kb)
        except Exception:
            pass

    async def progress(step: str, status: str, detail: str = "") -> None:
        state[step] = (status, detail)
        await render_msg()

    await render_msg()
    try:
        await ssh.provision_server(srv, recreate_venv=recreate_venv,
                                   progress=progress,
                                   pip_timeout=_PROVISION_PIP_TIMEOUT_SEC)
        ok = True
    except Exception:
        ok = False

    report = await ssh.validate(srv)
    await dao.update_server(srv["host"], status=report["status"],
                            status_checked_at=time.time())

    footer = "\n\n" + ("✅ <b>Готово — сервер активен.</b>"
                       if ok else "❌ <b>Установка завершилась с ошибкой.</b>")
    footer += f"\n<i>Статус: {html.escape(report['status'])}</i>"
    final = f"{header}\n\n{_render_step_block(_PROVISION_STEPS, state)}{footer}"
    try:
        await render(bot, user_id, final, back_kb)
    except Exception:
        pass
    return ok

async def _run_on_all_servers(
    bot: Bot, user_id: int, lang: str, servers: list[dict],
    title: str, steps: tuple[str, ...], runner, back_kb,
) -> None:
    total = len(servers)
    rows: list[str] = []      
    cur_state: dict[str, tuple[str, str]] = {}
    cur_host = ""

    async def repaint(active_idx: int) -> None:
        parts = [f"🔧 <b>{title}</b>  ({active_idx}/{total})"]
        if cur_host and active_idx <= total:
            parts.append(f"\nСейчас: <b>{html.escape(cur_host)}</b>")
            parts.append(_render_step_block(steps, cur_state))
        if rows:
            parts.append("\n<b>Итоги:</b>")
            parts.extend(rows)
        try:
            await render(bot, user_id, "\n".join(parts), back_kb)
        except Exception:
            pass

    for i, srv in enumerate(servers, 1):
        cur_host = srv["host"]
        cur_state = {s: ("pending", "") for s in steps}

        async def progress(step: str, status: str, detail: str = "",
                           _i: int = i) -> None:
            cur_state[step] = (status, detail)
            await repaint(_i)

        await repaint(i)
        t0 = time.time()
        try:
            await runner(srv, progress)
            dt = time.time() - t0
            rows.append(f"✅ {html.escape(cur_host)}  ({dt:.1f}с)")
        except Exception as exc:
            dt = time.time() - t0
            rows.append(f"❌ {html.escape(cur_host)}  ({dt:.1f}с): "
                        f"{html.escape(str(exc)[:120])}")

        try:
            report = await ssh.validate(srv)
            await dao.update_server(srv["host"], status=report["status"],
                                    status_checked_at=time.time())
        except Exception:
            pass

    cur_host = ""
    cur_state = {}
    ok_count = sum(1 for r in rows if r.startswith("✅"))
    final = (f"🔧 <b>{title} — завершено</b>  ({ok_count}/{total} OK)\n\n"
             + "\n".join(rows))
    try:
        await render(bot, user_id, final, back_kb)
    except Exception:
        pass

@router.callback_query(F.data == "admin")
async def on_admin(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True)
        return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")

    servers = await dao.list_servers()
    active_sessions = await dao.list_sessions_by_status("trading", "queued", "claiming")
    users = await dao.list_users()
    open_reg = await dao.get_open_registration()

    summary = (
        f"{t(lang, 'admin_menu')}\n\n"
        f"🖥 Серверов: <b>{len(servers)}</b>\n"
        f"📊 Активных сессий: <b>{len(active_sessions)}</b>\n"
        f"👤 Пользователей: <b>{len(users)}</b>"
    )
    await render(bot, cb.from_user.id, summary, kb.kb_admin(lang, open_reg))
    await cb.answer()

@router.callback_query(F.data == "adm_open_reg_toggle")
async def on_adm_open_reg_toggle(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    cur = await dao.get_open_registration()
    await dao.set_open_registration(not cur)
    await cb.answer(("✅ Включена" if not cur else "🔒 Выключена"), show_alert=False)
    await on_admin(cb, bot, state)

async def _render_admin_trade_users_page(bot: Bot, admin_id: int, page: int) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    users, total = await dao.list_users_page(
        page * ADMIN_TRADE_USERS_PAGE_SIZE,
        ADMIN_TRADE_USERS_PAGE_SIZE,
    )
    lines = [
        "▶️ <b>Включить торговлю на аккаунте</b>",
        "",
        "Выберите пользователя или введите @username / ID.",
    ]
    await render(
        bot,
        admin_id,
        "\n".join(lines),
        _kb_admin_trade_users(lang, users, page, total),
    )

async def _render_admin_trade_accounts(bot: Bot, admin_id: int, target_user_id: int,
                                       state: FSMContext | None = None) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    target = await dao.get_user(target_user_id)
    if not target:
        await render(bot, admin_id, "❌ Пользователь не найден.", kb.kb_back_admin(lang))
        return
    if state is not None:
        await state.update_data(target_user_id=target_user_id)
    accounts = await _refresh_accounts_balances(
        target_user_id,
        await dao.list_accounts(target_user_id),
    )
    header = (
        f"👤 Пользователь: <b>{html.escape(_user_display(target))}</b> ({target_user_id})\n"
        f"Депозит: ${float(target.get('deposit_free') or 0):.2f} свободно / "
        f"${float(target.get('deposit_frozen') or 0):.2f} заморожено\n\n"
        "Выберите аккаунт:"
    )
    if not accounts:
        await render(bot, admin_id, header + "\n\nУ пользователя нет аккаунтов.",
                     _kb_admin_trade_accounts(lang, target_user_id, []))
        return
    await render(bot, admin_id, header, _kb_admin_trade_accounts(lang, target_user_id, accounts))

async def _render_admin_trade_tokens(bot: Bot, admin_id: int, state: FSMContext) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    data = await state.get_data()
    target_user_id = int(data.get("target_user_id") or 0)
    account_idx = int(data.get("account_idx") or 0)
    target = await dao.get_user(target_user_id)
    acc = await dao.get_account(target_user_id, account_idx)
    if not target or not acc:
        await render(bot, admin_id, "❌ Пользователь или аккаунт не найден.", kb.kb_back_admin(lang))
        return
    acc = await _refresh_account_balance(target_user_id, acc)
    tokens = await dao.list_tokens()
    load = await dao.token_load()
    rows = []
    for tok in tokens:
        cnt = load.get(tok["symbol_mexc"], 0)
        rows.append((tok, _load_badge(lang, cnt)))
    text = (
        f"👤 Пользователь: <b>{html.escape(_user_display(target))}</b>\n"
        f"Аккаунт: <b>{html.escape(acc.get('name') or '')}</b>\n"
        f"Баланс в базе: ${float(acc.get('balance') or 0):.2f}\n\n"
        "Выберите токен:"
    )
    await render(bot, admin_id, text, _kb_admin_trade_tokens(lang, rows))

@router.callback_query(F.data == "adm_trade_start")
async def on_adm_trade_start(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    await _render_admin_trade_users_page(bot, cb.from_user.id, 0)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_trade_users_pg:"))
async def on_adm_trade_users_pg(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    page = int(cb.data.split(":", 1)[1])
    await _render_admin_trade_users_page(bot, cb.from_user.id, page)
    await cb.answer()

@router.callback_query(F.data == "adm_trade_user_input")
async def on_adm_trade_user_input(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_trade_user)
    await render(bot, cb.from_user.id, "Введите @username или Telegram ID пользователя:",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_trade_user)
async def on_adm_trade_user_message(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    await _delete_user_message(msg)
    raw = (msg.text or "").strip()
    target = None
    if raw.lstrip("-").isdigit():
        target = await dao.get_user(int(raw))
    elif raw:
        target = await dao.get_user_by_username(raw)
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    if not target:
        await render(bot, msg.from_user.id, "❌ Пользователь не найден.", kb.kb_back_admin(lang))
        return
    await _render_admin_trade_accounts(bot, msg.from_user.id, int(target["user_id"]), state)

@router.callback_query(F.data.startswith("adm_trade_user:"))
async def on_adm_trade_user(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    target_user_id = int(cb.data.split(":", 1)[1])
    await _render_admin_trade_accounts(bot, cb.from_user.id, target_user_id, state)
    await cb.answer()

@router.callback_query(F.data == "adm_trade_back_accounts")
async def on_adm_trade_back_accounts(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    data = await state.get_data()
    target_user_id = int(data.get("target_user_id") or 0)
    if target_user_id:
        await _render_admin_trade_accounts(bot, cb.from_user.id, target_user_id, state)
    else:
        await _render_admin_trade_users_page(bot, cb.from_user.id, 0)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_trade_acc:"))
async def on_adm_trade_acc(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    _, uid_s, idx_s = cb.data.split(":")
    target_user_id = int(uid_s)
    account_idx = int(idx_s)
    acc = await dao.get_account(target_user_id, account_idx)
    if not acc:
        await cb.answer("Аккаунт не найден.", show_alert=True); return
    status = acc.get("status") or "free"
    if status == "blocked":
        await cb.answer("Аккаунт заблокирован.", show_alert=True); return
    if status != "free":
        await cb.answer("Аккаунт не свободен.", show_alert=True); return
    await state.update_data(target_user_id=target_user_id, account_idx=account_idx)
    await _render_admin_trade_tokens(bot, cb.from_user.id, state)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_trade_tok:"))
async def on_adm_trade_tok(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    sym = cb.data.split(":", 1)[1]
    data = await state.get_data()
    target_user_id = int(data.get("target_user_id") or 0)
    account_idx = int(data.get("account_idx") or 0)
    target = await dao.get_user(target_user_id)
    acc = await dao.get_account(target_user_id, account_idx)
    if not target or not acc:
        await cb.answer("Пользователь или аккаунт не найден.", show_alert=True); return
    acc = await _refresh_account_balance(target_user_id, acc)
    bal = float(acc.get("balance") or 0)

    has_referrer = bool(target.get("referrer_user_id"))
    our_pct, _user_pct, ref_pct = await dao.get_effective_split_for_trader(target_user_id)
    pct = our_pct + (ref_pct if has_referrer else 0.0)
    free_deposit = float(target.get("deposit_free") or 0)
    max_target = bal + (free_deposit * 100.0 / pct) if pct > 0 else bal
    min_target = bal if bal <= 0 else bal + 10.0

    if max_target < min_target:
        need = (min_target - bal) * pct / 100.0
        await render(bot, cb.from_user.id,
                     f"❌ Недостаточно свободного депозита у пользователя.\n\n"
                     f"Пользователь: <b>{html.escape(_user_display(target))}</b>\n"
                     f"Аккаунт: <b>{html.escape(acc.get('name') or '')}</b>\n"
                     f"Текущий баланс: ${bal:.2f}\n"
                     f"Свободный депозит: ${free_deposit:.2f}\n"
                     f"Нужно как минимум: ${need:.2f} (под цель +$10 при залоге {pct:.0f}%).\n\n"
                     f"Разморозьте средства через 🔒 Заморож. баланс.",
                     kb.kb_back_admin(lang))
        await state.clear()
        await cb.answer()
        return

    await state.update_data(symbol=sym, balance=bal, min_t=min_target, max_t=max_target,
                            collateral_pct=pct)
    await state.set_state(AFSM.wait_trade_target)
    text = (
        f"👤 Пользователь: <b>{html.escape(_user_display(target))}</b>\n"
        f"Аккаунт: <b>{html.escape(acc.get('name') or '')}</b>\n"
        f"Токен: <b>{html.escape(sym)}</b>\n\n"
        f"{t(lang, 'start_ask_target', balance=f'{bal:.2f}', min=f'{min_target:.2f}', max=f'{max_target:.2f}')}"
    )
    await render(bot, cb.from_user.id, text, kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_trade_target)
async def on_adm_trade_target(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        target_balance = float((msg.text or "").replace(",", "."))
    except ValueError:
        target_balance = -1.0
    data = await state.get_data()
    mn = float(data.get("min_t") or 0)
    mx = float(data.get("max_t") or 0)
    if target_balance < mn or target_balance > mx:
        await render(bot, msg.from_user.id,
                     t(lang, "start_target_invalid", min=f"{mn:.2f}", max=f"{mx:.2f}"),
                     kb.kb_back_admin(lang))
        return
    await state.update_data(target=target_balance)

    target_user_id = int(data.get("target_user_id") or 0)
    account_idx = int(data.get("account_idx") or 0)
    acc = await dao.get_account(target_user_id, account_idx)
    if not acc:
        await render(bot, msg.from_user.id, "❌ Аккаунт не найден.", kb.kb_back_admin(lang))
        return
    max_lev = await mexc.get_leverage_limit(acc["web_cookie"], data["symbol"])
    if max_lev <= 0:
        max_lev = 200
    await state.update_data(max_lev=max_lev)
    await state.set_state(AFSM.wait_trade_leverage)
    await render(bot, msg.from_user.id, t(lang, "start_ask_leverage", min=1, max=max_lev),
                 kb.kb_back_admin(lang))

@router.message(AFSM.wait_trade_leverage)
async def on_adm_trade_leverage(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        leverage = int(msg.text or "0")
    except ValueError:
        leverage = 0
    data = await state.get_data()
    max_lev = int(data.get("max_lev") or 0)
    if leverage < 1 or leverage > max_lev:
        await render(bot, msg.from_user.id, t(lang, "start_leverage_invalid"), kb.kb_back_admin(lang))
        return
    await state.update_data(leverage=leverage)

    target_user_id = int(data.get("target_user_id") or 0)
    account_idx = int(data.get("account_idx") or 0)
    target_user = await dao.get_user(target_user_id)
    acc = await dao.get_account(target_user_id, account_idx)
    if not target_user or not acc:
        await render(bot, msg.from_user.id, "❌ Пользователь или аккаунт не найден.", kb.kb_back_admin(lang))
        return
    bal = float(data["balance"])
    target_balance = float(data["target"])
    pct = float(data["collateral_pct"])
    freeze = round(max(0.0, target_balance - bal) * pct / 100.0, 2)
    await state.update_data(freeze=freeze)
    text = (
        "🧾 <b>Подтвердите запуск:</b>\n"
        f"Пользователь: <b>{html.escape(_user_display(target_user))}</b> ({target_user_id})\n"
        f"Аккаунт: <b>{html.escape(acc.get('name') or '')}</b>\n"
        f"Токен: <b>{html.escape(data['symbol'])}</b>\n"
        f"Баланс: ${bal:.2f}\n"
        f"Цель: ${target_balance:.2f}\n"
        f"Плечо: {leverage}x\n"
        f"Заморозка депозита: ${freeze:.2f}"
    )
    await render(bot, msg.from_user.id, text, _kb_admin_trade_confirm(lang))

@router.callback_query(F.data == "adm_trade_go")
async def on_adm_trade_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    data = await state.get_data()
    target_user_id = int(data.get("target_user_id") or 0)
    account_idx = int(data.get("account_idx") or 0)
    target_user = await dao.get_user(target_user_id)
    acc = await dao.get_account(target_user_id, account_idx)
    if not target_user or not acc:
        await cb.answer("Пользователь или аккаунт не найден.", show_alert=True); return
    if acc.get("status") == "blocked":
        await cb.answer("Аккаунт заблокирован.", show_alert=True); return
    if acc.get("status") != "free":
        await cb.answer("Аккаунт не свободен.", show_alert=True); return

    freeze = float(data.get("freeze") or 0)
    free = float(target_user.get("deposit_free") or 0)
    if free < freeze:
        await render(
            bot,
            cb.from_user.id,
            f"❌ У пользователя недостаточно депозита.\nНужно: ${freeze:.2f}\nЕсть: ${free:.2f}",
            kb.kb_back_admin(lang),
        )
        await cb.answer()
        return

    await render(bot, cb.from_user.id, t(lang, "start_probe_running"), kb.kb_back_admin(lang))
    await cb.answer()
    _test_delay = await dao.get_btc_test_order_delay_sec()
    probe = await mexc.preflight(acc["web_cookie"], data["symbol"], int(data["leverage"]))
    if _test_delay:
        await asyncio.sleep(_test_delay)
    if not probe["ok"]:
        reason = probe["reason"]
        api_msg = (probe.get("message") or "").strip()
        if reason == "risk":
            await dao.update_account(target_user_id, acc["idx"], status="risk")
            text = t(lang, "start_probe_fail_risk", name=html.escape(acc["name"]))
        elif reason == "fee":
            text = t(lang, "start_probe_fail_fee", symbol=data["symbol"])
        elif reason == "rate_limit":
            text = t(lang, "start_probe_fail_rate_limit", symbol=data["symbol"])
        elif reason == "leverage":
            text = t(lang, "start_probe_fail_leverage",
                     lev=int(data["leverage"]), symbol=data["symbol"])
        elif reason == "no_balance":
            need = float(probe.get("required") or 0)
            have = await mexc.get_balance(acc["web_cookie"])
            have_str = f"{have:.2f}" if have >= 0 else "0.00"
            text = t(lang, "start_insufficient_balance",
                     have=have_str, need=f"{need:.2f}")
        else:
            text = t(lang, "start_probe_fail_other", message=html.escape(api_msg or "—"))
        await state.clear()
        await render(bot, cb.from_user.id, text, kb.kb_back_admin(lang))
        return

    await dao.adjust_deposit(target_user_id, free_delta=-freeze, frozen_delta=+freeze)
    bal = float(data["balance"])
    target_balance = float(data["target"])
    session_doc = await dao.create_session({
        "user_id": target_user_id,
        "account_idx": acc["idx"],
        "account_name": acc["name"],
        "web_cookie": acc["web_cookie"],
        "symbol_mexc": data["symbol"],
        "leverage": int(data["leverage"]),
        "start_balance": bal,
        "target_balance": target_balance,
        "target_profit": max(0.0, target_balance - bal),
        "current_balance": bal,
        "freeze_amount": freeze,
    })
    await dao.update_account(target_user_id, acc["idx"], status="trading")
    await queue.enqueue_ready(session_doc["_id"])

    await state.clear()
    text = (
        "✅ Сессия создана и поставлена в очередь.\n\n"
        f"Пользователь: <b>{html.escape(_user_display(target_user))}</b> ({target_user_id})\n"
        f"Аккаунт: <b>{html.escape(acc.get('name') or '')}</b>\n"
        f"Токен: <b>{html.escape(data['symbol'])}</b>"
    )
    await render(bot, cb.from_user.id, text, kb.kb_back_admin(lang))

# ═══════════════════════ ТЕСТОВАЯ ТОРГОВЛЯ ════════════════════════════════
# Тест-аккаунты (под служебным dao.TEST_USER_ID, флаг is_test) торгуют на
# серверах как обычные сессии, но с freeze_amount=0 (депозит не трогается) и
# type='test' у сделок. PnL — без учёта комиссии; проекция — по макс-объёму.

def _token_pos_limits(token: Optional[dict]) -> tuple[float, float]:
    tr = ((token or {}).get("default_config") or {}).get("trading") or {}
    return float(tr.get("position_min_usd") or 0), float(tr.get("position_max_usd") or 0)


def _test_preflight_error(probe: dict) -> str:
    """Человекочитаемое объяснение, почему preflight не пустил тест-аккаунт.
    probe — результат mexc.preflight (reason + доп. поля)."""
    reason = str(probe.get("reason") or "")
    raw = html.escape(str(probe.get("message") or "")[:200])
    if reason == "no_balance":
        need = float(probe.get("required") or 0)
        return (f"💸 <b>Недостаточно средств на аккаунте</b> для минимального "
                f"пробного ордера. Нужно ~${need:.2f}. Пополните аккаунт MEXC.")
    if reason in ("leverage", "leverage_region"):
        lim = int(probe.get("limit") or 0)
        return ("⚙️ <b>Плечо не принято биржей.</b>"
                + (f" Максимум для этого аккаунта: <b>{lim}x</b> — поставьте его "
                   "кнопкой «✏️ Плечо»." if lim > 0 else " Уменьшите плечо."))
    if reason == "risk":
        return ("🚫 <b>Аккаунт под риск-контролем MEXC</b> — открытие фьючерсов "
                "ограничено. Пройдите верификацию/снимите ограничение в MEXC.")
    if reason in ("token_expired",):
        return ("🔑 <b>web_cookie протух.</b> Обновите его кнопкой «✏️ …» "
                "(пересоздайте аккаунт с новым cookie).")
    if reason == "rate_limit":
        return "⏱ <b>Слишком частые запросы к MEXC.</b> Подождите минуту и повторите."
    if reason == "pos_freq":
        return ("🐢 <b>Лимит частоты открытия позиций.</b> Это временно, "
                "повторите старт через минуту.")
    if reason == "token":
        return f"❌ <b>Биржа отклонила ордер.</b>\n<code>{raw or '—'}</code>"
    return (f"❌ Причина: <code>{html.escape(reason or 'unknown')}</code>"
            + (f"\n<code>{raw}</code>" if raw else ""))


def _per_hour(pnl: float, active_sec: float) -> Optional[float]:
    """$/час по реальному времени торговли. None, если активного времени почти
    нет (меньше минуты) — иначе деление раздувает цифру."""
    if active_sec < 60:
        return None
    return pnl / (active_sec / 3600.0)


def _ph_str(pnl: float, active_sec: float) -> str:
    v = _per_hour(pnl, active_sec)
    return _signed_usd(v) if v is not None else "—"


async def _render_admin_test(bot: Bot, admin_id: int) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    accounts = await dao.list_test_accounts()
    bd = await trades_svc.test_breakdown(24 * 3600)
    by_acc = bd.get("by_account") or {}
    active = await dao.test_active_seconds(24 * 3600)
    tot = bd.get("totals") or {}

    lines = ["🧪 <b>Тестовая торговля</b>",
             "<i>Торгуем по min-объёму, PnL без учёта комиссии. "
             "Факт = по min · проекция = если бы по max.</i>", ""]
    n_trading = sum(1 for a in accounts if a.get("status") == "trading")
    lines.append(f"Аккаунтов: <b>{len(accounts)}</b> · в работе: <b>{n_trading}</b>")
    if tot.get("trades"):
        lines.append(
            f"За 24ч: факт {_signed_usd(tot['pnl'])} → проекция "
            f"<b>{_signed_usd(tot['pnl_proj'])}</b> · "
            f"{tot['trades']} сд · комиссия {_signed_usd(-tot['commission'])}"
        )
    lines.append("")
    if not accounts:
        lines.append("Аккаунтов нет — добавьте первый кнопкой ➕.")
    else:
        # Макс. объём каждого токена (position_max_usd из конфига) — в строку аккаунта.
        max_cache: dict[str, float] = {}
        for acc in accounts:
            s = acc.get("symbol_mexc")
            if s and s not in max_cache:
                _, max_cache[s] = _token_pos_limits(await dao.get_token(s))
        for acc in accounts:
            name = acc.get("name", "?")
            dot = "🟢" if acc.get("status") == "trading" else "⚪️"
            sym = acc.get("symbol_mexc") or "—"
            pmax = max_cache.get(acc.get("symbol_mexc"), 0.0)
            max_s = f" · max ${pmax:g}" if pmax > 0 else ""
            st = by_acc.get(name) or {}
            secs = active.get(name, 0.0)
            if st.get("trades"):
                lines.append(
                    f"{dot} <b>{html.escape(name)}</b> · {html.escape(sym)}{max_s}\n"
                    f"   24ч: факт {_signed_usd(st['pnl'])} → проекция "
                    f"<b>{_signed_usd(st['pnl_proj'])}</b> · {st['trades']}сд · "
                    f"{_ph_str(st['pnl'], secs)}/ч"
                )
            else:
                lines.append(f"{dot} <b>{html.escape(name)}</b> · {html.escape(sym)}{max_s} "
                             f"<i>— нет сделок за 24ч</i>")
    await render(bot, admin_id, "\n".join(lines), kb.kb_admin_test(lang, accounts))


@router.callback_query(F.data == "adm_test")
async def on_adm_test(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    await _render_admin_test(bot, cb.from_user.id)
    await cb.answer()


async def _render_test_account(bot: Bot, admin_id: int, idx: int) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    acc = await dao.get_test_account(idx)
    if not acc:
        await _render_admin_test(bot, admin_id)
        return
    name = acc.get("name", "?")
    sym = acc.get("symbol_mexc") or "—"
    lev = int(acc.get("leverage") or 0)
    token = await dao.get_token(sym) if acc.get("symbol_mexc") else None
    pmin, pmax = _token_pos_limits(token)
    trading = acc.get("status") == "trading"
    dot = "🟢 торгует" if trading else "⚪️ остановлен"

    maxs = f"max ${pmax:g}" if pmax > 0 else "max —"
    lines = [
        f"{'🟢' if trading else '⚪️'} <b>{html.escape(name)}</b> · "
        f"{html.escape(sym)} · ×{lev}",
        f"<i>{dot} · торгуем минимумом · проекция по {maxs} · PnL без комиссии</i>",
    ]

    def _ph(pnl: float, secs: float) -> str:
        v = _per_hour(pnl, secs)
        return f"{_signed_usd(v)}/ч" if v is not None else "—/ч"

    # По окнам: факт (pnl, $/ч), проекция (pnl, $/ч), комиссия.
    for label, win in (("1 час", 3600), ("3 часа", 3 * 3600), ("24 часа", 24 * 3600)):
        bd = await trades_svc.test_breakdown(win)
        st = (bd.get("by_account") or {}).get(name) or {}
        secs = (await dao.test_active_seconds(win)).get(name, 0.0)
        if not st.get("trades"):
            lines.append(f"\n⏱ <b>{label}</b> — <i>нет сделок</i>")
            continue
        lines += [
            f"\n⏱ <b>{label}</b> · {st['trades']} сд",
            f"   Факт: {_signed_usd(st['pnl'])} · {_ph(st['pnl'], secs)}",
            f"   Проекция: {_signed_usd(st['pnl_proj'])} · {_ph(st['pnl_proj'], secs)}",
            f"   Комиссия: {_signed_usd(-st['commission'])}",
        ]

    # Итог за сессию (всё время аккаунта).
    bd_all = await trades_svc.test_breakdown(0)
    sa = (bd_all.get("by_account") or {}).get(name) or {}
    if sa.get("trades"):
        lines += [
            "",
            f"<b>За сессию</b> ({sa['trades']} сд · win-rate {sa['win_rate']:.0f}%):",
            f"   PnL факт: <b>{_signed_usd(sa['pnl'])}</b> · "
            f"проекция <b>{_signed_usd(sa['pnl_proj'])}</b>",
            f"   Отдали на комиссию: <b>{_signed_usd(-sa['commission'])}</b>",
        ]
    await render(bot, admin_id, "\n".join(lines), kb.kb_admin_test_account(lang, acc))


@router.callback_query(F.data.startswith("adm_test_acc:"))
async def on_adm_test_acc(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    await _render_test_account(bot, cb.from_user.id, idx)
    await cb.answer()


# ── Доходность токенов ($/час, факт + проекция) ───────────────────────────
@router.callback_query(F.data.startswith("adm_test_tok:"))
async def on_adm_test_tok(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    win_key = cb.data.split(":", 1)[1]
    win_map = {k: sec for k, _, sec in kb.TEST_WINDOWS}
    label_map = {k: lbl for k, lbl, _ in kb.TEST_WINDOWS}
    win = win_map.get(win_key, 24 * 3600)
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")

    bd = await trades_svc.test_breakdown(win)
    by_tok = bd.get("by_token") or {}
    # $/час по токену = PnL ÷ суммарные часы торговли аккаунтов на этом токене.
    active_acc = await dao.test_active_seconds(win)
    accounts = await dao.list_test_accounts()
    tok_secs: dict[str, float] = {}
    for a in accounts:
        sym = a.get("symbol_mexc")
        if sym:
            tok_secs[sym] = tok_secs.get(sym, 0.0) + active_acc.get(a.get("name"), 0.0)
    # Максимальный объём токена (position_max_usd из его конфига) — рядом со статой.
    tok_max: dict[str, float] = {}
    for sym in by_tok:
        _, pmax = _token_pos_limits(await dao.get_token(sym))
        tok_max[sym] = pmax

    lines = [f"📈 <b>Доходность токенов · {label_map.get(win_key, '')}</b>",
             "<i>средний доход в час · факт и проекция по max-объёму</i>", ""]
    if not by_tok:
        lines.append("Сделок за период нет.")
    else:
        lines.append("<code>Токен      Сд   Факт$/ч  Проек$/ч     Max$</code>")
        for sym, st in by_tok.items():
            secs = tok_secs.get(sym, 0.0)
            ph_f = _per_hour(st["pnl"], secs)
            ph_p = _per_hour(st["pnl_proj"], secs)
            f_s = (f"{ph_f:+.2f}") if ph_f is not None else "—"
            p_s = (f"{ph_p:+.2f}") if ph_p is not None else "—"
            mx = tok_max.get(sym, 0.0)
            mx_s = f"{mx:g}" if mx > 0 else "—"
            lines.append(f"<code>{sym:<9} {st['trades']:>3}  {f_s:>7}  {p_s:>8}  {mx_s:>7}</code>")
        lines.append("")
        lines.append("<i>$/ч = PnL ÷ часы торговли. Проекция = факт × max/объём. "
                     "Max$ — макс. объём токена из конфига.</i>")
    await render(bot, cb.from_user.id, "\n".join(lines),
                 kb.kb_admin_test_tokens(lang, win_key))
    await cb.answer()


# ── Добавление тест-аккаунта ──────────────────────────────────────────────
@router.callback_query(F.data == "adm_test_add")
async def on_adm_test_add(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_test_name)
    await render(bot, cb.from_user.id,
                 "➕ <b>Новый тест-аккаунт</b>\n\nВведите название (метку) аккаунта:",
                 kb.kb_back_admin_test(lang))
    await cb.answer()


@router.message(AFSM.wait_test_name)
async def on_test_name(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await _delete_user_message(msg)
    name = (msg.text or "").strip()
    if not name:
        await render(bot, msg.from_user.id, "❌ Пустое название.", kb.kb_back_admin_test(lang)); return
    await state.update_data(test_name=name)
    await state.set_state(AFSM.wait_test_cookie)
    await render(bot, msg.from_user.id,
                 f"Аккаунт: <b>{html.escape(name)}</b>\n\n"
                 "Пришлите <b>web_cookie</b> (строка авторизации MEXC):",
                 kb.kb_back_admin_test(lang))


@router.message(AFSM.wait_test_cookie)
async def on_test_cookie(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    cookie = (msg.text or "").strip()
    await _delete_user_message(msg)
    if not cookie:
        await render(bot, msg.from_user.id, "❌ Пустой cookie.", kb.kb_back_admin_test(lang)); return
    await state.update_data(test_cookie=cookie)
    await state.set_state(AFSM.wait_test_token)
    tokens = await dao.list_tokens(enabled_only=True)
    rows = [[InlineKeyboardButton(text=tok["symbol_mexc"],
                                  callback_data=f"adm_test_pick_tok:{tok['symbol_mexc']}")]
            for tok in tokens]
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_test")])
    await render(bot, msg.from_user.id, "Выберите токен для торговли:",
                 InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("adm_test_pick_tok:"))
async def on_test_pick_tok(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    if await state.get_state() != AFSM.wait_test_token.state:
        await cb.answer(); return
    sym = cb.data.split(":", 1)[1]
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    data = await state.get_data()
    cookie = data.get("test_cookie") or ""
    max_lev = await mexc.get_leverage_limit(cookie, sym)
    if max_lev <= 0:
        max_lev = 200
    await state.update_data(test_symbol=sym, test_max_lev=max_lev)
    await state.set_state(AFSM.wait_test_leverage)
    await render(bot, cb.from_user.id,
                 f"Токен: <b>{html.escape(sym)}</b>\n\n"
                 f"Введите плечо (1–{max_lev}):", kb.kb_back_admin_test(lang))
    await cb.answer()


@router.message(AFSM.wait_test_leverage)
async def on_test_leverage(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await _delete_user_message(msg)
    data = await state.get_data()
    try:
        lev = int(msg.text or "0")
    except ValueError:
        lev = 0
    max_lev = int(data.get("test_max_lev") or 200)
    if lev < 1 or lev > max_lev:
        await render(bot, msg.from_user.id, f"❌ Плечо должно быть 1–{max_lev}.",
                     kb.kb_back_admin_test(lang)); return
    await state.update_data(test_leverage=lev)
    await state.set_state(AFSM.wait_test_fee)
    await render(bot, msg.from_user.id,
                 "Введите taker-комиссию аккаунта в % (напр. <code>0.02</code>). "
                 "Нужна только для оценки уплаченной комиссии в статистике. "
                 "<code>0</code> — если хотите без оценки:",
                 kb.kb_back_admin_test(lang))


@router.message(AFSM.wait_test_fee)
async def on_test_fee(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        fee_pct = float((msg.text or "0").replace(",", "."))
    except ValueError:
        fee_pct = -1.0
    if fee_pct < 0:
        await render(bot, msg.from_user.id, "❌ Неверное число.", kb.kb_back_admin_test(lang)); return
    data = await state.get_data()
    acc = await dao.create_test_account(
        name=data["test_name"], web_cookie=data["test_cookie"],
        symbol_mexc=data["test_symbol"], leverage=int(data["test_leverage"]),
        taker_fee=fee_pct / 100.0,
    )
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Тест-аккаунт <b>{html.escape(acc['name'])}</b> добавлен.",
                 kb.kb_admin_test_account(lang, acc))


# ── Редактирование токена / плеча ─────────────────────────────────────────
@router.callback_query(F.data.startswith("adm_test_edit_tok:"))
async def on_adm_test_edit_tok(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_test_account(idx)
    if not acc:
        await cb.answer("Не найден.", show_alert=True); return
    if acc.get("status") == "trading":
        await cb.answer("Сначала остановите аккаунт.", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await state.update_data(test_edit_idx=idx)
    await state.set_state(AFSM.wait_test_edit_tok)
    tokens = await dao.list_tokens(enabled_only=True)
    rows = [[InlineKeyboardButton(text=tok["symbol_mexc"],
                                  callback_data=f"adm_test_settok:{tok['symbol_mexc']}")]
            for tok in tokens]
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data=f"adm_test_acc:{idx}")])
    await render(bot, cb.from_user.id, "Выберите новый токен:",
                 InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()


@router.callback_query(F.data.startswith("adm_test_settok:"))
async def on_adm_test_settok(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    data = await state.get_data()
    idx = int(data.get("test_edit_idx") or -1)
    await dao.update_test_account(idx, symbol_mexc=sym)
    await state.clear()
    await _render_test_account(bot, cb.from_user.id, idx)
    await cb.answer("✅ Токен обновлён")


@router.callback_query(F.data.startswith("adm_test_edit_lev:"))
async def on_adm_test_edit_lev(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_test_account(idx)
    if not acc:
        await cb.answer("Не найден.", show_alert=True); return
    if acc.get("status") == "trading":
        await cb.answer("Сначала остановите аккаунт.", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await state.update_data(test_edit_idx=idx)
    await state.set_state(AFSM.wait_test_edit_lev)
    await render(bot, cb.from_user.id, "Введите новое плечо:", kb.kb_back_admin_test(lang))
    await cb.answer()


@router.message(AFSM.wait_test_edit_lev)
async def on_test_edit_lev_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    admin = await dao.get_user(msg.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await _delete_user_message(msg)
    data = await state.get_data()
    idx = int(data.get("test_edit_idx") or -1)
    try:
        lev = int(msg.text or "0")
    except ValueError:
        lev = 0
    if lev < 1:
        await render(bot, msg.from_user.id, "❌ Неверное плечо.", kb.kb_back_admin_test(lang)); return
    await dao.update_test_account(idx, leverage=lev)
    await state.clear()
    await _render_test_account(bot, msg.from_user.id, idx)


# ── Удаление ──────────────────────────────────────────────────────────────
@router.callback_query(F.data.startswith("adm_test_del:"))
async def on_adm_test_del(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_test_account(idx)
    if not acc:
        await cb.answer("Не найден.", show_alert=True); return
    if acc.get("status") == "trading":
        await cb.answer("Сначала остановите аккаунт.", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    await render(bot, cb.from_user.id,
                 f"🗑 Удалить тест-аккаунт <b>{html.escape(acc.get('name', ''))}</b>? "
                 "История сделок в статистике сохранится.",
                 kb.kb_admin_test_del_confirm(lang, idx))
    await cb.answer()


@router.callback_query(F.data.startswith("adm_test_del_go:"))
async def on_adm_test_del_go(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_test_account(idx)
    if acc and acc.get("status") == "trading":
        await cb.answer("Сначала остановите аккаунт.", show_alert=True); return
    await dao.delete_test_account(idx)
    await _render_admin_test(bot, cb.from_user.id)
    await cb.answer("🗑 Удалён")


# ── Старт / Стоп ──────────────────────────────────────────────────────────
@router.callback_query(F.data.startswith("adm_test_start:"))
async def on_adm_test_start(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    admin = await dao.get_user(cb.from_user.id)
    lang = (admin or {}).get("lang", "ru")
    acc = await dao.get_test_account(idx)
    if not acc:
        await cb.answer("Не найден.", show_alert=True); return
    if acc.get("status") == "trading":
        await cb.answer("Уже торгует.", show_alert=True); return
    # Защита от дублей: если активная/queued тест-сессия уже есть — не плодим вторую.
    existing = await dao.test_account_active_session(idx)
    if existing:
        await dao.update_test_account(idx, status="trading")
        await cb.answer("Сессия уже в работе/очереди.", show_alert=True)
        await _render_test_account(bot, cb.from_user.id, idx)
        return
    sym = acc.get("symbol_mexc")
    lev = int(acc.get("leverage") or 0)
    if not sym or lev < 1:
        await cb.answer("Задайте токен и плечо.", show_alert=True); return
    await dao.ensure_test_user()  # гарантируем служебного юзера до запуска
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("Токен не найден в системе.", show_alert=True); return
    _, pmax = _token_pos_limits(token)

    await render(bot, cb.from_user.id, "⏳ Проверяю аккаунт (preflight)…",
                 kb.kb_back_admin_test(lang))
    await cb.answer()
    cookie = acc["web_cookie"]
    # Автоподбор плеча: сначала зажимаем по максимуму контракта (maxLeverage).
    max_lev = await mexc.get_leverage_limit(cookie, sym)
    if max_lev and max_lev > 0 and lev > max_lev:
        lev = max_lev
        await dao.update_test_account(idx, leverage=lev)
    probe = await mexc.preflight(cookie, sym, lev)
    # У аккаунта реальный лимит плеча (региональный/тиерный) может быть НИЖЕ
    # maxLeverage контракта — MEXC возвращает его в поле limit. Подбираем по нему
    # и повторяем preflight один раз. Так старт сам находит рабочее плечо.
    for _ in range(2):
        if probe.get("ok") or probe.get("reason") not in ("leverage", "leverage_region"):
            break
        limit = int(probe.get("limit") or 0)
        if limit <= 0 or limit >= lev:
            break
        lev = limit
        await dao.update_test_account(idx, leverage=lev)
        probe = await mexc.preflight(cookie, sym, lev)
    # «fee» для теста — это норма (аккаунт намеренно с комиссией), не блокируем.
    if not probe.get("ok") and probe.get("reason") != "fee":
        await dao.update_test_account(idx, status="free")
        await render(bot, cb.from_user.id,
                     f"❌ Не удалось запустить.\n\n{_test_preflight_error(probe)}",
                     kb.kb_admin_test_account(lang, await dao.get_test_account(idx)))
        return
    bal = await mexc.get_balance(cookie)
    start_bal = bal if bal >= 0 else 0.0

    session_doc = await dao.create_session({
        "user_id": dao.TEST_USER_ID,
        "account_idx": acc["idx"],
        "account_name": acc["name"],
        "web_cookie": cookie,
        "symbol_mexc": sym,
        "leverage": lev,
        "start_balance": start_bal,
        # Цель недостижимо большая → сессия не финишит по таргету, крутится до стопа.
        "target_balance": start_bal + 1_000_000.0,
        "target_profit": 1_000_000.0,
        "current_balance": start_bal,
        "freeze_amount": 0.0,
        "is_test": True,
        "position_max_usd": pmax,
        "test_taker_fee": float(acc.get("taker_fee") or 0.0),
    })
    await dao.update_test_account(idx, status="trading",
                                  current_session_id=str(session_doc["_id"]))
    await _render_test_account(bot, cb.from_user.id, idx)


@router.callback_query(F.data.startswith("adm_test_stop:"))
async def on_adm_test_stop(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_test_account(idx)
    if not acc:
        await cb.answer("Не найден.", show_alert=True); return
    sess = await dao.test_account_active_session(idx)
    if sess:
        sid = sess["_id"]
        if sess.get("status") == "trading" and not await dao.try_lock_session_for_finalize(sid):
            await cb.answer("Уже останавливается…", show_alert=True); return
        final_balance = float(sess.get("current_balance") or sess.get("start_balance") or 0)
        await scheduler_svc.finish_session(
            bot, sess, "stopped", final_balance, reason="test stopped by admin")
    # finish_session вернёт аккаунт в free; на всякий случай выставим явно.
    await dao.update_test_account(idx, status="free")
    await _render_test_account(bot, cb.from_user.id, idx)
    await cb.answer("⏸ Остановлен")


@router.callback_query(F.data.startswith("adm_test_restart:"))
async def on_adm_test_restart(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    sess = await dao.test_account_active_session(idx)
    if not sess:
        await cb.answer("Нет активной сессии.", show_alert=True); return
    if not sess.get("server_host"):
        await cb.answer("Сессия ещё не на сервере (в очереди).", show_alert=True); return
    await cb.answer("🔄 Перезапускаю…")
    ok = await scheduler_svc.restart_session_script(bot, sess)
    await _render_test_account(bot, cb.from_user.id, idx)
    if not ok:
        await cb.answer("❌ Не удалось перезапустить.", show_alert=True)


@router.callback_query(F.data.startswith("adm_test_logs:"))
async def on_adm_test_logs(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_test_account(idx)
    name = html.escape(str((acc or {}).get("name") or ""))
    back = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_test_logs:{idx}"),
        InlineKeyboardButton(text="⬅️ К аккаунту", callback_data=f"adm_test_acc:{idx}"),
    ]])
    # Активная сессия — рантайм-лог; иначе последняя (остановленная), пока сервер
    # ещё хранит файл.
    sess = await dao.test_account_active_session(idx)
    stale = False
    if not sess:
        sess = await dao.latest_test_session(idx)
        stale = True
    if not sess:
        await render(bot, cb.from_user.id,
                     f"📄 <b>Логи · {name}</b>\n\nСессий ещё не было — запустите аккаунт.",
                     back)
        await cb.answer(); return
    host = sess.get("server_host") or ""
    log_path = sess.get("remote_log") or ""
    status_line = ("<i>сессия остановлена — последний лог</i>\n" if stale
                   else f"PID <code>{int(sess.get('pid') or 0)}</code> · ")
    if not host or not log_path:
        await render(bot, cb.from_user.id,
                     f"📄 <b>Логи · {name}</b>\n\nСессия ещё не на сервере или путь "
                     "лога не сохранён (в очереди/стартует/завершилась).", back)
        await cb.answer(); return
    srv = await dao.get_server(host)
    if not srv:
        await cb.answer(f"Сервер {host} не найден.", show_alert=True); return
    try:
        tail = await ssh.tail_log(srv, log_path, lines=60, max_chars=3000)
    except Exception as exc:
        tail = f"(ошибка чтения — возможно, лог уже удалён: {exc})"
    tail = (tail or "").strip()
    if len(tail) > 3000:
        tail = "…" + tail[-3000:]
    text = (
        f"📄 <b>Логи · {name}</b>\n"
        f"{status_line}<code>{html.escape(log_path)}</code>\n\n"
        f"<pre>{html.escape(tail or '(пусто)')}</pre>"
    )
    await render(bot, cb.from_user.id, text, back)
    await cb.answer()


@router.callback_query(F.data == "adm_balance")
async def on_adm_balance(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_balance_target)
    await render(bot, cb.from_user.id,
                 "Отправьте: <code>@username сумма</code>\n"
                 "Положит. — пополнить, отриц. — снять.",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_balance_target)
async def on_balance_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await render(bot, msg.from_user.id, "❌ Неверный формат.", kb.kb_back_admin(lang))
        return
    username = parts[0].lstrip("@")
    try:
        amount = float(parts[1].replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверная сумма.", kb.kb_back_admin(lang))
        return
    target = await dao.dbmod.get_db().users.find_one({"username": username}) if False else None
    from .. import db as dbmod
    target = await dbmod.get_db().users.find_one({"username": username})
    if not target:
        await render(bot, msg.from_user.id, "❌ Пользователь не найден.", kb.kb_back_admin(lang))
        return
    await dao.adjust_deposit(target["user_id"], free_delta=amount)
    try:
        from ..services import sheets
        await sheets.upsert_user_row(int(target["user_id"]))
    except Exception:
        pass
    
    fresh = await dao.get_user(target["user_id"])
    free_now = float((fresh or {}).get("deposit_free") or 0)
    verb = "пополнен на" if amount >= 0 else "уменьшен на"
    try:
        await bot.send_message(
            int(target["user_id"]),
            f"💰 Ваш баланс {verb} ${abs(amount):.2f}.\n"
            f"Текущий свободный баланс: ${free_now:.2f}",
            reply_markup=kb.kb_dismiss(),
        )
    except Exception:
        pass
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Баланс @{username} изменён на {amount:+.2f}.",
                 kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_frozen")
async def on_adm_frozen(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_frozen_target)
    await render(bot, cb.from_user.id,
                 "Управление замороженным балансом.\n\n"
                 "Отправьте: <code>@username сумма</code>\n"
                 "Положит. — увеличить заморозку (списать со свободного),\n"
                 "отриц. — уменьшить заморозку (вернуть на свободный).\n\n"
                 "Или <code>@username set N</code> — установить заморозку = N "
                 "(разница пойдёт на свободный).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_frozen_target)
async def on_frozen_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await render(bot, msg.from_user.id, "❌ Неверный формат.", kb.kb_back_admin(lang))
        return
    username = parts[0].lstrip("@")
    from .. import db as dbmod
    target = await dbmod.get_db().users.find_one({"username": username})
    if not target:
        await render(bot, msg.from_user.id, "❌ Пользователь не найден.", kb.kb_back_admin(lang))
        return

    mode_set = len(parts) >= 3 and parts[1].lower() == "set"
    try:
        amount = float((parts[2] if mode_set else parts[1]).replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверная сумма.", kb.kb_back_admin(lang))
        return

    cur_frozen = float(target.get("deposit_frozen") or 0)
    if mode_set:
        delta_frozen = amount - cur_frozen  
    else:
        delta_frozen = amount
    
    await dao.adjust_deposit(target["user_id"],
                              free_delta=-delta_frozen, frozen_delta=+delta_frozen)
    try:
        from ..services import sheets
        await sheets.upsert_user_row(int(target["user_id"]))
    except Exception:
        pass
    fresh = await dao.get_user(target["user_id"])
    free_now = float((fresh or {}).get("deposit_free") or 0)
    frozen_now = float((fresh or {}).get("deposit_frozen") or 0)
    
    try:
        await bot.send_message(
            int(target["user_id"]),
            f"🔒 Ваш замороженный баланс изменён администратором.\n"
            f"Свободно: ${free_now:.2f}\n"
            f"Заморожено: ${frozen_now:.2f}",
            reply_markup=kb.kb_dismiss(),
        )
    except Exception:
        pass
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Заморозка @{username} изменена на {delta_frozen:+.2f}.\n"
                 f"Свободно: ${free_now:.2f}\n"
                 f"Заморожено: ${frozen_now:.2f}",
                 kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_wallet")
async def on_adm_wallet(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    current = await dao.get_wallet()
    await state.set_state(AFSM.wait_wallet)
    await render(bot, cb.from_user.id,
                 f"Текущий кошелёк (USDT BEP20):\n<code>{current or '—'}</code>\n\n"
                 "Отправьте новый адрес.",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_wallet)
async def on_wallet_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    addr = (msg.text or "").strip()
    await _delete_user_message(msg)
    if not addr.startswith("0x") or len(addr) != 42:
        await render(bot, msg.from_user.id, "❌ Неверный адрес.", kb.kb_back_admin(lang))
        return
    await dao.set_wallet(addr)
    await state.clear()
    await render(bot, msg.from_user.id, f"✅ Кошелёк обновлён.", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_tokens")
async def on_adm_tokens(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    tokens = await dao.list_tokens(enabled_only=False)
    counts = await dao.token_session_counts()
    total_q = sum(c["queued"] for c in counts.values())
    total_t = sum(c["trading"] for c in counts.values())
    lines = [f"🪙 <b>Токены</b>  ·  ⏳ в очереди: {total_q}  ·  ▶️ торгуют: {total_t}", ""]
    for tk in tokens:
        sym = tk["symbol_mexc"]
        c = counts.get(sym) or {"queued": 0, "trading": 0}
        cap = dao.token_concurrency_cap(tk)
        cap_str = f"/{cap}" if cap > 0 else " ⏸"
        lines.append(
            f"• {sym} ({'on' if tk.get('enabled') else 'off'})"
            f" — ⏳ {c['queued']} в очереди · ▶️ {c['trading']}{cap_str} торгуют"
        )
    lines.append("")
    lines.append("Нажмите на токен, чтобы открыть его default_config.")
    lines.append("📎 Пришлите JSON-файл — добавит/обновит токен.")
    lines.append("/deltoken SYMBOL — удалить токен")
    await render(bot, cb.from_user.id, "\n".join(lines), kb.kb_admin_tokens(lang, tokens))
    await cb.answer()

@router.callback_query(F.data == "adm_tok_upload")
async def on_tok_upload(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_token_config)
    await render(bot, cb.from_user.id,
                 "📎 Пришлите дефолтный config.json для токена. "
                 "Из файла будут взяты symbol.mexc / symbol.binance и весь блок trading.",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(Command("deltoken"))
async def on_deltoken(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await render(bot, msg.from_user.id,
                     "❌ Использование: /deltoken SYMBOL",
                     kb.kb_back_admin(lang))
        return
    sym = parts[1].strip().upper()
    token = await dao.get_token(sym)
    if not token:
        await render(bot, msg.from_user.id,
                     f"❌ Токен {html.escape(sym)} не найден.",
                     kb.kb_back_admin(lang))
        return
    await dao.delete_token(sym)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Токен {html.escape(sym)} удалён.",
                 kb.kb_back_admin(lang))

async def _render_token_card(bot: Bot, chat_id: int, sym: str) -> bool:
    """Рендер карточки токена. Вынесено, чтобы возвращаться сюда же после
    правки любого параметра (а не показывать отдельный экран ✅).
    Возвращает False, если токен не найден."""
    user = await dao.get_user(chat_id)
    lang = (user or {}).get("lang", "ru")
    token = await dao.get_token(sym)
    if not token:
        return False

    config = token.get("default_config") or {}
    trading = (config.get("trading") or {})
    cd_fail = trading.get("cooldown_after_fail_sec", 2)
    cd_fail_max = float(trading.get("cooldown_after_fail_max_sec", 0) or 0)
    cd_stop = trading.get("cooldown_after_stop_sec", 3)
    cd_stop_max = float(trading.get("cooldown_after_stop_max_sec", 0) or 0)
    pos_min = trading.get("position_min_usd", 820.0)
    pos_max = trading.get("position_max_usd", 860.0)
    max_delay = trading.get("max_delay_sec", 0)
    spread_min = int(trading.get("mexc_min_spread_ticks", 1) or 1)
    spread_ticks = int(trading.get("mexc_max_spread_ticks", 1) or 1)
    tick_size = trading.get("tick_size")
    try:
        spread_price = (f" (≈{spread_min * float(tick_size):g}–"
                        f"{spread_ticks * float(tick_size):g})"
                        if tick_size else "")
    except (TypeError, ValueError):
        spread_price = ""
    max_conc = dao.token_concurrency_cap(token)
    conc_label = f"{max_conc}" if max_conc > 0 else "⏸ остановлен (0)"
    conc_mode = dao.token_concurrency_mode(token)
    auto_tiers = dao.token_auto_tiers(token)
    tiers_label = ", ".join(f"{tr['usd']:g}$→{tr['servers']}" for tr in auto_tiers)
    dyn_max_on = dao.token_dynamic_max_enabled(token)
    dyn_max_base_val = dao.token_dynamic_max_base(token)
    dyn_max_solo_val = dao.token_dynamic_max_solo(token)
    _fmt_dyn = lambda v: (f"{v:g}" if v is not None else "не задано")
    dyn_max_line = (
        f"• динамич. макс. объём: <b>{'🟢 вкл' if dyn_max_on else '⚪ выкл'}</b>\n"
    )

    def _cd_label(lo, hi) -> str:
        lo_f = float(lo or 0)
        hi_f = float(hi or 0)
        if hi_f > lo_f:
            lo_s = f"{lo_f:g}"
            hi_s = f"{hi_f:g}"
            return f"{lo_s}-{hi_s}s"
        return f"{lo_f:g}s"

    cd_fail_label = _cd_label(cd_fail, cd_fail_max)
    cd_stop_label = _cd_label(cd_stop, cd_stop_max)

    max_delay_label = f"{max_delay} сек" if max_delay else "нет"
    mode_label = "🤖 авто" if conc_mode == "auto" else "✋ ручной"
    conc_block = (
        f"• одновременно сессий: <b>{conc_label}</b> ({mode_label})\n"
    )
    if conc_mode == "auto":
        conc_block += f"• лестница $/час→серверов: <b>{tiers_label}</b> (ниже — 1)\n"
    if max_conc == 0:
        conc_block += ("<i>Прокрут остановлен. Чтобы возобновить — задайте лимит "
                       "одновременных сессий > 0.</i>\n")
    summary = (
        f"🪙 <b>{sym}</b>\n\n"
        f"{conc_block}\n"
        f"Параметры trading:\n"
        f"• cooldown_after_fail_sec: <b>{cd_fail_label}</b>\n"
        f"• cooldown_after_stop_sec: <b>{cd_stop_label}</b>\n"
        f"• макс задержка (потолок паузы): <b>{max_delay_label}</b>\n"
        f"• position_min_usd: <b>{pos_min}</b>\n"
        f"• position_max_usd: <b>{pos_max}</b>\n"
        f"• спред входа: <b>{spread_min}–{spread_ticks} тик{spread_price}</b>\n"
        f"{dyn_max_line}"
    )
    enabled = bool(token.get("enabled", True))
    toggle_label = "🔴 Выключить токен" if enabled else "🟢 Включить токен"
    coin_m_on = dao.token_is_coin_m(token)
    coin_m_label = ("🪙 COIN-M: 🟢 вкл → выключить" if coin_m_on
                    else "🪙 COIN-M: ⚪ выкл → включить")
    edit_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=toggle_label,
                              callback_data=f"adm_tok_toggle:{sym}")],
        [InlineKeyboardButton(text=coin_m_label,
                              callback_data=f"adm_tok_coinm:{sym}")],
        [InlineKeyboardButton(text=f"✏️ Fail cooldown ({cd_fail_label})",
                              callback_data=f"adm_tok_field:{sym}:cooldown_after_fail_sec"),
         InlineKeyboardButton(text=f"✏️ Stop cooldown ({cd_stop_label})",
                              callback_data=f"adm_tok_field:{sym}:cooldown_after_stop_sec")],
        [InlineKeyboardButton(text=f"✏️ Min USD ({pos_min})",
                              callback_data=f"adm_tok_field:{sym}:position_min_usd"),
         InlineKeyboardButton(text=f"✏️ Max USD ({pos_max})",
                              callback_data=f"adm_tok_field:{sym}:position_max_usd")],
        [InlineKeyboardButton(
            text=("📊 Динамич. макс.: 🟢 вкл → выключить" if dyn_max_on
                  else "📊 Динамич. макс.: ⚪ выкл → включить"),
            callback_data=f"adm_tok_dynmax_toggle:{sym}")],
        [InlineKeyboardButton(text=f"✏️ Базовый максимум объёма ({_fmt_dyn(dyn_max_base_val)})",
                              callback_data=f"adm_tok_dynmax_base:{sym}")],
        [InlineKeyboardButton(text=f"✏️ Максимум объёма при 1 сессии ({_fmt_dyn(dyn_max_solo_val)})",
                              callback_data=f"adm_tok_dynmax_solo:{sym}")],
        [InlineKeyboardButton(text=f"✏️ Макс задержка ({max_delay_label})",
                              callback_data=f"adm_tok_field:{sym}:max_delay_sec")],
        [InlineKeyboardButton(text=f"✏️ Мин спред ({spread_min} тик)",
                              callback_data=f"adm_tok_field:{sym}:mexc_min_spread_ticks"),
         InlineKeyboardButton(text=f"✏️ Макс спред ({spread_ticks} тик)",
                              callback_data=f"adm_tok_field:{sym}:mexc_max_spread_ticks")],
        [InlineKeyboardButton(
            text=("🤖 Режим лимита: авто → сделать ручным" if conc_mode == "auto"
                  else "✋ Режим лимита: ручной → сделать авто"),
            callback_data=f"adm_tok_mode:{sym}")],
        ([InlineKeyboardButton(text=f"✏️ Лестница $/час→серверов ({tiers_label})",
                               callback_data=f"adm_tok_tiers:{sym}")]
         if conc_mode == "auto" else
         [InlineKeyboardButton(text=f"✏️ Одновременно сессий ({conc_label})",
                               callback_data=f"adm_tok_conc:{sym}")]),
        [InlineKeyboardButton(text="⏸ Остановить прокрут",
                              callback_data=f"adm_tok_pause:{sym}")],
        [InlineKeyboardButton(text="🛑 Выключить сессии токена",
                              callback_data=f"adm_tok_disable:{sym}")],
        [InlineKeyboardButton(text="📄 Скачать JSON",
                              callback_data=f"adm_tok_dump:{sym}")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_tokens")],
    ])
    summary += f"\nСтатус: <b>{'🟢 включён' if enabled else '🔴 выключен'}</b>\n"
    summary += (f"Контракт: <b>{'🪙 COIN-M (монетная маржа)' if coin_m_on else 'USDT (линейный)'}</b>\n")

    json_text = json.dumps(config, ensure_ascii=False, indent=2)
    if len(json_text) <= 3000:
        text = summary + f"\n<pre>{html.escape(json_text)}</pre>"
        await render(bot, chat_id, text, edit_kb)
    else:
        payload = BufferedInputFile(
            json_text.encode("utf-8"),
            filename=f"{sym.lower()}_default_config.json",
        )
        await bot.send_document(
            chat_id, payload,
            caption=f"🪙 {sym} default_config",
        )
        await render(bot, chat_id,
                     summary + "\n(полный конфиг отправлен JSON-файлом)",
                     edit_kb)
    return True

@router.callback_query(F.data.startswith("adm_tok_view:"))
async def on_tok_view(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True)
        return
    sym = cb.data.split(":", 1)[1]
    if not await _render_token_card(bot, cb.from_user.id, sym):
        await cb.answer("token not found", show_alert=True)
        return
    await cb.answer()

@router.callback_query(F.data.startswith("adm_tok_toggle:"))
async def on_tok_toggle(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    new_state = not bool(token.get("enabled", True))
    await dao.set_token_enabled(sym, new_state)
    await cb.answer(f"{sym}: {'включён' if new_state else 'выключен'}",
                    show_alert=False)
    
    cb.data = f"adm_tok_view:{sym}"
    await on_tok_view(cb, bot)


@router.callback_query(F.data.startswith("adm_tok_coinm:"))
async def on_tok_coinm(cb: CallbackQuery, bot: Bot) -> None:
    """Шаг 1: подтверждение смены режима COIN-M. При включении — валидация пары
    и предупреждения; при выключении — короткое подтверждение возврата на USDT."""
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return

    running, queued = await scheduler_svc.count_token_active(sym)
    coin_m_on = dao.token_is_coin_m(token)

    if coin_m_on:
        text = (
            f"Выключаю COIN-M у <b>{html.escape(sym)}</b> — токен вернётся на "
            f"обычные USDT-контракты.\n\n"
            f"Сейчас в работе <b>{running}</b> сессий и <b>{queued}</b> в очереди. "
            f"Кто сейчас в сделке — доторгует и переключится, остальные сразу.\n\n"
            f"Возвращаем на USDT?"
        )
        kb_go = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Да, на USDT",
                                 callback_data=f"adm_tok_coinm_go:{sym}:off"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"adm_tok_view:{sym}"),
        ]])
        await render(bot, cb.from_user.id, text, kb_go)
        await cb.answer()
        return

    # Включение — валидируем наличие пары и плечо.
    await cb.answer("Проверяю контракт…")
    tcfg = (token.get("default_config") or {}).get("trading") or {}
    lev = int(tcfg.get("leverage") or 0)
    pos_max = float(tcfg.get("position_max_usd") or 0)
    v = await mexc.coin_m_validate(sym, token.get("symbol_binance", ""), lev)

    if not v["mexc_ok"]:
        await render(bot, cb.from_user.id,
                     f"Не выйдет: у <b>{html.escape(sym)}</b> нет COIN-M контракта "
                     f"<code>{html.escape(v['mexc_coin_m'])}</code> на MEXC. Включать нечего.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="‹ Назад", callback_data=f"adm_tok_view:{sym}")]]))
        return

    bin_note = ""
    if v["binance_ok"] is False:
        await render(bot, cb.from_user.id,
                     f"Не выйдет: у <b>{html.escape(sym)}</b> нет COIN-M контракта "
                     f"<code>{v['binance_coin_m'].replace('_perp','_PERP').upper()}</code> "
                     f"на Binance. Сигнал брать неоткуда.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="‹ Назад", callback_data=f"adm_tok_view:{sym}")]]))
        return
    if v["binance_ok"] is None:
        bin_note = ("⚠️ Binance отсюда проверить не смог (гео-блок) — убедись сам, "
                    "что контракт там есть.\n")

    lev_note = ""
    if v["max_leverage"] and lev > v["max_leverage"]:
        lev_note = (f"⚙️ Плечо {lev}x выше лимита COIN-M — снижу до "
                    f"{v['max_leverage']}x.\n")

    # Грубая оценка нужного залога: маржа под максимальную позицию.
    eff_lev = v["lev_clamped"] or lev or 1
    need_usd = pos_max / eff_lev if eff_lev else 0
    base = v["base"]

    text = (
        f"⚠️ Включаю COIN-M для <b>{html.escape(sym)}</b>.\n\n"
        f"Сейчас в работе <b>{running}</b> сессий и <b>{queued}</b> в очереди.\n\n"
        f"После включения торговля идёт монетным контрактом "
        f"<code>{html.escape(v['mexc_coin_m'])}</code>: залог и прибыль в "
        f"<b>{html.escape(base)}</b>, но в статистике всё показываю в долларах по "
        f"курсу. На каждом аккаунте нужно держать примерно "
        f"<b>${need_usd:.0f}</b> в {html.escape(base)}, иначе сделка не откроется.\n\n"
        f"{lev_note}{bin_note}"
        f"Кто сейчас в сделке — доторгует и переключится. Кто ждёт момента — сразу.\n\n"
        f"Включаем?"
    )
    kb_go = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, включить",
                             callback_data=f"adm_tok_coinm_go:{sym}:on"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"adm_tok_view:{sym}"),
    ]])
    await render(bot, cb.from_user.id, text, kb_go)


@router.callback_query(F.data.startswith("adm_tok_coinm_go:"))
async def on_tok_coinm_go(cb: CallbackQuery, bot: Bot) -> None:
    """Шаг 2: применяем смену режима — ставим флаг на токене и катим во все
    работающие сессии (очередь/новые подхватят сами)."""
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    _, sym, mode = cb.data.split(":", 2)
    enable = (mode == "on")
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return

    await cb.answer("Применяю…")
    max_lev = 0
    if enable:
        tcfg = (token.get("default_config") or {}).get("trading") or {}
        v = await mexc.coin_m_validate(sym, token.get("symbol_binance", ""),
                                       int(tcfg.get("leverage") or 0))
        if not v["mexc_ok"]:
            await render(bot, cb.from_user.id,
                         f"Контракт <code>{html.escape(v['mexc_coin_m'])}</code> уже не "
                         f"отвечает — отменил.",
                         InlineKeyboardMarkup(inline_keyboard=[[
                             InlineKeyboardButton(text="‹ Назад", callback_data=f"adm_tok_view:{sym}")]]))
            return
        max_lev = v["max_leverage"]

    await dao.set_token_coin_m(sym, enable, max_lev)
    applied, failed = await scheduler_svc.apply_coin_m_switch_to_active(sym)

    head = ("COIN-M включён" if enable else "COIN-M выключен — вернулись на USDT")
    lines = [f"<b>{head}</b> для {html.escape(sym)}.", ""]
    lines.append(f"⏳ Помечены на переключение: {applied} "
                 f"(доторгуют сделку и перейдут сами)")
    if failed:
        lines.append(f"❌ Не удалось пометить: {failed} — смотри логи")
    lines.append("")
    lines.append("Очередь и новые сессии стартуют уже в новом режиме.")
    await render(bot, cb.from_user.id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="‹ К токену", callback_data=f"adm_tok_view:{sym}")]]))


@router.callback_query(F.data.startswith("adm_tok_dump:"))
async def on_tok_dump(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    json_text = json.dumps(token.get("default_config") or {},
                          ensure_ascii=False, indent=2)
    payload = BufferedInputFile(
        json_text.encode("utf-8"),
        filename=f"{sym.lower()}_default_config.json",
    )
    await bot.send_document(cb.from_user.id, payload,
                            caption=f"🪙 {sym} default_config")
    await cb.answer()

@router.callback_query(F.data.startswith("adm_tok_field:"))
async def on_tok_field(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    _, sym, field = cb.data.split(":", 2)
    if field not in dao.TOKEN_TRADING_EDITABLE:
        await cb.answer("unknown field", show_alert=True); return
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    trading_cfg = (token.get("default_config") or {}).get("trading") or {}
    cur = trading_cfg.get(field)
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.update_data(tok_edit_sym=sym, tok_edit_field=field)
    await state.set_state(AFSM.wait_token_field_value)

    if field in ("cooldown_after_fail_sec", "cooldown_after_stop_sec"):
        max_field = field.replace("_sec", "_max_sec")
        cur_max = float(trading_cfg.get(max_field, 0) or 0)
        cur_min = float(cur or 0)
        cur_label = (f"{cur_min:g}-{cur_max:g}" if cur_max > cur_min
                     else f"{cur_min:g}")
        prompt = (
            f"✏️ <b>{sym}</b> · <code>{field}</code>\n\n"
            f"Текущее значение: <b>{cur_label}</b> сек\n\n"
            f"Введите фикс значение (напр. <code>5</code>) "
            f"или вилку (напр. <code>2-8</code> либо <code>2 8</code>):"
        )
    elif field == "mexc_min_spread_ticks":
        prompt = (
            f"✏️ <b>{sym}</b> · <code>mexc_min_spread_ticks</code>\n\n"
            f"Текущее: <b>{cur or 1} тик</b>\n\n"
            f"Введите мин. спред в <b>ТИКАХ</b> (≥ 1), с которого начинать вход."
        )
    elif field == "mexc_max_spread_ticks":
        prompt = (
            f"✏️ <b>{sym}</b> · <code>mexc_max_spread_ticks</code>\n\n"
            f"Текущее: <b>{cur or 1} тик</b>\n\n"
            f"Введите макс. спред в <b>ТИКАХ</b> (≥ 1)."
        )
    else:
        prompt = (
            f"✏️ <b>{sym}</b> · <code>{field}</code>\n\n"
            f"Текущее значение: <b>{cur}</b>\n\n"
            f"Введите новое значение:"
        )
    await render(
        bot, cb.from_user.id,
        prompt,
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отмена",
                                 callback_data=f"adm_tok_view:{sym}"),
        ]]),
    )
    await cb.answer()

@router.message(AFSM.wait_token_field_value)
async def on_tok_field_value(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    data = await state.get_data()
    sym = data.get("tok_edit_sym")
    field = data.get("tok_edit_field")
    raw = (msg.text or "").strip().replace(",", ".")
    await _delete_user_message(msg)
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not sym or field not in dao.TOKEN_TRADING_EDITABLE:
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Состояние утеряно.",
                     kb.kb_back_admin(lang))
        return
    caster = dao.TOKEN_TRADING_EDITABLE[field]

    if field in ("cooldown_after_fail_sec", "cooldown_after_stop_sec"):
        parts = [p for p in raw.replace("-", " ").replace("..", " ").split() if p]
        try:
            if len(parts) == 1:
                lo = float(parts[0])
                hi = 0.0
            elif len(parts) == 2:
                lo = float(parts[0])
                hi = float(parts[1])
                if hi < lo:
                    lo, hi = hi, lo
            else:
                raise ValueError("expected 1 or 2 numbers")
        except (TypeError, ValueError):
            await render(bot, msg.from_user.id,
                         "❌ Неверное значение. Ожидается число или вилка "
                         "вида <code>2-8</code>.",
                         _kb_back_to(f"adm_tok_view:{sym}", lang))
            return
        max_field = field.replace("_sec", "_max_sec")
        await dao.update_token_trading_field(sym, field, int(lo))
        await dao.update_token_trading_field(sym, max_field, float(hi))
        # Сразу применяем новую базовую задержку к активным сессиям токена.
        # Сессии на POS-FREQ вилке остаются на повышенной задержке и откатятся
        # на эту базу штатным возвратом.
        try:
            await scheduler_svc.apply_token_base_config_to_active(sym)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "apply_token_base_config_to_active failed: %s", exc)
    else:
        try:
            value = caster(float(raw)) if caster is int else caster(raw)
        except (TypeError, ValueError):
            await render(bot, msg.from_user.id,
                         f"❌ Неверное значение. Ожидается {caster.__name__}.",
                         _kb_back_to(f"adm_tok_view:{sym}", lang))
            return
        # Спред-границы: ≥1 тик и обязательно min ≤ max, иначе окно входа
        # схлопнется и сделок не будет — поэтому подгоняем под соседнюю границу.
        if field in ("mexc_min_spread_ticks", "mexc_max_spread_ticks"):
            value = max(1, value)
            tok = await dao.get_token(sym)
            tcfg = ((tok or {}).get("default_config") or {}).get("trading") or {}
            if field == "mexc_min_spread_ticks":
                cur_max = int(tcfg.get("mexc_max_spread_ticks", value) or value)
                value = min(value, cur_max)
            else:
                cur_min = int(tcfg.get("mexc_min_spread_ticks", 1) or 1)
                value = max(value, cur_min)
        await dao.update_token_trading_field(sym, field, value)
    await state.clear()
    # Возврат сразу в карточку токена — с уже обновлённым значением.
    await _render_token_card(bot, msg.from_user.id, sym)

@router.callback_query(F.data.startswith("adm_tok_conc:"))
async def on_tok_conc(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    cur = dao.token_concurrency_cap(token)
    cur_label = f"{cur}" if cur > 0 else "⏸ остановлен (0)"
    await state.update_data(tok_conc_sym=sym)
    await state.set_state(AFSM.wait_token_concurrency)
    await render(
        bot, cb.from_user.id,
        f"✏️ <b>{sym}</b> · одновременно сессий\n\n"
        f"Текущее значение: <b>{cur_label}</b>\n\n"
        f"Сколько сессий этого токена могут крутиться одновременно. "
        f"Остальные ждут в очереди и запускаются по мере освобождения.\n"
        f"Введите число (0 = остановить прокрут: все сессии уйдут в очередь):",
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отмена",
                                 callback_data=f"adm_tok_view:{sym}"),
        ]]),
    )
    await cb.answer()

@router.message(AFSM.wait_token_concurrency)
async def on_tok_conc_value(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    data = await state.get_data()
    sym = data.get("tok_conc_sym")
    raw = (msg.text or "").strip()
    await _delete_user_message(msg)
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not sym:
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Состояние утеряно.",
                     kb.kb_back_admin(lang))
        return
    try:
        n = int(raw)
        if n < 0:
            raise ValueError
    except (TypeError, ValueError):
        await render(bot, msg.from_user.id,
                     "❌ Неверное значение. Ожидается целое число ≥ 0.",
                     _kb_back_to(f"adm_tok_view:{sym}", lang))
        return
    await dao.set_token_max_concurrent(sym, n)
    # Если новый лимит меньше числа торгующих сессий — последние уходят в очередь
    # (n == 0 → в очередь уходят все: прокрут остановлен).
    moved = await scheduler_svc.enforce_token_concurrency(bot, sym, n)
    await state.clear()
    if moved:
        await render(bot, msg.from_user.id,
                     f"✅ Лимит {sym} = {n}. В очередь отправлено лишних сессий: "
                     f"<b>{moved}</b>.",
                     _kb_back_to(f"adm_tok_view:{sym}", lang))
        return
    # Возврат сразу в карточку токена — с уже обновлённым значением.
    await _render_token_card(bot, msg.from_user.id, sym)


@router.callback_query(F.data.startswith("adm_tok_mode:"))
async def on_tok_mode(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    new_mode = "manual" if dao.token_concurrency_mode(token) == "auto" else "auto"
    if new_mode == "auto":
        # Запоминаем текущий ручной лимит как фолбэк-константу: на неё авто
        # откатывается, когда по токену нет статы за час.
        await dao.set_token_auto_fallback_cap(sym, dao.token_concurrency_cap(token))
    await dao.set_token_concurrency_mode(sym, new_mode)
    if new_mode == "auto":
        # Сразу применим авто-лимит, чтобы значение не висело старым ручным.
        try:
            await scheduler_svc.apply_auto_concurrency(bot)
        except Exception:
            pass
    await cb.answer(f"Режим: {'авто' if new_mode == 'auto' else 'ручной'}")
    await _render_token_card(bot, cb.from_user.id, sym)


@router.callback_query(F.data.startswith("adm_tok_tiers:"))
async def on_tok_tiers(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    tiers = dao.token_auto_tiers(token)
    cur = "; ".join(f"{tr['usd']:g}={tr['servers']}" for tr in tiers)
    await state.update_data(tok_tiers_sym=sym)
    await state.set_state(AFSM.wait_token_tiers)
    await render(
        bot, cb.from_user.id,
        f"✏️ <b>{sym}</b> · лестница авто-лимита\n\n"
        f"Текущая: <b>{cur}</b>\n\n"
        f"Формат: пары <code>$/час=серверов</code> через запятую или с новой "
        f"строки. Пример:\n<code>20=10, 30=12</code>\n\n"
        f"Берётся самый высокий порог, который пробит средним $/час за час. "
        f"Ниже нижнего порога держится 1 сессия.",
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"adm_tok_view:{sym}"),
        ]]),
    )
    await cb.answer()


@router.message(AFSM.wait_token_tiers)
async def on_tok_tiers_value(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    data = await state.get_data()
    sym = data.get("tok_tiers_sym")
    raw = (msg.text or "").strip()
    await _delete_user_message(msg)
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not sym:
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Состояние утеряно.",
                     kb.kb_back_admin(lang))
        return
    tiers: list[dict] = []
    try:
        for chunk in raw.replace("\n", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            usd_s, srv_s = chunk.split("=")
            usd = float(usd_s.strip())
            srv = int(srv_s.strip())
            if usd < 0 or srv < 0:
                raise ValueError
            tiers.append({"usd": usd, "servers": srv})
        if not tiers:
            raise ValueError
    except (TypeError, ValueError):
        await render(bot, msg.from_user.id,
                     "❌ Неверный формат. Пример: <code>20=10, 30=12</code>",
                     _kb_back_to(f"adm_tok_view:{sym}", lang))
        return
    await dao.set_token_auto_tiers(sym, tiers)
    # Применим сразу, если токен в авто-режиме.
    try:
        await scheduler_svc.apply_auto_concurrency(bot)
    except Exception:
        pass
    await state.clear()
    await _render_token_card(bot, msg.from_user.id, sym)


@router.callback_query(F.data.startswith("adm_tok_dynmax_toggle:"))
async def on_tok_dynmax_toggle(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    new_state = not dao.token_dynamic_max_enabled(token)
    await dao.set_token_dynamic_max_enabled(sym, new_state)
    try:
        if new_state:
            # Только что включили — сразу пушим эффективный максимум активным
            # сессиям (dyn-max-луп подхватит на следующем тике, но обратная связь
            # нужна сейчас).
            await scheduler_svc.apply_dynamic_max_to_active(sym)
        else:
            # Выключили — возвращаем сессиям position_max_usd/position_min_usd из
            # default_config токена; иначе они бы жили с последним пушнутым
            # override'ом до ближайшего hot-reload.
            await scheduler_svc.apply_token_base_config_to_active(sym)
    except Exception as exc:
        logging.getLogger(__name__).warning("dynmax toggle apply failed: %s", exc)
    await cb.answer(f"Динамич. макс.: {'вкл' if new_state else 'выкл'}")
    await _render_token_card(bot, cb.from_user.id, sym)


@router.callback_query(F.data.startswith("adm_tok_dynmax_base:"))
async def on_tok_dynmax_base(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    cur = dao.token_dynamic_max_base(token)
    cur_label = f"{cur:g}" if cur is not None else "не задано"
    await state.update_data(tok_dynmax_sym=sym)
    await state.set_state(AFSM.wait_token_dynmax_base)
    await render(
        bot, cb.from_user.id,
        f"✏️ <b>{sym}</b> · базовый максимум объёма (USD)\n\n"
        f"Текущее: <b>{cur_label}</b>\n\n"
        f"Применяется, когда по токену работает 2+ сессий. Перебивает "
        f"position_max_usd из конфига (только если динамич. макс. включён).",
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"adm_tok_view:{sym}"),
        ]]),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("adm_tok_dynmax_solo:"))
async def on_tok_dynmax_solo(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    cur = dao.token_dynamic_max_solo(token)
    cur_label = f"{cur:g}" if cur is not None else "не задано"
    await state.update_data(tok_dynmax_sym=sym)
    await state.set_state(AFSM.wait_token_dynmax_solo)
    await render(
        bot, cb.from_user.id,
        f"✏️ <b>{sym}</b> · максимум объёма при 1 сессии (USD)\n\n"
        f"Текущее: <b>{cur_label}</b>\n\n"
        f"Применяется, когда по токену работает ровно 1 сессия. Перебивает "
        f"position_max_usd из конфига (только если динамич. макс. включён).",
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"adm_tok_view:{sym}"),
        ]]),
    )
    await cb.answer()


async def _handle_dynmax_value(msg: Message, bot: Bot, state: FSMContext,
                                which: str) -> None:
    data = await state.get_data()
    sym = data.get("tok_dynmax_sym")
    raw = (msg.text or "").strip().replace(",", ".")
    await _delete_user_message(msg)
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not sym:
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Состояние утеряно.",
                     kb.kb_back_admin(lang))
        return
    try:
        val = float(raw)
        if val < 0:
            raise ValueError
    except (TypeError, ValueError):
        await render(bot, msg.from_user.id,
                     "❌ Неверное значение. Ожидается неотрицательное число.",
                     _kb_back_to(f"adm_tok_view:{sym}", lang))
        return
    if which == "base":
        await dao.set_token_dynamic_max_base(sym, val)
    else:
        await dao.set_token_dynamic_max_solo(sym, val)
    try:
        await scheduler_svc.apply_dynamic_max_to_active(sym)
    except Exception as exc:
        logging.getLogger(__name__).warning("dynmax apply failed: %s", exc)
    await state.clear()
    await _render_token_card(bot, msg.from_user.id, sym)


@router.message(AFSM.wait_token_dynmax_base)
async def on_tok_dynmax_base_value(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    await _handle_dynmax_value(msg, bot, state, "base")


@router.message(AFSM.wait_token_dynmax_solo)
async def on_tok_dynmax_solo_value(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id):
        return
    await _handle_dynmax_value(msg, bot, state, "solo")


@router.callback_query(F.data.startswith("adm_tok_pause:"))
async def on_tok_pause(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    token = await dao.get_token(sym)
    if not token:
        await cb.answer("token not found", show_alert=True); return
    moved = await scheduler_svc.stop_token_scroll(bot, sym)
    await cb.answer(f"⏸ Лимит = 0, в очередь: {moved}", show_alert=True)
    await _render_token_card(bot, cb.from_user.id, sym)


@router.callback_query(F.data.startswith("adm_tok_disable:"))
async def on_tok_disable(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    counts = (await dao.token_session_counts()).get(sym) or {"queued": 0, "trading": 0}
    await render(
        bot, cb.from_user.id,
        f"🛑 <b>Выключить все сессии {sym}?</b>\n\n"
        f"Будут завершены торгующие (<b>{counts['trading']}</b>) и убраны из "
        f"очереди (<b>{counts['queued']}</b>) сессии. Залог вернётся юзерам, "
        f"им придёт уведомление, что сессию остановил администратор.",
        kb.kb_confirm_action(f"adm_tok_disable_go:{sym}", f"adm_tok_view:{sym}", lang,
                             yes_text="🛑 Выключить"),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("adm_tok_disable_go:"))
async def on_tok_disable_go(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sym = cb.data.split(":", 1)[1]
    n = await scheduler_svc.disable_token_sessions(bot, sym)
    await cb.answer(f"🛑 Завершено сессий: {n}", show_alert=True)
    await _render_token_card(bot, cb.from_user.id, sym)

@router.message(AFSM.wait_token_config, F.document)
async def on_token_config_file(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    doc: Document = msg.document
    await _delete_user_message(msg)
    file = await bot.get_file(doc.file_id)
    bio = await bot.download_file(file.file_path)
    try:
        data = json.loads(bio.read().decode("utf-8"))
    except Exception as exc:
        await render(bot, msg.from_user.id, f"❌ Неверный JSON: {exc}", kb.kb_back_admin(lang))
        return
    sym = (data.get("symbol") or {}).get("mexc")
    binsym = (data.get("symbol") or {}).get("binance", "")
    if not sym:
        await render(bot, msg.from_user.id, "❌ Нет symbol.mexc в JSON.", kb.kb_back_admin(lang))
        return
    await dao.add_token(sym, binsym, data)
    await state.clear()

    # Применяем новую базу токена к УЖЕ активным сессиям этого токена (hot-reload
    # session-конфига). Индивидуальные параметры сессии (плечо, цель, личный
    # cooldown) сохраняются — build_config их накладывает поверх; всё остальное
    # (binance_spike_ticks, спреды, объёмы и т.п.) берётся из нового конфига.
    # Сессии на POS-FREQ вилке пропускаются (откатятся на новую базу при возврате).
    applied = skipped = failed = 0
    try:
        applied, skipped, failed = await scheduler_svc.apply_token_base_config_to_active(sym)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "apply_token_base_config_to_active(%s) failed: %s", sym, exc)
    extra = ""
    if applied or skipped or failed:
        extra = f"\n\nПрименено к активным сессиям: <b>{applied}</b>"
        if skipped:
            extra += f"\nНа POS-FREQ вилке (пропущено): {skipped}"
        if failed:
            extra += f"\n⚠️ Ошибок применения: {failed}"
    await render(bot, msg.from_user.id,
                 f"✅ Токен {sym} добавлен/обновлён.{extra}", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_scripts")
async def on_adm_scripts(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await render(bot, cb.from_user.id, _scripts_overview_text(),
                 kb.kb_admin_scripts(lang, scripts_svc.all_present()))
    await cb.answer()

@router.callback_query(F.data.startswith("adm_script_replace:"))
async def on_adm_script_replace(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    name = cb.data.split(":", 1)[1]
    if name not in scripts_svc.SCRIPT_FILES:
        await cb.answer("unknown file", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_script_replace)
    await state.update_data(script_name=name)
    await render(
        bot, cb.from_user.id,
        f"📎 Пришлите файл <b>{html.escape(name)}</b>.\n"
        f"Он сохранится в кэше бота и будет использоваться\n"
        f"при добавлении новых серверов и при синхронизации.\n\n"
        f"⚠️ Имя файла должно совпадать: <code>{html.escape(name)}</code>",
        kb.kb_back_scripts(lang),
    )
    await cb.answer()

@router.message(AFSM.wait_script_replace, F.document)
async def on_script_replace_file(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    expected = (data or {}).get("script_name") or ""
    doc: Document = msg.document
    await _delete_user_message(msg)

    if not expected or expected not in scripts_svc.SCRIPT_FILES:
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Внутренняя ошибка состояния.",
                     kb.kb_back_scripts(lang))
        return

    fname = doc.file_name or ""
    if fname != expected:
        await render(
            bot, msg.from_user.id,
            f"❌ Ожидался файл с именем <code>{html.escape(expected)}</code>,\n"
            f"   получен <code>{html.escape(fname or '?')}</code>. "
            f"Переименуйте и пришлите снова.",
            kb.kb_back_scripts(lang),
        )
        return

    file = await bot.get_file(doc.file_id)
    buf = io.BytesIO()
    await bot.download_file(file.file_path, destination=buf)
    content = buf.getvalue()
    meta = await scripts_svc.save(expected, content)
    await state.clear()

    sha = (meta.get("sha256") or "")[:12]
    text = (
        f"✅ <b>{html.escape(expected)}</b> обновлён в кэше.\n\n"
        f"Размер: {_human_size(int(meta.get('size') or 0))}\n"
        f"sha256: <code>{sha}…</code>\n\n"
        "ℹ️ На серверы файл пока <b>не</b> залит.\n"
        "Нажмите «🔄 Синхронизировать все серверы» или\n"
        "«🔧 Полная установка на все серверы», чтобы выкатить."
    )
    await render(bot, msg.from_user.id, text, kb.kb_back_scripts(lang))

@router.callback_query(F.data == "adm_scripts_sync")
async def on_adm_scripts_sync(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not scripts_svc.all_present():
        await cb.answer("Сначала загрузите все 3 файла", show_alert=True); return
    servers = await dao.list_servers()
    if not servers:
        await render(bot, cb.from_user.id, "Нет включённых серверов.",
                     kb.kb_back_scripts(lang))
        await cb.answer(); return
    text = (
        f"🔄 <b>Синхронизировать файлы на ВСЕ серверы</b> ({len(servers)} шт)\n\n"
        "Будет выполнено на каждом:\n"
        "  • залить altaflipper.py, mexc_private_ws.py, requirements.txt\n"
        "  • pip install -r requirements.txt\n\n"
        "⚠️ Активные сессии не убиваются — остановите при необходимости вручную."
    )
    await render(bot, cb.from_user.id, text,
                 kb.kb_confirm_action("adm_scripts_sync_go", "adm_scripts", lang,
                                      yes_text="✅ Синхронизировать"))
    await cb.answer()

@router.callback_query(F.data == "adm_scripts_sync_go")
async def on_adm_scripts_sync_go(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    servers = await dao.list_servers()
    if not servers:
        await render(bot, cb.from_user.id, "Нет включённых серверов.",
                     kb.kb_back_scripts(lang))
        await cb.answer(); return
    await cb.answer("запускаю…")

    async def runner(srv: dict, progress) -> None:
        await ssh.sync_files(srv, run_pip=True, progress=progress,
                             pip_timeout=_SYNC_PIP_TIMEOUT_SEC)

    asyncio.create_task(_run_on_all_servers(
        bot, cb.from_user.id, lang, servers,
        title="Синхронизация серверов",
        steps=_SYNC_STEPS, runner=runner,
        back_kb=kb.kb_back_scripts(lang),
    ))

@router.callback_query(F.data == "adm_scripts_install_all")
async def on_adm_scripts_install_all(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not scripts_svc.all_present():
        await cb.answer("Сначала загрузите все 3 файла", show_alert=True); return
    servers = await dao.list_servers()
    if not servers:
        await render(bot, cb.from_user.id, "Нет включённых серверов.",
                     kb.kb_back_scripts(lang))
        await cb.answer(); return
    eta_min = max(1, len(servers))  
    text = (
        f"🔧 <b>Полная установка на ВСЕ серверы</b> ({len(servers)} шт)\n\n"
        "На каждом будет выполнено:\n"
        "  • mkdir -p /root/mexc\n"
        "  • удалить и пересоздать .venv\n"
        "  • залить 3 файла\n"
        "  • pip install -r requirements.txt\n"
        "  • проверка импортов\n\n"
        f"⏱ Примерное время: ≈ {eta_min} мин\n"
        "⚠️ Активные сессии не убиваются — остановите при необходимости вручную."
    )
    await render(bot, cb.from_user.id, text,
                 kb.kb_confirm_action("adm_scripts_install_all_go", "adm_scripts", lang,
                                      yes_text="✅ Установить на все"))
    await cb.answer()

@router.callback_query(F.data == "adm_scripts_install_all_go")
async def on_adm_scripts_install_all_go(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    servers = await dao.list_servers()
    if not servers:
        await render(bot, cb.from_user.id, "Нет включённых серверов.",
                     kb.kb_back_scripts(lang))
        await cb.answer(); return
    await cb.answer("запускаю…")

    async def runner(srv: dict, progress) -> None:
        await ssh.provision_server(srv, recreate_venv=True, progress=progress,
                                   pip_timeout=_PROVISION_PIP_TIMEOUT_SEC)

    asyncio.create_task(_run_on_all_servers(
        bot, cb.from_user.id, lang, servers,
        title="Полная установка",
        steps=_PROVISION_STEPS, runner=runner,
        back_kb=kb.kb_back_scripts(lang),
    ))

@router.callback_query(F.data.startswith("adm_srv_install:"))
async def on_adm_srv_install(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    srv = await dao.get_server(host)
    if not srv:
        await cb.answer("server not found", show_alert=True); return
    if not scripts_svc.all_present():
        miss = ", ".join(scripts_svc.missing())
        await render(
            bot, cb.from_user.id,
            f"⚠️ В кэше бота не загружены: <code>{html.escape(miss)}</code>.\n"
            "Перейдите в «📦 Скрипты» и загрузите файлы перед установкой.",
            kb.kb_back_admin(lang),
        )
        await cb.answer(); return
    text = (
        f"🔧 <b>Полная установка</b> на <b>{html.escape(ssh.server_label(srv))}</b>\n\n"
        "Будет выполнено:\n"
        "  • mkdir -p /root/mexc\n"
        "  • удалить и пересоздать /root/mexc/.venv\n"
        "  • залить altaflipper.py, mexc_private_ws.py, requirements.txt\n"
        "  • pip install -r requirements.txt\n\n"
        "⚠️ Если на сервере сейчас работают сессии, остановите их вручную."
    )
    await render(
        bot, cb.from_user.id, text,
        kb.kb_confirm_action(f"adm_srv_install_go:{host}", "adm_servers", lang,
                             yes_text="✅ Установить"),
    )
    await cb.answer()

@router.callback_query(F.data.startswith("adm_srv_install_go:"))
async def on_adm_srv_install_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    srv = await dao.get_server(host)
    if not srv:
        await cb.answer("server not found", show_alert=True); return
    await state.set_state(AFSM.wait_server)
    await state.update_data(edit_host="")
    await cb.answer("запускаю…")
    header = f"🔧 <b>Установка на {html.escape(ssh.server_label(srv))}</b>"
    asyncio.create_task(_run_provision_single(
        bot, cb.from_user.id, lang, srv,
        header=header, back_kb=kb.kb_back_admin(lang),
        recreate_venv=True,
    ))

@router.callback_query(F.data == "adm_mult")
async def on_adm_mult(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_stats_multiplier()
    await state.set_state(AFSM.wait_mult)
    await render(bot, cb.from_user.id,
                 f"Текущий множитель статистики: <b>{cur}</b>\n\nОтправьте новое число (1.0 = без умножения).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_mult)
async def on_mult_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.", kb.kb_back_admin(lang)); return
    await dao.set_stats_multiplier(v)
    await state.clear()
    await render(bot, msg.from_user.id, f"✅ Множитель: {v}", kb.kb_back_admin(lang))

def _kb_back_to(callback: str, lang: str) -> InlineKeyboardMarkup:
    """Клавиатура с одной кнопкой «Назад», ведущей на конкретный экран
    (а не в корень админки) — для реального возврата на родителя."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data=callback),
    ]])

async def _render_adm_cfg(bot: Bot, chat_id: int) -> None:
    """Рендер меню «Конфигурация». Вынесено, чтобы возвращаться сюда же после
    изменения любого параметра (а не показывать отдельный экран ✅)."""
    user = await dao.get_user(chat_id)
    lang = (user or {}).get("lang", "ru")
    stop_price = await dao.get_stop_price()
    max_bal_delta = await dao.get_max_balance_target_delta()
    max_trades = await dao.get_max_trades_target()
    max_run_min = await dao.get_session_max_run_min()
    reboot_interval_min = await dao.get_server_reboot_interval_min()
    trades_retention_min = await dao.get_trades_retention_min()
    token_help_url = await dao.get_token_help_url()
    per_trade = await dao.get_freeze_per_trade_usd()
    split_our, split_user, split_ref = await dao.get_default_split()
    ref_min_w = await dao.get_ref_min_withdraw()
    main_min_w = await dao.get_main_min_withdraw()
    rl_cd = await dao.get_rate_limit_cooldown_sec()
    rl_gr = await dao.get_rate_limit_grace_sec()
    pf_min = await dao.get_pos_freq_delay_min_sec()
    pf_max = await dao.get_pos_freq_delay_max_sec()
    bc_min_profit = await dao.get_broadcast_finished_min_profit()
    bc_stopped_min_profit = await dao.get_broadcast_stopped_min_profit()
    daily_digest_min = await dao.get_daily_digest_min_profit()
    stats_min_token = await dao.get_stats_top_min_token_per_day()
    test_hourly_alert = await dao.get_test_hourly_alert()
    ht_on = await dao.get_hot_token_alerts_enabled()
    ht_min_sessions = await dao.get_hot_token_min_sessions()
    ht_min_avg = await dao.get_hot_token_min_avg_per_hour()
    ht_cooldown = await dao.get_hot_token_cooldown_min()
    text = (
        "⚙️ Конфигурация\n\n"
        f"💸 Цена платного стопа: <b>${stop_price:.2f}</b>\n"
        f"🎁 Бесплатных стопов по умолчанию: <b>{dao.FREE_STOPS_DEFAULT}</b>\n"
        f"📈 Макс. дельта таргета (balance): <b>${max_bal_delta:.2f}</b>\n"
        f"🔁 Макс. сделок (trades): <b>{max_trades}</b>\n"
        f"⏲ Макс. время прокрута: <b>{f'{max_run_min} мин' if max_run_min > 0 else 'выкл'}</b>\n"
        "<i>Сессия старше этого времени с момента старта останавливается "
        "(stopped). 0 = без лимита.</i>\n"
        f"♻️ Ребут серверов: <b>{f'{reboot_interval_min} мин' if reboot_interval_min > 0 else 'выкл'}</b>\n"
        "<i>Каждый сервер планово ребутится с этим интервалом; сессия паузится и "
        "продолжается на том же сервере, очередь не трогается. 0 = выкл.</i>\n"
        f"🗂 Хранение истории сделок: <b>{f'{trades_retention_min} мин' if trades_retention_min > 0 else 'не удалять'}</b>\n"
        "<i>Сделки старше этого времени удаляются из SQLite-базы бота "
        "(чистка раз в 3 часа). 1440 = 24 ч. 0 = не удалять.</i>\n"
        f"❓ Ссылка «Что выбрать»: <b>{html.escape(token_help_url) if token_help_url else 'не задана'}</b>\n"
        "<i>Кнопка в флоу выбора токена ведёт по этой ссылке.</i>\n"
        f"🔒 Залог за сделку: <b>${per_trade:.2f}</b>\n"
        f"🎁 Разделение профита: <b>{split_our:g}% / {split_user:g}% / {split_ref:g}%</b>  "
        f"(наш / юзер / реф)\n"
        f"💵 Мин. вывод рефа: <b>${ref_min_w:.2f}</b>\n"
        f"💵 Мин. вывод осн. баланса: <b>${main_min_w:.2f}</b>\n"
        f"⏱ Rate-limit cooldown: <b>{rl_cd} сек</b>\n"
        f"⏳ Rate-limit grace: <b>{rl_gr} сек</b>\n"
        f"🐢 POS-FREQ вилка задержек: <b>{pf_min}–{pf_max} сек</b>\n"
        "<i>На лимит частоты открытия позиций бот уводит все задержки сессии "
        "в эту вилку (вместо остановки).</i>\n"
        f"📢 Мин. сумма для уведа всех: <b>${bc_min_profit:.2f}</b>\n"
        "<i>Сессии с прибылью ниже этой суммы не рассылаются всем "
        "юзерам (только владельцу).</i>\n"
        f"📢 Мин. сумма уведа при завершении: <b>${bc_stopped_min_profit:.2f}</b>\n"
        "<i>При ЛЮБОМ завершении сессии (кроме естественного finished) "
        "рассылаем всем, если прибыль ≥ этой суммы.</i>\n"
        f"📅 Мин. PNL за сутки для дайджеста: <b>${daily_digest_min:.2f}</b>\n"
        "<i>Ежедневный дайджест в 20:00 UTC шлём всем, если суммарный PNL "
        "за сутки > этой суммы.</i>\n"
        f"🏆 Топ токены — показываем токены от: <b>${stats_min_token:.2f}/день</b>\n"
        "<i>Витрина «Топ токены» у юзеров: средний профит за сделку по токену за "
        "час × 24; показываем токены со значением ≥ этого порога.</i>\n"
        f"🔥 Уведомить всех о горячем токене: <b>{'ВКЛ' if ht_on else 'выкл'}</b>\n"
        f"🔥 Мин. сессий на токене: <b>{ht_min_sessions}</b>\n"
        f"🔥 Мин. средняя $/ч по токену: <b>${ht_min_avg:.2f}</b>\n"
        f"🔥 Антиспам между уведами: <b>{ht_cooldown} мин</b>\n"
        "<i>Если по токену сейчас ≥ мин. сессий и средняя за час ≥ мин. $/ч — "
        "разошлём уведомление всем юзерам. По одному токену не чаще, чем раз в "
        "антиспам-окно. Считаем из той же сводки, что и «🏆 Топ токены».</i>\n"
        f"🔔 Алерт теста: <b>{f'>${test_hourly_alert:.0f}/ч' if test_hourly_alert > 0 else 'выкл'}</b>\n"
        "<i>Если проекция дохода тест-аккаунта ($/час по max-объёму) за последний "
        "час превысит порог — уведомление в ЛС всем админам. 0 = выкл.</i>\n\n"
        "🪙 Настройки Биткоина — отдельной кнопкой.\n\n"
        "Нажмите на параметр, чтобы изменить."
    )
    wfa_on = await dao.get_withdraw_from_account_enabled()
    await render(bot, chat_id, text,
                 kb.kb_admin_config(lang, stop_price, max_bal_delta, max_trades,
                                    per_trade, ref_min_w, main_min_w,
                                    rl_cd, rl_gr,
                                    bc_min_profit,
                                    bc_stopped_min_profit, daily_digest_min,
                                    withdraw_from_account_enabled=wfa_on,
                                    pos_freq_delay_min=pf_min,
                                    pos_freq_delay_max=pf_max,
                                    session_max_run_min=max_run_min,
                                    server_reboot_interval_min=reboot_interval_min,
                                    trades_retention_min=trades_retention_min,
                                    token_help_url=token_help_url,
                                    stats_min_token=stats_min_token,
                                    test_hourly_alert=test_hourly_alert,
                                    hot_token_enabled=ht_on,
                                    hot_token_min_sessions=ht_min_sessions,
                                    hot_token_min_avg=ht_min_avg,
                                    hot_token_cooldown_min=ht_cooldown))

@router.callback_query(F.data == "adm_cfg")
async def on_adm_cfg(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    await _render_adm_cfg(bot, cb.from_user.id)
    await cb.answer()

@router.callback_query(F.data == "adm_cfg_btc")
async def on_adm_cfg_btc(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    btc_min_lev = await dao.get_btc_min_leverage()
    window_n = await dao.get_btc_window_trades()
    window_pct = await dao.get_btc_window_min_pct()
    rest_min = await dao.get_btc_rest_min_sec()
    rest_max = await dao.get_btc_rest_max_sec()
    sleep_init = await dao.get_btc_sleep_initial_sec()
    sleep_up = await dao.get_btc_sleep_step_up_sec()
    sleep_down = await dao.get_btc_sleep_step_down_sec()
    streak = await dao.get_btc_sleep_success_streak()
    sleep_min = await dao.get_btc_sleep_min_sec()
    mode = await dao.get_btc_mode()
    pt_interval = await dao.get_btc_trade_interval_sec()
    interval_jitter = await dao.get_btc_trade_interval_jitter_sec()
    imb_ratio = await dao.get_btc_imbalance_ratio()
    sus_ratio = await dao.get_btc_sustained_ratio()
    sus_sec = await dao.get_btc_sustained_sec()
    sus_jitter = await dao.get_btc_sustained_jitter_sec()
    min_strong = await dao.get_btc_min_strong_side_usd()
    test_delay = await dao.get_btc_test_order_delay_sec()
    strong_str = f"{min_strong:,.0f}".replace(",", " ")
    if mode == "interval":
        text = (
            "🪙 <b>Настройки Биткоина</b>\n\n"
            "Режим: <b>⏱ Интервал</b>\n"
            f"Интервал между сделками: <b>{pt_interval} сек</b> (от закрытия)\n"
            f"Разброс интервала: <b>±{interval_jitter} сек</b>\n"
            f"Мин. плечо: <b>{btc_min_lev}</b>\n\n"
            "<b>Условия входа:</b>\n"
            f"Коэф дисбаланса: <b>×{imb_ratio:g}</b> (одна сторона vs другая)\n"
            f"Удержание (мин. перевес): <b>×{sus_ratio:g}</b>\n"
            f"Удержание: <b>≥{sus_sec} сек</b>\n"
            f"Разброс удержания: <b>±{sus_jitter} сек</b>\n"
            f"Мин. объём стороны: <b>${strong_str}</b>\n"
            f"Задержка после тест-ордера: <b>{test_delay} сек</b>\n\n"
            "Окна/сна нет."
        )
    else:
        text = (
            "🪙 <b>Настройки Биткоина</b>\n\n"
            "Режим: <b>📊 Обычный</b>\n"
            f"Мин. плечо: <b>{btc_min_lev}</b>\n"
            f"Окно сделок: <b>{window_n}</b>\n"
            f"Мин. % профита за окно: <b>{window_pct:g}%</b> (от стартового баланса)\n"
            f"Отдых между сделками: <b>{rest_min}-{rest_max} сек</b>\n"
            f"Старт сна: <b>{sleep_init} сек</b>\n"
            f"Шаг сна вверх: <b>+{sleep_up} сек</b> за каждый стоп\n"
            f"Шаг сна вниз: <b>-{sleep_down} сек</b> за каждые <b>{streak}</b> успехов\n"
            f"Мин. сон: <b>{sleep_min} сек</b>\n"
            f"Задержка после тест-ордера: <b>{test_delay} сек</b>"
        )
    await render(bot, cb.from_user.id, text,
                 kb.kb_admin_config_btc(lang, btc_min_lev,
                                         window_n, window_pct,
                                         rest_min, rest_max,
                                         sleep_init, sleep_up,
                                         sleep_down, streak, sleep_min,
                                         mode=mode,
                                         trade_interval_sec=pt_interval,
                                         trade_interval_jitter_sec=interval_jitter,
                                         imbalance_ratio=imb_ratio,
                                         sustained_ratio=sus_ratio,
                                         sustained_sec=sus_sec,
                                         sustained_jitter_sec=sus_jitter,
                                         min_strong_side_usd=min_strong,
                                         test_order_delay_sec=test_delay))
    await cb.answer()

@router.callback_query(F.data == "adm_cfg_btc_mode")
async def on_adm_cfg_btc_mode(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    cur = await dao.get_btc_mode()
    new = "imbalance" if cur == "interval" else "interval"
    await dao.set_btc_mode(new)
    await cb.answer(
        "✅ Режим: ⏱ Интервал" if new == "interval"
        else "✅ Режим: 📊 Обычный",
        show_alert=False,
    )
    # Перерисовываем меню (новый режим применится к сессиям при следующем запуске).
    await on_adm_cfg_btc(cb, bot, state)

@router.callback_query(F.data == "adm_cfg_btc_pt_interval")
async def on_adm_cfg_btc_pt_interval(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_trade_interval_sec()
    await state.set_state(AFSM.wait_btc_pt_interval)
    await render(bot, cb.from_user.id,
                 f"Интервал между сделками: <b>{cur} сек</b>\n\n"
                 f"В режиме «Интервал» следующий вход разрешён не раньше, "
                 f"чем через столько секунд после закрытия предыдущей сделки "
                 f"(300 = «1 раз в 5 минут»). Условия объёма те же: дисбаланс "
                 f"×4 + перевес ×2 держится ≥15с + подтверждение фьючерсами.\n"
                 f"Отправьте целое число секунд (≥ 0).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_pt_interval)
async def on_btc_pt_interval_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_trade_interval_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Интервал между сделками: {value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_interval_jitter")
async def on_adm_cfg_btc_interval_jitter(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_trade_interval_jitter_sec()
    await state.set_state(AFSM.wait_btc_interval_jitter)
    await render(bot, cb.from_user.id,
                 f"Разброс интервала: <b>±{cur} сек</b>\n\n"
                 f"К интервалу между сделками добавляется случайное значение "
                 f"в диапазоне ±N секунд (при интервале 300 и разбросе 50 — "
                 f"реальная пауза 250–350с), чтобы входы не были строго периодичными.\n"
                 f"Отправьте целое число секунд (≥ 0).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_interval_jitter)
async def on_btc_interval_jitter_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_trade_interval_jitter_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Разброс интервала: ±{value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_imb_ratio")
async def on_adm_cfg_btc_imb_ratio(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_imbalance_ratio()
    await state.set_state(AFSM.wait_btc_imb_ratio)
    await render(bot, cb.from_user.id,
                 f"Коэф дисбаланса: <b>×{cur:g}</b>\n\n"
                 f"Во сколько раз объём заявок одной стороны должен превышать "
                 f"другую, чтобы был сигнал.\n"
                 f"Отправьте число (например 4 или 3.5).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_imb_ratio)
async def on_btc_imb_ratio_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", ".").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_imbalance_ratio(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Коэф дисбаланса: ×{value:g}", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sus_ratio")
async def on_adm_cfg_btc_sus_ratio(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_sustained_ratio()
    await state.set_state(AFSM.wait_btc_sus_ratio)
    await render(bot, cb.from_user.id,
                 f"Удержание (мин. перевес): <b>×{cur:g}</b>\n\n"
                 f"Какой минимальный перевес объёма в одну сторону должен "
                 f"держаться в течение времени удержания, чтобы войти.\n"
                 f"Отправьте число (например 2 или 1.5).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sus_ratio)
async def on_btc_sus_ratio_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", ".").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sustained_ratio(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Удержание (мин. перевес): ×{value:g}", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sus_sec")
async def on_adm_cfg_btc_sus_sec(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_sustained_sec()
    await state.set_state(AFSM.wait_btc_sus_sec)
    await render(bot, cb.from_user.id,
                 f"Время удержания: <b>≥{cur} сек</b>\n\n"
                 f"Сколько секунд перевес объёма должен держаться, прежде чем "
                 f"откроется сделка.\n"
                 f"Отправьте целое число секунд (≥ 0).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sus_sec)
async def on_btc_sus_sec_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sustained_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Время удержания: ≥{value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sus_jitter")
async def on_adm_cfg_btc_sus_jitter(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_sustained_jitter_sec()
    await state.set_state(AFSM.wait_btc_sus_jitter)
    await render(bot, cb.from_user.id,
                 f"Разброс удержания: <b>±{cur} сек</b>\n\n"
                 f"К времени удержания добавляется случайное значение ±N секунд "
                 f"(при удержании 15 и разбросе 5 — реально нужно держать 10–20с), "
                 f"чтобы вход не срабатывал строго по одному порогу. Значение "
                 f"фиксируется на каждый эпизод дисбаланса.\n"
                 f"Отправьте целое число секунд (≥ 0).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sus_jitter)
async def on_btc_sus_jitter_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sustained_jitter_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Разброс удержания: ±{value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_min_strong")
async def on_adm_cfg_btc_min_strong(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_min_strong_side_usd()
    cur_str = f"{cur:,.0f}".replace(",", " ")
    await state.set_state(AFSM.wait_btc_min_strong)
    await render(bot, cb.from_user.id,
                 f"Мин. объём стороны: <b>${cur_str}</b>\n\n"
                 f"Абсолютный минимум объёма (в $) сильной стороны в окне, "
                 f"ниже которого сигнала нет.\n"
                 f"Отправьте число в USDT (например 500000).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_min_strong)
async def on_btc_min_strong_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    raw = (msg.text or "").replace(",", ".").replace(" ", "").strip()
    try:
        value = float(raw)
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_min_strong_side_usd(value)
    await state.clear()
    out = f"{value:,.0f}".replace(",", " ")
    await render(bot, msg.from_user.id,
                 f"✅ Мин. объём стороны: ${out}", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_wfa_toggle")
async def on_adm_cfg_wfa_toggle(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    cur = await dao.get_withdraw_from_account_enabled()
    new = not cur
    await dao.set_withdraw_from_account_enabled(new)
    await cb.answer(
        ("✅ Вывод с аккаунта теперь ВКЛ для всех юзеров"
         if new else "✅ Вывод с аккаунта теперь только для админов"),
        show_alert=True,
    )
    
    await on_adm_cfg(cb, bot, state)

@router.callback_query(F.data == "adm_cfg_stop_price")
async def on_adm_cfg_stop_price(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_stop_price()
    await state.set_state(AFSM.wait_stop_price)
    await render(
        bot, cb.from_user.id,
        f"Текущая цена стопа: <b>${cur:.2f}</b>\n\nОтправьте новую цену в USDT.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_stop_price)
async def on_stop_price_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.", _kb_back_to("adm_cfg", lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_stop_price(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_stats_min_token")
async def on_adm_cfg_stats_min_token(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_stats_top_min_token_per_day()
    await state.set_state(AFSM.wait_stats_min_token)
    await render(
        bot, cb.from_user.id,
        f"🏆 <b>Топ токены · показываем токены от</b>\n\n"
        f"Текущее: <b>${cur:.2f}/день</b>\n\n"
        f"Токены со средним доходом за сутки ниже этой суммы не показываются юзерам. "
        f"Отправьте число в USDT (0 = показывать все).",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_stats_min_token)
async def on_stats_min_token_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.", _kb_back_to("adm_cfg", lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_stats_top_min_token_per_day(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_max_bal_delta")
async def on_adm_cfg_max_bal_delta(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_max_balance_target_delta()
    await state.set_state(AFSM.wait_max_balance_delta)
    await render(
        bot, cb.from_user.id,
        f"Текущая макс. дельта (balance-target): <b>${cur:.2f}</b>\n\n"
        f"Отправьте новое число в USDT (на сколько максимум юзер может поднять таргет от баланса).",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_max_balance_delta)
async def on_max_bal_delta_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.", _kb_back_to("adm_cfg", lang)); return
    if value <= 0:
        await render(bot, msg.from_user.id, "❌ Должно быть > 0.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_max_balance_target_delta(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_max_trades")
async def on_adm_cfg_max_trades(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_max_trades_target()
    await state.set_state(AFSM.wait_max_trades)
    await render(
        bot, cb.from_user.id,
        f"Текущий макс. таргет по сделкам: <b>{cur}</b>\n\n"
        f"Отправьте новое целое число (верхняя граница для trades-target).",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_max_trades)
async def on_max_trades_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.", _kb_back_to("adm_cfg", lang)); return
    if value <= 0:
        await render(bot, msg.from_user.id, "❌ Должно быть > 0.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_max_trades_target(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_max_run_min")
async def on_adm_cfg_max_run_min(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_session_max_run_min()
    await state.set_state(AFSM.wait_max_run_min)
    await render(
        bot, cb.from_user.id,
        f"⏲ Макс. время прокрута: <b>{f'{cur} мин' if cur > 0 else 'выкл'}</b>\n\n"
        f"Отправьте число минут — сессия старше этого времени с момента старта "
        f"останавливается (stopped).\n<b>0</b> = без лимита.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_max_run_min)
async def on_max_run_min_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     _kb_back_to("adm_cfg", lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Не может быть отрицательным.",
                     _kb_back_to("adm_cfg", lang)); return
    await dao.set_session_max_run_min(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_reboot_interval")
async def on_adm_cfg_reboot_interval(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_server_reboot_interval_min()
    await state.set_state(AFSM.wait_reboot_interval_min)
    await render(
        bot, cb.from_user.id,
        f"♻️ Ребут серверов: <b>{f'{cur} мин' if cur > 0 else 'выкл'}</b>\n\n"
        f"Отправьте число минут — каждый сервер планово ребутится с этим "
        f"интервалом. Сессия паузится и продолжается на том же сервере, очередь "
        f"не трогается, простой не входит в лимит прокрута.\n<b>0</b> = выкл.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_reboot_interval_min)
async def on_reboot_interval_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     _kb_back_to("adm_cfg", lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Не может быть отрицательным.",
                     _kb_back_to("adm_cfg", lang)); return
    await dao.set_server_reboot_interval_min(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_trades_retention")
async def on_adm_cfg_trades_retention(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_trades_retention_min()
    await state.set_state(AFSM.wait_trades_retention_min)
    await render(
        bot, cb.from_user.id,
        f"🗂 Хранение истории сделок: <b>{f'{cur} мин' if cur > 0 else 'не удалять'}</b>\n\n"
        f"Отправьте число минут — сделки старше этого времени удаляются из "
        f"локальной SQLite-базы бота (чистка раз в 3 часа).\n"
        f"Напр. <b>1440</b> = 24 часа. <b>0</b> = не удалять.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_trades_retention_min)
async def on_trades_retention_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     _kb_back_to("adm_cfg", lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Не может быть отрицательным.",
                     _kb_back_to("adm_cfg", lang)); return
    await dao.set_trades_retention_min(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_token_help")
async def on_adm_cfg_token_help(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_token_help_url()
    await state.set_state(AFSM.wait_token_help_url)
    await render(
        bot, cb.from_user.id,
        f"❓ <b>Ссылка «Что выбрать»</b>\n\n"
        f"Текущая: <b>{html.escape(cur) if cur else 'не задана'}</b>\n\n"
        f"Кнопка показывается юзеру в флоу выбора токена и ведёт по этой ссылке.\n"
        f"Отправьте URL (http/https) или <code>-</code> чтобы убрать кнопку.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_token_help_url)
async def on_token_help_url_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    raw = (msg.text or "").strip()
    if raw in ("-", "—", ""):
        await dao.set_token_help_url("")
    elif raw.startswith("http://") or raw.startswith("https://"):
        await dao.set_token_help_url(raw)
    else:
        await render(bot, msg.from_user.id,
                     "❌ Нужен URL вида https://… или «-» чтобы убрать.",
                     _kb_back_to("adm_cfg", lang))
        return
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_btc_min_lev")
async def on_adm_cfg_btc_min_lev(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_min_leverage()
    await state.set_state(AFSM.wait_btc_min_leverage)
    await render(
        bot, cb.from_user.id,
        f"Минимальное плечо для Биткоина: <b>{cur}</b>\n\n"
        f"Отправьте новое целое число (≥ 1). Максимум берётся "
        f"из биржи (потолок 500).",
        kb.kb_back_admin(lang),
    )
    await cb.answer()

@router.message(AFSM.wait_btc_min_leverage)
async def on_btc_min_leverage_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_min_leverage(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Мин. плечо Биткоина: {value}", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_coll_pct")
async def on_adm_cfg_btc_coll_pct(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_collateral_pct()
    await state.set_state(AFSM.wait_btc_coll_pct)
    await render(bot, cb.from_user.id,
                 f"Комиссия с прибыли по Биткоину: <b>{cur:g}%</b>\n\n"
                 f"Сколько процентов с профита забирает сервис при успешном "
                 f"завершении BTC-сессии. Этот % НЕ зависит от пер-юзерского "
                 f"<code>collateral_pct</code> (тот — только для альт-токенов).\n\n"
                 f"Отправьте новое число (например 40 или 30.5).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_coll_pct)
async def on_btc_coll_pct_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", ".").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0 or value > 100:
        await render(bot, msg.from_user.id, "❌ Должно быть от 0 до 100.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_collateral_pct(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Комиссия с прибыли по Биткоину: {value:g}%",
                 kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_window_n")
async def on_adm_cfg_btc_window_n(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_window_trades()
    await state.set_state(AFSM.wait_btc_window_n)
    await render(bot, cb.from_user.id,
                 f"Окно сделок: <b>{cur}</b>\n\n"
                 f"Сколько последних сделок суммируем для проверки порога.\n"
                 f"Отправьте целое число (≥ 1).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_window_n)
async def on_btc_window_n_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_window_trades(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Окно сделок: {value}", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_window_pct")
async def on_adm_cfg_btc_window_pct(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_window_min_pct()
    await state.set_state(AFSM.wait_btc_window_pct)
    await render(bot, cb.from_user.id,
                 f"Мин. % профита за окно: <b>{cur:g}%</b>\n\n"
                 f"Если сумма PnL последних N сделок < этого % от стартового "
                 f"баланса — сессия уходит в сон.\n"
                 f"Отправьте число (например 25 или 12.5).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_window_pct)
async def on_btc_window_pct_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", ".").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_window_min_pct(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Мин. % профита за окно: {value:g}%", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_rest")
async def on_adm_cfg_btc_rest(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    rmin = await dao.get_btc_rest_min_sec()
    rmax = await dao.get_btc_rest_max_sec()
    await state.set_state(AFSM.wait_btc_rest)
    await render(bot, cb.from_user.id,
                 f"Отдых между сделками: <b>{rmin}-{rmax} сек</b>\n\n"
                 f"После каждой сделки бот ждёт случайное время в этом диапазоне.\n"
                 f"Отправьте два числа через пробел: <code>мин макс</code> "
                 f"(например <code>10 60</code>).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_rest)
async def on_btc_rest_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").replace(",", " ").split()
    try:
        rmin, rmax = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        await render(bot, msg.from_user.id, "❌ Нужно два числа: мин макс.",
                     kb.kb_back_admin(lang)); return
    if rmin < 0 or rmax < 1 or rmin > rmax:
        await render(bot, msg.from_user.id, "❌ Условие: 0 ≤ мин ≤ макс.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_rest_min_sec(rmin)
    await dao.set_btc_rest_max_sec(rmax)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Отдых между сделками: {rmin}-{rmax} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_test_delay")
async def on_adm_cfg_btc_test_delay(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_test_order_delay_sec()
    await state.set_state(AFSM.wait_btc_test_delay)
    await render(bot, cb.from_user.id,
                 f"Задержка после тест-ордера: <b>{cur} сек</b>\n\n"
                 f"Пауза после каждого пробного/префлайт ордера в BTC-флоу, "
                 f"чтобы тестовые ордера не шли подряд и не ловили риск-контроль.\n"
                 f"Отправьте число (≥ 0).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_test_delay)
async def on_btc_test_delay_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_test_order_delay_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Задержка после тест-ордера: {value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sleep_init")
async def on_adm_cfg_btc_sleep_init(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_sleep_initial_sec()
    await state.set_state(AFSM.wait_btc_sleep_init)
    await render(bot, cb.from_user.id,
                 f"Старт сна: <b>{cur} сек</b>\n\n"
                 f"Длительность первого сна при стопе. Отправьте число (≥ 1).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sleep_init)
async def on_btc_sleep_init_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sleep_initial_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Старт сна: {value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sleep_up")
async def on_adm_cfg_btc_sleep_up(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_sleep_step_up_sec()
    await state.set_state(AFSM.wait_btc_sleep_up)
    await render(bot, cb.from_user.id,
                 f"Шаг сна вверх: <b>+{cur} сек</b>\n\n"
                 f"На сколько растёт длительность сна за каждый стоп. "
                 f"Отправьте число (≥ 0).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sleep_up)
async def on_btc_sleep_up_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 0.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sleep_step_up_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Шаг сна вверх: +{value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sleep_down")
async def on_adm_cfg_btc_sleep_down(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    step = await dao.get_btc_sleep_step_down_sec()
    streak = await dao.get_btc_sleep_success_streak()
    await state.set_state(AFSM.wait_btc_sleep_down)
    await render(bot, cb.from_user.id,
                 f"Шаг сна вниз: <b>-{step} сек</b> за каждые <b>{streak}</b> успехов\n\n"
                 f"Отправьте два числа через пробел: <code>шаг успехи</code> "
                 f"(например <code>40 5</code>).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sleep_down)
async def on_btc_sleep_down_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").replace(",", " ").split()
    try:
        step, streak = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        await render(bot, msg.from_user.id, "❌ Нужно два числа: шаг успехи.",
                     kb.kb_back_admin(lang)); return
    if step < 0 or streak < 1:
        await render(bot, msg.from_user.id, "❌ Условие: шаг ≥ 0, успехи ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sleep_step_down_sec(step)
    await dao.set_btc_sleep_success_streak(streak)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Шаг сна вниз: -{step} сек за {streak} успехов",
                 kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_btc_sleep_min")
async def on_adm_cfg_btc_sleep_min(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_btc_sleep_min_sec()
    await state.set_state(AFSM.wait_btc_sleep_min)
    await render(bot, cb.from_user.id,
                 f"Мин. сон: <b>{cur} сек</b>\n\n"
                 f"Нижний предел длительности сна. Отправьте число (≥ 1).",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_btc_sleep_min)
async def on_btc_sleep_min_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1:
        await render(bot, msg.from_user.id, "❌ Должно быть ≥ 1.",
                     kb.kb_back_admin(lang)); return
    await dao.set_btc_sleep_min_sec(value)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Мин. сон: {value} сек", kb.kb_back_admin(lang))

@router.callback_query(F.data == "adm_cfg_freeze_per_trade")
async def on_adm_cfg_freeze_per_trade(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_freeze_per_trade_usd()
    await state.set_state(AFSM.wait_freeze_per_trade)
    await render(
        bot, cb.from_user.id,
        f"Текущий залог за сделку: <b>${cur:.2f}</b>\n\n"
        f"Отправьте новое число в USDT (сколько резервируем на каждую сделку при trades-target).",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_freeze_per_trade)
async def on_freeze_per_trade_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.", _kb_back_to("adm_cfg", lang)); return
    if value <= 0:
        await render(bot, msg.from_user.id, "❌ Должно быть > 0.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_freeze_per_trade_usd(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_rl_cooldown")
async def on_adm_cfg_rl_cooldown(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_rate_limit_cooldown_sec()
    await state.set_state(AFSM.wait_rate_limit_cooldown)
    await render(
        bot, cb.from_user.id,
        f"Текущая задержка: <b>{cur} сек</b>\n\n"
        f"Это пауза между попытками открыть ордер, на которую бот переключает "
        f"скрипт, если MEXC троттлит (≥3 \"Requests are too frequent\" в логах).\n\n"
        f"Введите новое значение в секундах (10–600).",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_rate_limit_cooldown)
async def on_rl_cooldown_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Нужно целое число.", _kb_back_to("adm_cfg", lang)); return
    if value < 10 or value > 600:
        await render(bot, msg.from_user.id, "❌ Должно быть от 10 до 600.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_rate_limit_cooldown_sec(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_warmup_url")
async def on_adm_cfg_warmup_url(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_warmup_url()
    await state.set_state(AFSM.wait_warmup_url)
    await render(
        bot, cb.from_user.id,
        t(lang, "admin_warmup_url_title", url=cur) + "\n\n"
        + t(lang, "admin_warmup_url_ask"),
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_warmup_url)
async def on_warmup_url_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    url = (msg.text or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        await render(bot, msg.from_user.id, t(lang, "admin_warmup_url_invalid"),
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_warmup_url(url)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_rl_grace")
async def on_adm_cfg_rl_grace(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_rate_limit_grace_sec()
    await state.set_state(AFSM.wait_rate_limit_grace)
    await render(
        bot, cb.from_user.id,
        f"Текущее grace-окно: <b>{cur} сек</b>\n\n"
        f"После повышения задержки бот ждёт это время. Если после него "
        f"rate-limit всё ещё держится — сессия финализируется.\n\n"
        f"Введите новое значение в секундах (60–3600).",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_rate_limit_grace)
async def on_rl_grace_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Нужно целое число.", _kb_back_to("adm_cfg", lang)); return
    if value < 60 or value > 3600:
        await render(bot, msg.from_user.id, "❌ Должно быть от 60 до 3600.", _kb_back_to("adm_cfg", lang)); return
    await dao.set_rate_limit_grace_sec(value)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_pos_freq_delay")
async def on_adm_cfg_pos_freq_delay(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur_min = await dao.get_pos_freq_delay_min_sec()
    cur_max = await dao.get_pos_freq_delay_max_sec()
    await state.set_state(AFSM.wait_pos_freq_delay)
    await render(
        bot, cb.from_user.id,
        f"Текущая вилка: <b>{cur_min}–{cur_max} сек</b>\n\n"
        f"При лимите частоты открытия позиций (MEXC: \"position-opening "
        f"frequency ... temporarily limited\") бот не останавливает сессию, "
        f"а уводит все межсделочные задержки в эту вилку (пауза выбирается "
        f"случайно в диапазоне).\n\n"
        f"Введите два числа через пробел — мин и макс в секундах (10–600), "
        f"например: <code>60 100</code>.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_pos_freq_delay)
async def on_pos_freq_delay_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").replace("-", " ").replace("–", " ").split()
    try:
        vmin, vmax = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        await render(bot, msg.from_user.id,
                     "❌ Нужно два целых числа через пробел, например: 60 100.",
                     _kb_back_to("adm_cfg", lang)); return
    if vmin < 10 or vmax > 600:
        await render(bot, msg.from_user.id, "❌ Значения должны быть от 10 до 600.",
                     _kb_back_to("adm_cfg", lang)); return
    if vmax <= vmin:
        await render(bot, msg.from_user.id, "❌ Макс должен быть больше мин.",
                     _kb_back_to("adm_cfg", lang)); return
    await dao.set_pos_freq_delay_min_sec(vmin)
    await dao.set_pos_freq_delay_max_sec(vmax)
    await state.clear()
    # Сразу применяем новую вилку к активным сессиям, которые уже на ней.
    try:
        await scheduler_svc.apply_pos_freq_delay_to_active()
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "apply_pos_freq_delay_to_active failed: %s", exc)
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_grant_stops")
async def on_adm_cfg_grant_stops(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_grant_stops)
    await render(
        bot, cb.from_user.id,
        "Введите: <code>@username N</code> или <code>user_id N</code>\n"
        "где N — сколько бесплатных стопов начислить.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_grant_stops)
async def on_grant_stops_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parts = (msg.text or "").strip().split()
    if len(parts) != 2:
        await render(bot, msg.from_user.id, "❌ Формат: @username N", _kb_back_to("adm_cfg", lang)); return
    who, n_text = parts
    try:
        n = int(n_text)
    except ValueError:
        await render(bot, msg.from_user.id, "❌ N должно быть числом.", _kb_back_to("adm_cfg", lang)); return
    target = None
    if who.startswith("@"):
        target = await dao.get_user_by_username(who[1:])
    else:
        try:
            target = await dao.get_user(int(who))
        except ValueError:
            target = None
    if not target:
        await render(bot, msg.from_user.id, "❌ Пользователь не найден.", _kb_back_to("adm_cfg", lang)); return
    await dao.grant_free_stops(target["user_id"], n)
    await state.clear()
    await render(
        bot, msg.from_user.id,
        f"✅ Юзеру @{target.get('username','')} начислено бесплатных стопов: {n}",
        _kb_back_to("adm_cfg", lang),
    )

@router.callback_query(F.data == "adm_servers")
async def on_adm_servers(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_server)
    await state.update_data(edit_host="")
    await _render_servers_screen(bot, cb.from_user.id, lang, refresh=False)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_servers_pg:"))
async def on_adm_servers_pg(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    try:
        page = int(cb.data.split(":", 1)[1])
    except Exception:
        page = 0
    await state.set_state(AFSM.wait_server)
    await state.update_data(edit_host="")
    await _render_servers_screen(bot, cb.from_user.id, lang, refresh=False, page=page)
    await cb.answer()

@router.callback_query(F.data == "adm_servers_refresh")
async def on_adm_servers_refresh(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_server)
    await state.update_data(edit_host="")
    await cb.answer("проверяю серверы…")
    await _render_servers_screen(bot, cb.from_user.id, lang, refresh=True)

@router.callback_query(F.data == "adm_srv_reconcile")
async def on_adm_srv_reconcile(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await render(
        bot, cb.from_user.id,
        "🧹 <b>Вернуть зависшие сессии в очередь</b>\n\n"
        "Сессии в статусе <b>trading</b>, чей сервер не среди активных (удалён/"
        "отключён/переименён) — их скрипт нигде не крутится. Они вернутся в очередь "
        "с <b>приоритетом</b> и зайдут в торговлю первыми на свободном сервере.\n\n"
        "Продолжить?",
        kb.kb_confirm_action("adm_srv_reconcile_go", "adm_servers", lang),
    )
    await cb.answer()

@router.callback_query(F.data == "adm_srv_reconcile_go")
async def on_adm_srv_reconcile_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await cb.answer("обрабатываю…")
    n = await scheduler_svc.requeue_orphan_sessions()
    header = (f"🧹 Возвращено в очередь (приоритетно): <b>{n}</b>"
              if n else "🧹 Зависших сессий не найдено.")
    await state.set_state(AFSM.wait_server)
    await state.update_data(edit_host="")
    await _render_servers_screen(bot, cb.from_user.id, lang, header)

@router.callback_query(F.data.startswith("adm_srv_edit:"))
async def on_server_edit(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True)
        return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_server(host)
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not srv:
        await cb.answer("server not found", show_alert=True)
        return
    await state.set_state(AFSM.wait_server)
    await state.update_data(edit_host=host)
    await render(
        bot,
        cb.from_user.id,
        "✏️ Редактирование сервера\n\n"
        f"Текущие данные:\n<code>{html.escape(srv['host'])} {srv['port']} "
        f"{html.escape(srv['user'])} {html.escape(srv['password'])}</code>\n\n"
        "Отправьте новые данные в формате:\n<code>host port user password</code>",
        kb.kb_back_admin(lang),
    )
    await cb.answer()

@router.message(AFSM.wait_server)
async def on_server_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    text = (msg.text or "").strip()
    await _delete_user_message(msg)
    parts = text.split()
    data = await state.get_data()
    edit_host = (data or {}).get("edit_host") or ""
    if len(parts) == 2 and parts[0].lower() == "del":
        srv_doc = await dao.get_server(parts[1])
        await dao.delete_server(parts[1])
        if srv_doc:
            ssh.drop_pooled(srv_doc)
        await state.clear()
        await state.set_state(AFSM.wait_server)
        await state.update_data(edit_host="")
        await _render_servers_screen(bot, msg.from_user.id, lang, f"🗑 Сервер {html.escape(parts[1])} удалён.")
        return
    if len(parts) == 4:
        host, port, user_, pw = parts
        try:
            port_i = int(port)
        except ValueError:
            await render(bot, msg.from_user.id, "❌ Порт.", kb.kb_back_admin(lang)); return
        label = html.escape(f"{user_}@{host}:{port_i}")
        await render(bot, msg.from_user.id, f"🔍 Проверяю сервер <b>{label}</b>...", kb.kb_back_admin(lang))
        srv = {"host": host, "port": port_i, "user": user_, "password": pw}
        report = await ssh.validate(srv)
        header_lines = _server_check_report_lines(report)
        if edit_host:
            existing = await dao.get_server(edit_host)
            last_reboot = float((existing or {}).get("last_reboot") or 0.0)
            await dao.update_server(
                edit_host,
                host=host,
                port=port_i,
                user=user_,
                password=pw,
                status=report["status"],
                last_reboot=last_reboot,
            )
            action_line = f"✏️ Сервер {label} обновлён."
        else:
            await dao.add_server(host, port_i, user_, pw)
            await dao.update_server(host, status=report["status"])
            await state.clear()
            await state.set_state(AFSM.wait_server)
            await state.update_data(edit_host="")
            if not scripts_svc.all_present():
                miss = ", ".join(scripts_svc.missing())
                summary = [
                    f"➕ Сервер {label} добавлен.",
                    f"Статус: {html.escape(report['status'])}",
                    "",
                    f"⚠️ В кэше бота ещё нет файлов: <code>{html.escape(miss)}</code>.",
                    "Загрузите их в «📦 Скрипты» и нажмите «🔧 Установить»",
                    "у сервера, либо «🔧 Полная установка на все серверы».",
                ]
                await _render_servers_screen(bot, msg.from_user.id, lang, "\n".join(summary))
                return
            header = (
                f"➕ Сервер <b>{label}</b> добавлен — выполняю первичную установку.\n"
                f"🔧 <b>Подготовка {html.escape(ssh.server_label(srv))}</b>"
            )
            asyncio.create_task(_run_provision_single(
                bot, msg.from_user.id, lang, srv,
                header=header, back_kb=kb.kb_back_admin(lang),
                recreate_venv=True,
            ))
            return
        await state.clear()
        await state.set_state(AFSM.wait_server)
        await state.update_data(edit_host="")
        summary = [action_line, f"Статус: {html.escape(report['status'])}", ""] + header_lines
        await _render_servers_screen(bot, msg.from_user.id, lang, "\n".join(summary))
        return
    await render(bot, msg.from_user.id, "❌ Формат.", kb.kb_back_admin(lang))

ADMIN_SESSIONS_PAGE_SIZE = 5


@router.callback_query(F.data == "adm_sessions")
async def on_adm_sessions(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await _render_adm_sessions_page(cb, bot, state, 0)


@router.callback_query(F.data.startswith("adm_sessions_pg:"))
async def on_adm_sessions_pg(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    try:
        page = int(cb.data.split(":", 1)[1])
    except Exception:
        page = 0
    await _render_adm_sessions_page(cb, bot, state, page)


async def _render_adm_sessions_page(cb: CallbackQuery, bot: Bot,
                                    state: FSMContext, page: int) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    sessions = await dao.list_sessions_by_status("queued", "claiming", "trading")

    sessions = [s for s in sessions if (s.get("kind") or "alt") != "btc"]
    if not sessions:
        await render(bot, cb.from_user.id, "Нет активных альт-сессий.", kb.kb_back_admin(lang))
        await cb.answer(); return

    total = len(sessions)
    pages = max(1, (total + ADMIN_SESSIONS_PAGE_SIZE - 1) // ADMIN_SESSIONS_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    page_sessions = sessions[page * ADMIN_SESSIONS_PAGE_SIZE:
                             (page + 1) * ADMIN_SESSIONS_PAGE_SIZE]

    lines = [f"📊 <b>Активные альт-сессии</b> ({total})  ·  стр. {page + 1}/{pages}", ""]
    rows: list[list[InlineKeyboardButton]] = []
    now = time.time()
    sep = "━━━━━━━━━━━━━━━━━━━━━━━━━"
    token_cache: dict[str, dict | None] = {}
    for s in page_sessions:
        trades_1m, trades_15m, trades_1h, trades_total = _session_trade_windows(s, now)
        start = float(s.get("start_balance") or 0)
        current = float(s.get("current_balance") or start)
        ttype = s.get("target_type") or "balance"
        profit = float(s.get("pnl_accumulated") or 0) + float(s.get("last_pnl_total") or 0)
        host = s.get("server_host") or "—"
        status = s.get("status", "")
        acc_name = html.escape(str(s.get("account_name") or ""))
        symbol_raw = str(s.get("symbol_mexc") or "")
        symbol = html.escape(symbol_raw)
        leverage = int(s.get("leverage") or 0)
        freeze = float(s.get("freeze_amount") or 0)

        # Средняя задержка между сделками = середина текущей вилки.
        if symbol_raw not in token_cache:
            token_cache[symbol_raw] = await dao.get_token(symbol_raw) if symbol_raw else None
        d_lo, d_hi = config_builder.session_delay_vilka(s, token_cache.get(symbol_raw))
        d_avg = (d_lo + d_hi) / 2 if d_hi > d_lo else d_lo
        if d_hi > d_lo:
            delay_line = (f"⏱ Ср. задержка: <b>{d_avg:.0f} сек</b> "
                          f"(вилка {d_lo:.0f}–{d_hi:.0f})")
        else:
            delay_line = f"⏱ Ср. задержка: <b>{d_avg:.0f} сек</b>"
        if s.get("pos_freq_state") == "forked":
            delay_line += "  ⚠️ POS-FREQ"

        if ttype == "trades":
            n_target = int(s.get("target_trades") or 0)
            pct = int(round(trades_total / n_target * 100)) if n_target > 0 else 0
            progress_line = f"🎯 Прогресс: {trades_total} / {n_target} сделок  ({pct}%)"
        else:
            target = float(s.get("target_balance") or 0)
            target_profit = float(s.get("target_profit") or 0) or max(0.0, target - start)
            pct = int(round(profit / target_profit * 100)) if target_profit > 0 else 0
            pct = max(0, min(100, pct))
            progress_line = f"🎯 Прогресс: ${current:.2f} / ${target:.2f}  ({pct}%)"

        if status == "trading":
            status_line = f"🟢 trading  ·  🖥 <code>{html.escape(host)}</code>"
        elif status == "claiming":
            status_line = f"🟡 claiming  ·  🖥 <code>{html.escape(host)}</code>"
        else:
            status_line = "⏳ queued  ·  🖥 <i>ожидает свободный</i>"

        acc_balance = current
        cookie = ""
        owner_label = ""
        bot_free = 0.0
        bot_frozen = 0.0
        uid = s.get("user_id")
        acc_idx = s.get("account_idx")
        if uid is not None and acc_idx is not None:
            try:
                acc_doc = await dao.get_account(int(uid), int(acc_idx))
                if acc_doc:
                    acc_balance = float(acc_doc.get("balance") or current)
                    cookie = acc_doc.get("web_cookie") or s.get("web_cookie", "")
            except Exception:
                cookie = s.get("web_cookie", "")
        if not cookie:
            cookie = s.get("web_cookie", "")
        if uid is not None:
            try:
                owner = await dao.get_user(int(uid))
                if owner:
                    nick = owner.get("username") or ""
                    full = owner.get("full_name") or ""
                    if nick:
                        owner_label = f"@{nick} ({uid})"
                    elif full:
                        owner_label = f"{full} ({uid})"
                    else:
                        owner_label = str(uid)
                    bot_free = float(owner.get("deposit_free") or 0)
                    bot_frozen = float(owner.get("deposit_frozen") or 0)
                else:
                    owner_label = str(uid)
            except Exception:
                owner_label = str(uid)

        lines.append(sep)
        lines.append(f"👤 <b>{acc_name}</b>  ·  {symbol}")
        if owner_label:
            lines.append(f"🧑 Владелец: {html.escape(owner_label)}")
        lines.append(status_line)
        lines.append("")
        lines.append(progress_line)
        lines.append(f"💼 Баланс аккаунта MEXC: ${acc_balance:.2f}")
        lines.append(f"🤖 Баланс в боте: ${bot_free:.2f} свободно / "
                     f"${bot_frozen:.2f} заморожено")
        if cookie:
            lines.append("🍪 Cookie:")
            lines.append(f"<code>{html.escape(cookie)}</code>")
        lines.append("")
        lines.append(f"⚡ Плечо: {leverage}x   🔒 Заморожено: ${freeze:.2f}")
        lines.append(delay_line)
        lines.append(f"⏱ Время: {_session_duration(s, now)}   "
                     f"💰 Профит: {_signed_usd(profit)}")
        lines.append(f"📈 Сделки: 1м · {trades_1m}   15м · {trades_15m}   "
                     f"1ч · {trades_1h}   всего · {trades_total}")
        lines.append("")

    for s in page_sessions:
        rows.append([InlineKeyboardButton(
            text=f"🛑 Стоп — {s.get('account_name')} {s.get('symbol_mexc')}",
            callback_data=f"adm_sess_stop:{s['_id']}:{page}",
        )])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_sessions_pg:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}",
                                    callback_data=f"adm_sessions_pg:{page}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_sessions_pg:{page + 1}"))
    if len(nav) > 1:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_sessions_pg:{page}"),
                 InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    await state.clear()
    await render(bot, cb.from_user.id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()

@router.callback_query(F.data.startswith("adm_sess_stop:"))
async def on_session_stop_btn(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    parts = cb.data.split(":")
    sid_text = parts[1]
    try:
        page = int(parts[2]) if len(parts) > 2 else 0
    except Exception:
        page = 0
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    from .. import db as dbmod
    sess = await dbmod.get_db().sessions.find_one({"_id": sid})
    if not sess:
        await cb.answer("not found", show_alert=True); return

    if sess.get("status") == "trading" and not await dao.try_lock_session_for_finalize(sid):
        await cb.answer("Сессия уже завершается…", show_alert=True); return
    final_balance = float(sess.get("current_balance") or sess.get("start_balance") or 0)
    await scheduler_svc.finish_session(
        bot, sess, "stopped", final_balance, reason="stopped by admin",
    )
    await cb.answer("✅ Остановлена")

    await _render_adm_sessions_page(cb, bot, state, page)

@router.message(AFSM.wait_session_stop)
async def on_session_stop(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    sid_text = (msg.text or "").strip()
    await _delete_user_message(msg)
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await render(bot, msg.from_user.id, "❌ Неверный id.", kb.kb_back_admin(lang)); return
    from .. import db as dbmod
    sess = await dbmod.get_db().sessions.find_one({"_id": sid})
    if not sess:
        await render(bot, msg.from_user.id, "❌ Не найдено.", kb.kb_back_admin(lang)); return
                   
    if sess.get("status") == "trading" and not await dao.try_lock_session_for_finalize(sid):
        await render(bot, msg.from_user.id, "Сессия уже завершается.", kb.kb_back_admin(lang)); return
    final_balance = float(sess.get("current_balance") or sess.get("start_balance") or 0)
    await scheduler_svc.finish_session(
        bot, sess, "stopped", final_balance, reason="stopped by admin",
    )
    await state.clear()
    await render(bot, msg.from_user.id, "✅ Сессия остановлена.", kb.kb_back_admin(lang))

@router.callback_query(F.data.startswith("adm_srv_toggle:"))
async def on_srv_toggle(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_server(host)
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not srv:
        await cb.answer("not found", show_alert=True); return
    new_enabled = not bool(srv.get("enabled", True))
    await dao.update_server(host, enabled=new_enabled)
    note = ("✅ Сервер включён — снова виден юзерам и доступен под новые сессии."
            if new_enabled else
            "💤 Сервер отключён — пропадает из статистики юзеров и не выдаётся "
            "под новые сессии. Активные сессии на нём (если есть) дойдут до конца.")
    await _render_servers_screen(bot, cb.from_user.id, lang, header=note)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_srv_reboot:"))
async def on_srv_reboot(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_server(host)
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not srv:
        await cb.answer("not found", show_alert=True); return
    await render(bot, cb.from_user.id,
                 f"🔄 Перезагружаю <b>{html.escape(host)}</b>…\n"
                 "Активная сессия (если есть) вернётся в очередь.",
                 kb.kb_back_admin(lang))
    asyncio.create_task(_reboot_and_report(bot, cb.from_user.id, lang, [srv]))
    await cb.answer()

@router.callback_query(F.data == "adm_srv_reboot_all")
async def on_srv_reboot_all(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    servers = await dao.list_servers()
    if not servers:
        await cb.answer("no servers", show_alert=True); return
    await render(bot, cb.from_user.id,
                 f"🔄 Перезагружаю все серверы ({len(servers)})…\n"
                 "Сессии вернутся в очередь, серверы обрабатываются последовательно.",
                 kb.kb_back_admin(lang))
    asyncio.create_task(_reboot_and_report(bot, cb.from_user.id, lang, servers))
    await cb.answer()

@router.callback_query(F.data == "adm_sessions_restart")
async def on_sessions_restart(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    sessions = [s for s in await dao.list_sessions_by_status("trading")
                if s.get("kind") != "btc"]
    n = len(sessions)
    if not n:
        await cb.answer("Нет активных сессий", show_alert=True); return
    await render(
        bot, cb.from_user.id,
        f"♻️ <b>Перезапустить активные сессии</b> ({n} шт)\n\n"
        "Скрипт на каждом сервере будет перезапущен (без ребута ОС):\n"
        "  • применятся обновления кода и конфига, требующие рестарта;\n"
        "  • накопленный PnL сохраняется, сессия остаётся той же;\n"
        "  • короткий простой на время перезапуска.\n\n"
        "BTC-сессии не затрагиваются.",
        kb.kb_confirm_action("adm_sessions_restart_go", "adm_servers", lang,
                             yes_text="♻️ Перезапустить"))
    await cb.answer()

@router.callback_query(F.data == "adm_sessions_restart_go")
async def on_sessions_restart_go(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await render(bot, cb.from_user.id,
                 "♻️ Перезапускаю активные сессии…", kb.kb_back_admin(lang))
    asyncio.create_task(_restart_sessions_and_report(bot, cb.from_user.id, lang))
    await cb.answer()

async def _restart_sessions_and_report(bot: Bot, admin_id: int, lang: str) -> None:
    try:
        ok, failed = await scheduler_svc.restart_all_active_sessions(bot)
    except Exception as exc:
        await render(bot, admin_id, f"❌ Ошибка перезапуска: {html.escape(str(exc))}",
                     kb.kb_back_admin(lang))
        return
    await render(
        bot, admin_id,
        f"♻️ <b>Перезапуск завершён</b>\n\n"
        f"Перезапущено: <b>{ok}</b>\n"
        + (f"⚠️ Не удалось: <b>{failed}</b>\n" if failed else "")
        + "\nОбновления применены.",
        kb.kb_back_admin(lang))

@router.callback_query(F.data.startswith("adm_srv_logs:"))
async def on_srv_logs(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_server(host)
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if not srv:
        await cb.answer("not found", show_alert=True); return

    state = scheduler_svc._servers_state.get(host) or {}
    log_path = state.get("log_path") or ""
    if not log_path:
        try:
            log_path = await ssh.latest_log_path(srv)
        except Exception:
            log_path = ""

    if not log_path:
        await render(bot, cb.from_user.id,
                     f"📜 <b>{html.escape(host)}</b>\nЛоги не найдены.",
                     kb.kb_back_admin(lang))
        await cb.answer(); return

    try:
        text = await ssh.tail_log(srv, log_path, lines=80, max_chars=3500)
    except Exception as exc:
        text = f"ошибка чтения: {exc}"

    body = html.escape(text) if text else "пусто"
    await render(
        bot, cb.from_user.id,
        f"📜 <b>{html.escape(host)}</b>\n<code>{html.escape(log_path)}</code>\n\n<pre>{body}</pre>",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Обновить",
                                  callback_data=f"adm_srv_logs:{host}")],
            [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_servers")],
        ]),
    )
    await cb.answer()

async def _reboot_and_report(bot: Bot, admin_id: int, lang: str, servers: list[dict]) -> None:
    lines = []
    for srv in servers:
        try:
            ok = await scheduler_svc.manual_reboot_server(srv)
            lines.append(f"{'✅' if ok else '⚠️'} {srv['host']}")
        except Exception as exc:
            lines.append(f"❌ {srv['host']}: {exc}")
    await render(bot, admin_id, "Готово:\n" + "\n".join(lines), kb.kb_back_admin(lang))

USERS_PAGE_SIZE = 5

@router.callback_query(F.data == "adm_users")
async def on_adm_users(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await _render_users_page(bot, cb.from_user.id, 0)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_users_pg:"))
async def on_adm_users_pg(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    page = int(cb.data.split(":", 1)[1])
    await _render_users_page(bot, cb.from_user.id, page)
    await cb.answer()

_USER_STATUS_RU = {
    "pending": "Ждёт апрува",
    "approved": "Апрувнут",
    "declined": "Отклонён",
}

async def _render_users_page(bot: Bot, admin_id: int, page: int) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    users, total = await dao.list_users_page(page * USERS_PAGE_SIZE, USERS_PAGE_SIZE)
    lines = [f"👤 <b>Пользователей всего:</b> {total}", ""]
    for u in users:
        status_ru = _USER_STATUS_RU.get(u.get("status") or "", u.get("status") or "—")
        lines.append(
            f"• @{u.get('username') or '—'} ({u['user_id']}) "
            f"[{status_ru}] ${u.get('deposit_free', 0):.2f}"
        )
    lines.append("")
    lines.append("Нажмите 📊, чтобы посмотреть статистику аккаунтов юзера.")
    lines.append("Или 🔍 — найти юзера по id / @username.")
    await render(bot, admin_id, "\n".join(lines),
                 kb.kb_admin_users_page(lang, users, page, total, USERS_PAGE_SIZE))

@router.callback_query(F.data == "adm_users_search")
async def on_adm_users_search(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.set_state(AFSM.wait_users_search)
    await render(bot, cb.from_user.id,
                 "🔍 <b>Поиск юзера</b>\n\n"
                 "Отправь числовой <code>tg id</code> или <code>@username</code>.",
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="⬅️ Отмена",
                                          callback_data="adm_users")]]))
    await cb.answer()

@router.message(AFSM.wait_users_search)
async def on_adm_users_search_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    raw = (msg.text or "").strip()
    target: Optional[dict] = None
    if raw.startswith("@"):
        target = await dao.get_user_by_username(raw[1:])
    elif raw.lstrip("-").isdigit():
        target = await dao.get_user(int(raw))
    else:
        target = await dao.get_user_by_username(raw)
    if not target:
        await render(bot, msg.from_user.id,
                     f"❌ Юзер не найден: <code>{html.escape(raw)}</code>",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="🔍 Поискать ещё",
                                              callback_data="adm_users_search"),
                         InlineKeyboardButton(text="⬅️ Назад",
                                              callback_data="adm_users")]]))
        return
    await state.clear()
    await _render_user_stats(bot, msg.from_user.id, int(target["user_id"]),
                              refresh=True)

@router.callback_query(F.data.startswith("adm_user_split:"))
async def on_adm_user_split(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    target = await dao.get_user(uid)
    if not target:
        await cb.answer("not found", show_alert=True); return
    await state.update_data(personal_split_uid=uid)
    await state.set_state(AFSM.wait_user_personal_split)

    has_referrer = bool(target.get("referrer_user_id"))
    personal = await dao.get_user_personal_split(uid)
    eff_our, eff_user, eff_ref = await dao.get_effective_split_for_trader(uid)

    if personal is not None:
        po, pu, pr = personal
        cur_line = f"{po:g}% / {pu:g}% / {pr:g}% (индивидуальное)"
    else:
        if has_referrer:
            ref_uid = int(target.get("referrer_user_id"))
            ref_override = await dao.get_user_split_override(ref_uid)
            source = "от реферера" if ref_override is not None else "глобальное"
        else:
            source = "глобальное"
        cur_line = f"{eff_our:g}% / {eff_user:g}% / {eff_ref:g}% ({source})"

    if has_referrer:
        ref_block = (
            f"Реферер: есть (id {target.get('referrer_user_id')})\n"
            f"Если ставишь индивидуальный сплит — он перекроет сплит реферера "
            f"и глобал для всех сессий этого юзера."
        )
    else:
        ref_block = (
            "Реферера нет — реф-доля автоматически уходит самому юзеру.\n"
            "В индивидуальном сплите всё равно укажи три числа в сумме 100%; "
            "реф-доля сложится с юзерской долей."
        )

    g_our, g_user, g_ref = await dao.get_default_split()
    user_label = f"@{target.get('username') or '—'} ({uid})"

    await render(bot, cb.from_user.id,
                 "💰 <b>Индивидуальное разделение профита</b>\n\n"
                 f"Юзер: {html.escape(user_label)}\n"
                 f"Сейчас: {cur_line}\n"
                 f"Глобальное: {g_our:g}% / {g_user:g}% / {g_ref:g}%\n\n"
                 f"{ref_block}\n\n"
                 "Отправь три числа через пробел / слэш: <code>40 20 40</code>.\n"
                 "Или <code>-</code> чтобы сбросить и использовать дефолт.",
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="⬅️ Отмена",
                                          callback_data=f"adm_user_stats:{uid}")]]))
    await cb.answer()

@router.message(AFSM.wait_user_personal_split)
async def on_user_personal_split_input(msg: Message, bot: Bot,
                                         state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    data = await state.get_data()
    uid = int(data.get("personal_split_uid") or 0)
    raw = (msg.text or "").strip()
    if raw == "-":
        await dao.set_user_personal_split(uid, None, None, None)
        await state.clear()
        await _render_user_stats(bot, msg.from_user.id, uid, refresh=False)
        return
    parsed = _parse_split_triplet(raw)
    if not parsed:
        await render(bot, msg.from_user.id,
                     "❌ Нужно три числа в сумме 100. Пример: <code>40 20 40</code>. "
                     "Или <code>-</code> чтобы сбросить.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="⬅️ Назад",
                                              callback_data=f"adm_user_stats:{uid}")]]))
        return
    our, usr, ref = parsed
    await dao.set_user_personal_split(uid, our, usr, ref)
    await state.clear()
    await _render_user_stats(bot, msg.from_user.id, uid, refresh=False)

@router.callback_query(F.data.startswith("adm_user_stats:"))
async def on_adm_user_stats(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    await _render_user_stats(bot, cb.from_user.id, uid, refresh=True)
    await cb.answer()

def _format_account_card(a: dict, zero_loading: bool) -> str:
    name = html.escape(a.get("name") or "—")
    status = a.get("status", "free")
    bal = float(a.get("balance") or 0)
    total_sess = int(a.get("stats_sessions_total") or 0)
    fin = int(a.get("stats_sessions_finished") or 0)
    stop = int(a.get("stats_sessions_stopped") or 0)
    risk = int(a.get("stats_sessions_risk") or 0)
    blk = int(a.get("stats_sessions_blocked") or 0)
    profit = float(a.get("stats_profit_total") or 0)
    dur = int(a.get("stats_duration_total_sec") or 0)
    h, rem = divmod(dur, 3600)
    m, _ = divmod(rem, 60)

    z_amt = a.get("zero_amount")
    z_save = a.get("zero_saved_fee")
    if z_amt is None or z_save is None:
        zero_str = "⏳ загрузка…"
    else:
        clock = " ⏳" if zero_loading else ""
        zero_str = f"{float(z_amt):,.2f} / {float(z_save):,.2f}{clock}"

    return (
        f"👤 acc#{a['idx']} <b>{name}</b>\n"
        f"├─ Статус: {status}\n"
        f"├─ Баланс: ${bal:.2f}\n"
        f"├─ Сессий: {total_sess} (✅ {fin} / ⛔ {stop} / ⚠️ {risk} / 🚫 {blk})\n"
        f"├─ Прибыль накопл.: ${profit:.2f}\n"
        f"├─ Время в торгах: {h}ч {m:02d}м\n"
        f"└─ Zero-Fee (объём $ / сэкономлено $): {zero_str}"
    )

async def _render_user_stats(bot: Bot, admin_id: int, uid: int, refresh: bool) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    target = await dao.get_user(uid)
    if not target:
        await render(bot, admin_id, "❌ Пользователь не найден.", kb.kb_back_admin(lang))
        return
    accs = await dao.list_accounts(uid)
    
    personal = await dao.get_user_personal_split(uid)
    eff_our, eff_user, eff_ref = await dao.get_effective_split_for_trader(uid)
    has_referrer = bool(target.get("referrer_user_id"))
    if personal is not None:
        split_src = "индивидуальный"
    else:
        if has_referrer:
            ref_uid_int = int(target.get("referrer_user_id"))
            ref_override = await dao.get_user_split_override(ref_uid_int)
            split_src = "от реферера" if ref_override is not None else "глобальный"
        else:
            split_src = "глобальный"
    ref_line = ("Реферера нет — реф-доля уходит самому юзеру"
                if not has_referrer
                else f"Реферер id {target.get('referrer_user_id')}")
    header = (
        f"📊 Статистика @{target.get('username') or '—'} ({uid})\n"
        f"Депозит: ${float(target.get('deposit_free') or 0):.2f} свободно / "
        f"${float(target.get('deposit_frozen') or 0):.2f} заморожено\n"
        f"{ref_line}\n"
        f"Сплит (наш / юзер / реф): <b>{eff_our:g}% / {eff_user:g}% / "
        f"{eff_ref:g}%</b> ({split_src})\n"
    )
    if not accs:
        await render(bot, admin_id, header + "\n👉 Юзер ещё не добавил ни одного аккаунта MEXC.",
                     kb.kb_admin_user_stats(lang, uid))
        return
    text = header + "\n" + "\n\n".join(_format_account_card(a, refresh) for a in accs)
    await render(bot, admin_id, text, kb.kb_admin_user_stats(lang, uid))
    if refresh:
        asyncio.create_task(_refresh_zero_fee_for_user(bot, admin_id, uid))

async def _refresh_zero_fee_for_user(bot: Bot, admin_id: int, uid: int) -> None:
    accs = await dao.list_accounts(uid)
    sem = asyncio.Semaphore(4)

    async def one(a: dict) -> None:
        async with sem:
            cookie = a.get("web_cookie") or ""
            if not cookie:
                return
            z_amt, z_save = await mexc.get_zero_fee_save(cookie)
            if z_amt >= 0 and z_save >= 0:
                await dao.set_account_zero_fee(uid, a["idx"], z_amt, z_save)

    await asyncio.gather(*(one(a) for a in accs), return_exceptions=True)
                                 
    await _render_user_stats(bot, admin_id, uid, refresh=False)

BLOCKED_PAGE_SIZE = 5

@router.callback_query(F.data == "adm_blocked")
async def on_adm_blocked(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await _render_blocked_page(bot, cb.from_user.id, 0)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_blocked_pg:"))
async def on_adm_blocked_pg(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    page = int(cb.data.split(":", 1)[1])
    await _render_blocked_page(bot, cb.from_user.id, page)
    await cb.answer()

async def _render_blocked_page(bot: Bot, admin_id: int, page: int) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    blocked = await dao.list_accounts_by_status("blocked")
    blocked.sort(key=lambda a: a.get("blocked_at") or 0, reverse=True)
    total = len(blocked)
    page_items = blocked[page * BLOCKED_PAGE_SIZE:(page + 1) * BLOCKED_PAGE_SIZE]
    lines = [f"🚫 <b>Заблокированные аккаунты:</b> {total}", ""]
    for a in page_items:
        owner = await dao.get_user(a["user_id"])
        uname = (owner or {}).get("username") or str(a["user_id"])
        start = float(a.get("blocked_start_balance") or 0)
        last = float(a.get("blocked_last_balance") or 0)
        api = float(a.get("blocked_api_balance") or 0)
        reason = html.escape(a.get("blocked_reason") or "—")
        when = a.get("blocked_at") or 0
        mins = max(0, int((time.time() - float(when)) // 60)) if when else 0
        lines.append(
            f"• <b>{html.escape(a.get('name') or '')}</b> — @{html.escape(uname)}\n"
            f"  {reason}\n"
            f"  start ${start:.2f} → last ${last:.2f} → api ${api:.2f}\n"
            f"  {mins} мин назад"
        )
    await render(bot, admin_id, "\n\n".join(lines) if page_items else "\n".join(lines),
                 kb.kb_admin_blocked(lang, page_items, page, total, BLOCKED_PAGE_SIZE))

@router.callback_query(F.data.startswith("adm_blk_unblock:"))
async def on_adm_blk_unblock(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    _, uid_s, idx_s = cb.data.split(":")
    uid, idx = int(uid_s), int(idx_s)
    await dao.unblock_account(uid, idx)
    await _render_blocked_page(bot, cb.from_user.id, 0)
    await cb.answer("✅ Разблокирован")

@router.callback_query(F.data == "noop")
async def on_noop(cb: CallbackQuery) -> None:
    await cb.answer()

@router.callback_query(F.data == "adm_tok_stats")
async def on_adm_tok_stats(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")

    mult = await dao.get_stats_multiplier()
    lines = ["📈 <b>Реальный профит по токенам</b>", ""]
    for label, win_sec in (("За 3 часа", 3 * 3600), ("За 24 часа", 24 * 3600)):
        w = await dao.get_profit_window(win_sec)
        lines.append(f"<b>{label}:</b>")
        if not w:
            lines.append("  данные ещё копятся…")
            lines.append("")
            continue
        by = {sym: delta * mult for sym, delta in w["by_token"].items()
              if abs(delta) > 1e-9}
        rows = sorted(by.items(), key=lambda kv: kv[1], reverse=True)
        if not rows:
            lines.append("  нет профита за период")
        else:
            for sym, profit in rows:
                icon = "₿" if sym == "BTC_USDT" else "🪙"
                lines.append(f"  {icon} {html.escape(sym)}: {_signed_usd(profit)}")
        lines.append(f"  💰 Итого: {_signed_usd(w['total'] * mult)}")
        if not w["exact"]:
            lines.append(f"  <i>(история ~{w['coverage_sec'] / 3600:.1f}ч — "
                         f"копится до полного окна)</i>")
        lines.append("")

    refresh_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить", callback_data="adm_tok_stats")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")],
    ])
    await render(bot, cb.from_user.id, "\n".join(lines).rstrip(), refresh_kb)
    await cb.answer()

# ── Отчёт по заработку юзеров (за день / неделю / всё время) ──────────────
REPORT_PAGE_SIZE = 10
_REPORT_PERIODS: dict[str, tuple[str, int]] = {
    "day": ("за день", 24 * 3600),
    "week": ("за неделю", 7 * 24 * 3600),
    "all": ("за всё время", 0),
}
_REPORT_SHORT = {"day": "День", "week": "Неделя", "all": "Всё время"}

@router.callback_query(F.data == "adm_report")
async def on_adm_report(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.clear()
    kbd = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📈 Сводка по сделкам", callback_data="adm_treport:24h:all")],
        [InlineKeyboardButton(text="🖥 По серверам", callback_data="adm_rep_dim:host:1h"),
         InlineKeyboardButton(text="🪙 По токенам", callback_data="adm_rep_dim:token:1h")],
        [InlineKeyboardButton(text="👥 По заработку юзеров", callback_data="adm_report_users")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")],
    ])
    await render(bot, cb.from_user.id,
                 "📊 <b>Отчёт</b>\n\nВыберите вид:", kbd)
    await cb.answer()

@router.callback_query(F.data == "adm_report_users")
async def on_adm_report_users(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.clear()
    kbd = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 За день", callback_data="adm_report_pg:day:0")],
        [InlineKeyboardButton(text="🗓 За неделю", callback_data="adm_report_pg:week:0")],
        [InlineKeyboardButton(text="♾ За всё время", callback_data="adm_report_pg:all:0")],
        [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_report")],
    ])
    await render(bot, cb.from_user.id,
                 "📊 <b>Отчёт по заработку</b>\n\nВыберите период:", kbd)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_report_pg:"))
async def on_adm_report_pg(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    parts = cb.data.split(":")
    period = parts[1] if len(parts) > 1 else "day"
    try:
        page = int(parts[2]) if len(parts) > 2 else 0
    except Exception:
        page = 0
    await _render_report_page(bot, cb.from_user.id, period, page)
    await cb.answer()

async def _render_report_page(bot: Bot, admin_id: int,
                              period: str, page: int) -> None:
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    if period not in _REPORT_PERIODS:
        period = "day"
    plabel, window = _REPORT_PERIODS[period]
    since = (time.time() - window) if window > 0 else 0.0
    mult = await dao.get_stats_multiplier()
    sessions = await dao.list_sessions_since(since)

    by_user: dict[int, dict] = {}
    for s in sessions:
        uid = s.get("user_id")
        if uid is None:
            continue
        start = float(s.get("start_balance") or 0)
        cur = float(s.get("current_balance") or start)
        profit = (cur - start) * mult
        u = by_user.setdefault(int(uid), {"total": 0.0, "sessions": 0})
        u["total"] += profit
        u["sessions"] += 1

    participants = list(by_user.items())
    participants.sort(key=lambda x: x[1]["total"], reverse=True)

    total = len(participants)
    pages = max(1, (total + REPORT_PAGE_SIZE - 1) // REPORT_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    page_items = participants[page * REPORT_PAGE_SIZE:(page + 1) * REPORT_PAGE_SIZE]

    grand = sum(d["total"] for _, d in participants)
    lines = [f"📊 <b>Отчёт по заработку — {plabel}</b>",
             f"Участников: <b>{total}</b>  ·  суммарно {_signed_usd(grand)}", ""]
    if not page_items:
        lines.append("За этот период сессий не было.")
    else:
        for uid, d in page_items:
            ulabel = await _btc_user_label(uid)
            n = int(d["sessions"])
            lines.append(
                f"{html.escape(ulabel)} — {_pnl_fmt(d['total'])} pnl "
                f"({n} {_plural_sessions(n)})"
            )
        lines.append("")
        lines.append(f"стр. {page + 1}/{pages}")

    rows: list[list[InlineKeyboardButton]] = []
    rows.append([
        InlineKeyboardButton(
            text=("✅ " if p == period else "") + _REPORT_SHORT[p],
            callback_data=f"adm_report_pg:{p}:0",
        ) for p in _REPORT_PERIODS
    ])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_report_pg:{period}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}",
                                    callback_data=f"adm_report_pg:{period}:{page}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_report_pg:{period}:{page + 1}"))
    if len(nav) > 1:
        rows.append(nav)
    rows.append([
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_report_pg:{period}:{page}"),
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin"),
    ])
    await render(bot, admin_id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows))

# ── Сводка по сделкам (из SQLite trades) ─────────────────────────────────
_TREPORT_WINDOWS: dict[str, tuple[str, int]] = {
    "10m": ("10 мин", 10 * 60),
    "1h": ("1 час", 3600),
    "3h": ("3 часа", 3 * 3600),
    "8h": ("8 часов", 8 * 3600),
    "24h": ("24 часа", 24 * 3600),
}
_TREPORT_TYPES: dict[str, tuple[str, str | None]] = {
    "all": ("Все", None),
    "alta": ("Альта", "alta"),
    "warmup": ("Прогрев", "warmup"),
    "bitok": ("Биток", "bitok"),
}
_TYPE_RU = {"alta": "Альта", "warmup": "Прогрев", "bitok": "Биток"}


def _fmt_usd_k(v: float) -> str:
    """Компактный объём: $1.21M / $8 520 / $312."""
    a = abs(v)
    if a >= 1_000_000:
        return f"${v / 1_000_000:.2f}M"
    if a >= 10_000:
        return f"${v / 1000:.1f}k"
    return f"${v:,.0f}".replace(",", " ")


def _fmt_dur(sec: float) -> str:
    sec = int(sec or 0)
    if sec < 60:
        return f"{sec} с"
    return f"{sec // 60}м {sec % 60}с"


@router.callback_query(F.data.startswith("adm_treport:"))
async def on_adm_treport(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    parts = cb.data.split(":")
    win = parts[1] if len(parts) > 1 and parts[1] in _TREPORT_WINDOWS else "24h"
    typ = parts[2] if len(parts) > 2 and parts[2] in _TREPORT_TYPES else "all"
    await state.clear()
    await _render_trades_summary(bot, cb.from_user.id, win, typ)
    await cb.answer()


async def _render_trades_summary(bot: Bot, admin_id: int,
                                 win: str, typ: str) -> None:
    from ..services import trades as trades_svc
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    wlabel, wsec = _TREPORT_WINDOWS[win]
    _, type_filter = _TREPORT_TYPES[typ]
    s = await trades_svc.summary(wsec, type_filter)

    lines = [f"📈 <b>Сводка по сделкам — {wlabel}</b>",
             f"<i>все серверы · тип: {_TREPORT_TYPES[typ][0]}</i>", ""]
    if s.get("empty"):
        lines.append("За этот период сделок не записано.")
    else:
        lines += [
            f"Сделок: <b>{s['trades']}</b> (PnL известен: {s['known']})",
            f"Общий PnL: <b>{_signed_usd(s['pnl_total'])}</b>",
            f"Объём: <b>{_fmt_usd_k(s['volume_total'])}</b>  ·  "
            f"Win-rate: <b>{s['win_rate']:.0f}%</b> ({s['wins']}/{s['known']})",
            "",
            "<b>Средние</b>",
            f"• PnL/сделку: {_signed_usd(s['avg_pnl'])}  ·  "
            f"Объём/сделку: {_fmt_usd_k(s['avg_volume'])}",
            f"• Длительность: {_fmt_dur(s['avg_duration'])}  ·  "
            f"Сделок/час: {_treport_per_hour(s, wsec):.1f}",
            f"• Прибыльных/убыточных: {s['wins']}/{s['losses']}",
        ]
        if s.get("best") and s.get("worst"):
            lines += [
                "",
                f"🥇 Лучшая: {_signed_usd(s['best']['pnl'])} "
                f"({html.escape(str(s['best']['symbol'] or '—'))})  ·  "
                f"🥉 Худшая: {_signed_usd(s['worst']['pnl'])} "
                f"({html.escape(str(s['worst']['symbol'] or '—'))})",
            ]
        bt = s.get("by_token") or []
        if bt:
            lines += ["", "<b>По токенам (топ-5)</b>"]
            for r in bt:
                lines.append(
                    f"<code>{html.escape(str(r['key'] or '—')):<10}</code> "
                    f"{r['trades']} · {_signed_usd(r['pnl'])} · "
                    f"avg {_signed_usd(r['avg_pnl'])} · {r['win_rate']:.0f}%")
        byt = s.get("by_type") or []
        if byt and typ == "all":
            lines += ["", "<b>По типу</b>"]
            for r in byt:
                lines.append(f"{_TYPE_RU.get(r['key'], r['key'])}: "
                             f"{r['trades']} · {_signed_usd(r['pnl'])}")
        bs = s.get("by_side") or []
        if bs:
            lines.append("")
            lines.append("<b>По стороне</b>")
            for r in bs:
                lines.append(f"{r['key'] or '—'}: {r['trades']} · "
                             f"{_signed_usd(r['pnl'])} · {r['win_rate']:.0f}%")
        bh = s.get("by_host") or []
        if bh:
            srv_list = await dao.list_servers(enabled_only=False)
            srv_list.sort(key=lambda x: (x.get("created_at") or 0, x.get("host") or ""))
            host_num = {x.get("host"): i for i, x in enumerate(srv_list, 1)}
            lines.append("")
            lines.append("<b>По серверам</b>")
            for r in bh:
                num = host_num.get(r["key"])
                tag = f"#{num}" if num else html.escape(str(r["key"] or "—"))
                lines.append(f"{tag}: {r['trades']} · {_signed_usd(r['pnl'])}")
        ta = s.get("top_accounts") or []
        if ta:
            lines.append("")
            lines.append("<b>Топ аккаунтов</b>")
            for r in ta:
                lines.append(f"{html.escape(str(r['key'] or '—'))}: "
                             f"{r['trades']} · {_signed_usd(r['pnl'])}")

    rows: list[list[InlineKeyboardButton]] = []
    rows.append([
        InlineKeyboardButton(
            text=("✅ " if w == win else "") + lbl,
            callback_data=f"adm_treport:{w}:{typ}",
        ) for w, (lbl, _) in _TREPORT_WINDOWS.items()
    ])
    rows.append([
        InlineKeyboardButton(
            text=("✅ " if tk == typ else "") + lbl,
            callback_data=f"adm_treport:{win}:{tk}",
        ) for tk, (lbl, _) in _TREPORT_TYPES.items()
    ])
    rows.append([
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_treport:{win}:{typ}"),
        InlineKeyboardButton(text="👥 Старый вид", callback_data="adm_report_users"),
    ])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_report")])
    await render(bot, admin_id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows))


def _treport_per_hour(s: dict, wsec: int) -> float:
    if wsec > 0:
        return s["trades"] / (wsec / 3600.0)
    span = (s.get("max_ts", 0) - s.get("min_ts", 0)) / 3600.0
    return s["trades"] / span if span > 0 else float(s["trades"])


_REP_DIMS = {"host": "🖥 По серверам", "token": "🪙 По токенам"}


@router.callback_query(F.data.startswith("adm_rep_dim:"))
async def on_adm_rep_dim(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    parts = cb.data.split(":")
    dim = parts[1] if len(parts) > 1 and parts[1] in _REP_DIMS else "host"
    win = parts[2] if len(parts) > 2 and parts[2] in _TREPORT_WINDOWS else "1h"
    await state.clear()
    await _render_report_dimension(bot, cb.from_user.id, dim, win)
    await cb.answer()


async def _render_report_dimension(bot: Bot, admin_id: int,
                                   dim: str, win: str) -> None:
    from ..services import trades as trades_svc
    admin = await dao.get_user(admin_id)
    lang = (admin or {}).get("lang", "ru")
    wlabel, wsec = _TREPORT_WINDOWS[win]
    s = await trades_svc.summary(wsec, None, top_n=10000)

    title = _REP_DIMS[dim]
    lines = [f"📊 <b>{title} — {wlabel}</b>", ""]
    if s.get("empty"):
        lines.append("За этот период сделок не записано.")
    else:
        hours = (wsec / 3600.0) if wsec > 0 else 0.0
        if dim == "host":
            rows = s.get("by_host") or []
            srv_list = await dao.list_servers(enabled_only=False)
            srv_list.sort(key=lambda x: (x.get("created_at") or 0, x.get("host") or ""))
            host_num = {x.get("host"): i for i, x in enumerate(srv_list, 1)}
            lines.append(f"Всего серверов с активностью: <b>{len(rows)}</b>")
            lines.append("")
            for r in rows:
                num = host_num.get(r["key"])
                tag = f"#{num}" if num else html.escape(str(r["key"] or "—"))
                per_h = (r["pnl"] / hours) if hours > 0 else 0.0
                lines.append(
                    f"<b>{tag}</b>: {r['trades']} сд · {_signed_usd(r['pnl'])} · "
                    f"{_signed_usd(per_h)}/ч · WR {r['win_rate']:.0f}%")
        else:  # token
            rows = s.get("by_token") or []
            lines.append(f"Всего токенов: <b>{len(rows)}</b>")
            lines.append("")
            for r in rows:
                per_h = (r["pnl"] / hours) if hours > 0 else 0.0
                icon = "₿" if r["key"] == "BTC_USDT" else "🪙"
                lines.append(
                    f"{icon} <b>{html.escape(str(r['key'] or '—'))}</b>: "
                    f"{r['trades']} сд · {_signed_usd(r['pnl'])} · "
                    f"{_signed_usd(per_h)}/ч · WR {r['win_rate']:.0f}%")

    rows_kb: list[list[InlineKeyboardButton]] = []
    rows_kb.append([
        InlineKeyboardButton(
            text=("✅ " if w == win else "") + lbl,
            callback_data=f"adm_rep_dim:{dim}:{w}",
        ) for w, (lbl, _) in _TREPORT_WINDOWS.items()
    ])
    rows_kb.append([
        InlineKeyboardButton(
            text=("✅ " if d == dim else "") + label,
            callback_data=f"adm_rep_dim:{d}:{win}",
        ) for d, label in _REP_DIMS.items()
    ])
    rows_kb.append([
        InlineKeyboardButton(text="🔄 Обновить", callback_data=f"adm_rep_dim:{dim}:{win}"),
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="adm_report"),
    ])
    await render(bot, admin_id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows_kb))

def _kb_admin_codes() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Создать обычный код", callback_data="adm_codes_new")],
        [InlineKeyboardButton(text="🎁 Создать бонус-ссылку", callback_data="adm_codes_new_bonus")],
        [InlineKeyboardButton(text="🎟 Создать купон", callback_data="adm_codes_new_coupon")],
        [InlineKeyboardButton(text="📋 Бонус-ссылки", callback_data="adm_codes_list_bonus")],
        [InlineKeyboardButton(text="📋 Купоны", callback_data="adm_codes_list_coupon")],
        [InlineKeyboardButton(text="🗑 Отключить …", callback_data="adm_codes_disable")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin")],
    ])

def _format_code_row(c: dict) -> str:
    uses = int(c.get("uses") or 0)
    mx = int(c.get("max_uses") or 0)
    if c.get("disabled"):
        flag = "🗑 отключен"
    elif uses >= mx:
        flag = "⛔ исчерпан"
    else:
        flag = "✅"
    return f"• <code>{c.get('code','')}</code> — {uses}/{mx} {flag}"

async def _render_codes_list(bot: Bot, uid: int, highlight: str | None = None) -> None:
    codes = await dao.list_admin_codes()
    lines = ["🎟 Коды для входа", ""]
    if highlight:
        lines.insert(2, "🆕 Создан новый код:")
        lines.insert(3, f"<code>{highlight}</code>")
        lines.insert(4, "↑ нажми на код, чтобы скопировать")
        lines.insert(5, "")
        lines.insert(6, "Все коды:")
    else:
        lines.append("Все коды:")
    if not codes:
        lines.append("— пока нет —")
    for c in codes:
        lines.append(_format_code_row(c))
    await render(bot, uid, "\n".join(lines), _kb_admin_codes())

@router.callback_query(F.data == "adm_codes")
async def on_adm_codes(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    await _render_codes_list(bot, cb.from_user.id)
    await cb.answer()

@router.callback_query(F.data == "adm_codes_new")
async def on_adm_codes_new(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    doc = await dao.create_admin_code()
    await _render_codes_list(bot, cb.from_user.id, highlight=doc["code"])
    await cb.answer("Код создан")

@router.callback_query(F.data == "adm_codes_disable")
async def on_adm_codes_disable(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    codes = [c for c in await dao.list_admin_codes() if not c.get("disabled")]
    rows: list[list[InlineKeyboardButton]] = []
    for c in codes:
        rows.append([InlineKeyboardButton(
            text=f"{c['code']} — {int(c.get('uses') or 0)}/{int(c.get('max_uses') or 0)}",
            callback_data=f"adm_codes_off:{c['code']}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ Отмена", callback_data="adm_codes")])
    text = "🎟 Коды для входа · Отключить\n\nВыберите код, который нужно отключить:"
    if not codes:
        text += "\n\n— нет активных кодов —"
    await render(bot, cb.from_user.id, text, InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()

@router.callback_query(F.data.startswith("adm_codes_off:"))
async def on_adm_codes_off(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    code = cb.data.split(":", 1)[1]
    await dao.disable_invite_code(code)
    await _render_codes_list(bot, cb.from_user.id)
    await cb.answer("Отключен")

@router.callback_query(F.data == "adm_codes_new_bonus")
async def on_adm_codes_new_bonus(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_bonus_amount)
    await render(bot, cb.from_user.id,
                 "🎁 Создание бонус-ссылки\n\n"
                 "Введите сумму бонуса в USD (зачисляется новому юзеру при регистрации):",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_bonus_amount)
async def on_adm_bonus_amount(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        amount = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверная сумма.", kb.kb_back_admin(lang)); return
    if amount <= 0:
        await render(bot, msg.from_user.id, "❌ Сумма должна быть > 0.", kb.kb_back_admin(lang)); return
    await state.update_data(bonus_amount=amount)
    await state.set_state(AFSM.wait_bonus_max_uses)
    await render(bot, msg.from_user.id,
                 f"Сумма бонуса: ${amount:.2f}\n\n"
                 "Введите макс. число активаций (например 50):",
                 kb.kb_back_admin(lang))

@router.message(AFSM.wait_bonus_max_uses)
async def on_adm_bonus_uses(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        max_uses = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Введите целое число.", kb.kb_back_admin(lang)); return
    if max_uses <= 0:
        await render(bot, msg.from_user.id, "❌ Должно быть > 0.", kb.kb_back_admin(lang)); return
    data = await state.get_data()
    amount = float(data.get("bonus_amount") or 0)
    doc = await dao.create_bonus_code(amount, max_uses)
    await state.clear()
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={doc['code']}"
    await render(
        bot, msg.from_user.id,
        f"✅ Бонус-ссылка создана\n\n"
        f"Сумма: <b>${amount:.2f}</b>\n"
        f"Активаций: <b>0/{max_uses}</b>\n"
        f"Код: <code>{doc['code']}</code>\n\n"
        f"🔗 Ссылка для распространения:\n<code>{link}</code>",
        _kb_admin_codes(),
    )

@router.callback_query(F.data == "adm_codes_list_bonus")
async def on_adm_codes_list_bonus(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    codes = await dao.list_bonus_codes()
    me = await bot.get_me()
    lines = ["🎁 <b>Бонус-ссылки</b>", ""]
    if not codes:
        lines.append("— нет —")

    MAX_LEN = 3800
    shown = 0
    skipped = 0
    for c in codes:
        amount = float(c.get("bonus_amount") or 0)
        uses = int(c.get("uses") or 0); mx = int(c.get("max_uses") or 0)
        flag = "🗑" if c.get("disabled") else ("⛔" if uses >= mx else "✅")
        code = str(c.get("code", ""))
        
        code_html = html.escape(code)
        link = f"t.me/{me.username}?start={code}"
        link_html = html.escape(link)
        chunk = (
            f"{flag} <code>{code_html}</code> · ${amount:.2f} · {uses}/{mx}\n"
            f"   🔗 <code>{link_html}</code>"
        )
        
        cur_len = sum(len(x) + 1 for x in lines)
        if cur_len + len(chunk) + 100 > MAX_LEN:
            skipped += 1
            continue
        lines.append(chunk)
        shown += 1
    if skipped:
        lines.append("")
        lines.append(f"<i>…и ещё {skipped} (не уместилось)</i>")
    text = "\n".join(lines)
    try:
        await render(bot, cb.from_user.id, text, _kb_admin_codes())
    except Exception as exc:
        
        import logging as _lg
        _lg.getLogger(__name__).warning("adm_codes_list_bonus render fail: %s", exc)
        try:
            await bot.send_message(cb.from_user.id,
                                    f"🎁 Бонус-ссылки ({len(codes)}):\n"
                                    f"(не удалось отрендерить, см. логи)",
                                    reply_markup=_kb_admin_codes())
        except Exception:
            pass
    await cb.answer()

@router.callback_query(F.data == "adm_codes_new_coupon")
async def on_adm_codes_new_coupon(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_coupon_amount)
    await render(bot, cb.from_user.id,
                 "🎟 Создание купона\n\n"
                 "Введите сумму купона в USD (любой юзер сможет активировать в боте):",
                 kb.kb_back_admin(lang))
    await cb.answer()

@router.message(AFSM.wait_coupon_amount)
async def on_adm_coupon_amount(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        amount = float((msg.text or "").replace(",", "."))
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверная сумма.", kb.kb_back_admin(lang)); return
    if amount <= 0:
        await render(bot, msg.from_user.id, "❌ Сумма должна быть > 0.", kb.kb_back_admin(lang)); return
    await state.update_data(coupon_amount=amount)
    await state.set_state(AFSM.wait_coupon_max_uses)
    await render(bot, msg.from_user.id,
                 f"Сумма: ${amount:.2f}\n\n"
                 "Введите макс. число активаций (1 — одноразовый):",
                 kb.kb_back_admin(lang))

@router.message(AFSM.wait_coupon_max_uses)
async def on_adm_coupon_uses(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        max_uses = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Введите целое число.", kb.kb_back_admin(lang)); return
    if max_uses <= 0:
        await render(bot, msg.from_user.id, "❌ Должно быть > 0.", kb.kb_back_admin(lang)); return
    data = await state.get_data()
    amount = float(data.get("coupon_amount") or 0)
    doc = await dao.create_coupon_code(amount, max_uses)
    await state.clear()
    await render(
        bot, msg.from_user.id,
        f"✅ Купон создан\n\n"
        f"Сумма: <b>${amount:.2f}</b>\n"
        f"Активаций: <b>0/{max_uses}</b>\n"
        f"Код: <code>{doc['code']}</code>\n\n"
        "Юзер вводит его через Профиль → 🎟 Активировать купон.",
        _kb_admin_codes(),
    )

@router.callback_query(F.data == "adm_codes_list_coupon")
async def on_adm_codes_list_coupon(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    codes = await dao.list_coupon_codes()
    lines = ["🎟 Купоны", ""]
    if not codes:
        lines.append("— нет —")
    for c in codes:
        amount = float(c.get("bonus_amount") or 0)
        uses = int(c.get("uses") or 0); mx = int(c.get("max_uses") or 0)
        flag = "🗑" if c.get("disabled") else ("⛔" if uses >= mx else "✅")
        lines.append(f"{flag} <code>{c.get('code','')}</code> · ${amount:.2f} · {uses}/{mx}")
    await render(bot, cb.from_user.id, "\n".join(lines), _kb_admin_codes())
    await cb.answer()

@router.callback_query(F.data == "adm_refs")
async def on_adm_refs(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    await _render_refs_users(bot, cb.from_user.id, page=0)
    await cb.answer()

@router.callback_query(F.data.startswith("adm_refs_pg:"))
async def on_adm_refs_pg(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    page = int(cb.data.split(":", 1)[1])
    await _render_refs_users(bot, cb.from_user.id, page=page)
    await cb.answer()

async def _render_refs_users(bot: Bot, admin_id: int, page: int = 0) -> None:
    per_page = 10
    users, total = await dao.list_users_page(page * per_page, per_page)
    rows: list[list[InlineKeyboardButton]] = []
    for u in users:
        nick = u.get("username") or str(u["user_id"])
        max_inv = int(u.get("ref_max_invites") or dao.USER_REF_DEFAULT_MAX)
        rows.append([InlineKeyboardButton(
            text=f"@{nick} (max {max_inv})",
            callback_data=f"adm_ref_user:{u['user_id']}",
        )])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"adm_refs_pg:{page - 1}"))
    if (page + 1) * per_page < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"adm_refs_pg:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🔍 Найти по id / @username",
                                       callback_data="adm_ref_search")])
    rows.append([InlineKeyboardButton(
        text=f"⬆️ Поднять лимит до {dao.USER_REF_DEFAULT_MAX} всем (< {dao.USER_REF_DEFAULT_MAX})",
        callback_data="adm_ref_bump50")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin")])
    await render(bot, admin_id,
                 f"👥 Управление рефералами\nВыберите юзера (страница {page + 1}):",
                 InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data == "adm_ref_bump50")
async def on_adm_ref_bump50(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    res = await dao.bump_ref_max_invites_to_at_least(dao.USER_REF_DEFAULT_MAX)
    await render(
        bot, cb.from_user.id,
        f"✅ Готово. Лимит рефералов поднят до {dao.USER_REF_DEFAULT_MAX}.\n"
        f"• Юзеров обновлено: <b>{res['users']}</b>\n"
        f"• Реф-кодов синхронизировано: <b>{res['codes']}</b>",
        _kb_back_to("adm_refs", lang),
    )
    await cb.answer("Готово")

@router.callback_query(F.data == "adm_ref_search")
async def on_adm_ref_search(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.set_state(AFSM.wait_ref_user_search)
    await render(bot, cb.from_user.id,
                 "🔍 <b>Поиск юзера</b>\n\n"
                 "Отправь числовой <code>tg id</code> или <code>@username</code>.",
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="⬅️ Отмена",
                                          callback_data="adm_refs")]]))
    await cb.answer()

@router.message(AFSM.wait_ref_user_search)
async def on_ref_user_search_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    raw = (msg.text or "").strip()
    target: Optional[dict] = None
    if raw.startswith("@"):
        target = await dao.get_user_by_username(raw[1:])
    elif raw.lstrip("-").isdigit():
        target = await dao.get_user(int(raw))
    else:
        
        target = await dao.get_user_by_username(raw)
    if not target:
        await render(bot, msg.from_user.id,
                     f"❌ Юзер не найден: <code>{html.escape(raw)}</code>",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="🔍 Поискать ещё",
                                              callback_data="adm_ref_search"),
                         InlineKeyboardButton(text="⬅️ Назад",
                                              callback_data="adm_refs")]]))
        return
    await state.clear()
    await _render_ref_user_card(bot, msg.from_user.id, int(target["user_id"]))

@router.callback_query(F.data.startswith("adm_ref_user:"))
async def on_adm_ref_user(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    await state.update_data(ref_target_user_id=uid)
    await _render_ref_user_card(bot, cb.from_user.id, uid)
    await cb.answer()

async def _render_ref_user_card(bot: Bot, admin_id: int, target_user_id: int) -> None:
    u = await dao.get_user(target_user_id)
    if not u:
        await render(bot, admin_id, "❌ Юзер не найден.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_refs")]]))
        return
    code_doc = await dao.get_or_create_user_ref_code(target_user_id)
    referrer_id = u.get("referrer_user_id")
    referrer_label = "—"
    if referrer_id:
        rf = await dao.get_user(int(referrer_id))
        if rf:
            referrer_label = f"@{rf.get('username') or rf['user_id']}"
    nick = u.get("username") or str(target_user_id)
    earned = float(u.get("ref_earned_total") or 0)
    avail = float(u.get("ref_available") or 0)
    withd = float(u.get("ref_withdrawn") or 0)
    split_override = await dao.get_user_split_override(target_user_id)
    default_split = await dao.get_default_split()
    if split_override is not None:
        so, su, sr = split_override
        split_line = f"{so:g}% / {su:g}% / {sr:g}%  (индивидуальное)"
    else:
        so, su, sr = default_split
        split_line = f"{so:g}% / {su:g}% / {sr:g}%  (глобальное)"
    ref_bonus = await dao.get_ref_code_bonus(target_user_id)
    bonus_line = (f"${ref_bonus:.2f}" if ref_bonus > 0 else "— (не задан)")
    text = (
        f"👤 @{html.escape(nick)} ({target_user_id})\n\n"
        f"Реферер: {html.escape(referrer_label)}\n"
        f"Реф-код: <code>{html.escape(code_doc.get('code',''))}</code>  "
        f"(использовано {int(code_doc.get('uses') or 0)} / {int(code_doc.get('max_uses') or 0)})\n"
        f"Разделение профита (наш / юзер / реф): <b>{split_line}</b>\n"
        f"🎁 Бонус новым рефералам: <b>{bonus_line}</b>\n"
        f"Заработано всего: ${earned:.2f}\n"
        f"Доступно: ${avail:.2f}\n"
        f"Выведено: ${withd:.2f}"
    )
    rows = [
        [InlineKeyboardButton(text="✏️ Изменить лимит инвайтов",
                              callback_data=f"adm_ref_lim:{target_user_id}")],
        [InlineKeyboardButton(text="💰 Индивидуальное разделение",
                              callback_data=f"adm_ref_split:{target_user_id}")],
        [InlineKeyboardButton(text="🎁 Бонус новым рефералам",
                              callback_data=f"adm_ref_bonus:{target_user_id}")],
        [InlineKeyboardButton(text="🔁 Сбросить реф-код",
                              callback_data=f"adm_ref_reset:{target_user_id}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_refs")],
    ]
    await render(bot, admin_id, text, InlineKeyboardMarkup(inline_keyboard=rows))

@router.callback_query(F.data.startswith("adm_ref_lim:"))
async def on_adm_ref_lim(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    await state.update_data(ref_target_user_id=uid)
    await state.set_state(AFSM.wait_ref_max_invites)
    cur = (await dao.get_user(uid) or {}).get("ref_max_invites") or dao.USER_REF_DEFAULT_MAX
    await render(bot, cb.from_user.id,
                 f"Текущий лимит инвайтов: <b>{cur}</b>\n\nВведите новый лимит (0–1000):",
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="⬅️ Отмена",
                                          callback_data=f"adm_ref_user:{uid}")]]))
    await cb.answer()

@router.message(AFSM.wait_ref_max_invites)
async def on_ref_max_invites_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    data = await state.get_data()
    uid = int(data.get("ref_target_user_id") or 0)
    try:
        v = int((msg.text or "").strip())
    except ValueError:
        v = -1
    if v < 0 or v > 1000:
        await render(bot, msg.from_user.id, "❌ Число должно быть 0–1000.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="⬅️ Назад",
                                              callback_data=f"adm_ref_user:{uid}")]]))
        return
    await dao.set_user_ref_max_invites(uid, v)
    await state.clear()
    await _render_ref_user_card(bot, msg.from_user.id, uid)

@router.callback_query(F.data.startswith("adm_ref_split:"))
async def on_adm_ref_split(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    await state.update_data(ref_target_user_id=uid)
    await state.set_state(AFSM.wait_user_split_override)
    override = await dao.get_user_split_override(uid)
    g_our, g_user, g_ref = await dao.get_default_split()
    if override is not None:
        o, u, r = override
        cur_line = f"{o:g}% / {u:g}% / {r:g}% (индивидуальное)"
    else:
        cur_line = (f"— (используется глобальное "
                    f"{g_our:g}% / {g_user:g}% / {g_ref:g}%)")
    await render(bot, cb.from_user.id,
                 "💰 <b>Индивидуальное разделение профита</b>\n\n"
                 f"Текущее: {cur_line}\n"
                 f"Глобальное: {g_our:g}% / {g_user:g}% / {g_ref:g}%\n\n"
                 "Применяется к сессиям всех юзеров, которых пригласил этот "
                 "реферер. Сумма должна быть 100%.\n\n"
                 "Отправь три числа через пробел / слэш: <code>40 20 40</code>.\n"
                 "Или <code>-</code> чтобы сбросить и использовать глобальное.",
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="⬅️ Отмена",
                                          callback_data=f"adm_ref_user:{uid}")]]))
    await cb.answer()

@router.message(AFSM.wait_user_split_override)
async def on_user_split_override_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    data = await state.get_data()
    uid = int(data.get("ref_target_user_id") or 0)
    raw = (msg.text or "").strip()
    if raw == "-":
        await dao.set_user_split_override(uid, None, None, None)
        await state.clear()
        await _render_ref_user_card(bot, msg.from_user.id, uid)
        return
    parsed = _parse_split_triplet(raw)
    if not parsed:
        await render(bot, msg.from_user.id,
                     "❌ Нужно три числа в сумме 100. Пример: <code>40 20 40</code>. "
                     "Или <code>-</code> чтобы сбросить.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="⬅️ Назад",
                                              callback_data=f"adm_ref_user:{uid}")]]))
        return
    our, usr, ref = parsed
    await dao.set_user_split_override(uid, our, usr, ref)
    await state.clear()
    await _render_ref_user_card(bot, msg.from_user.id, uid)

@router.callback_query(F.data.startswith("adm_ref_bonus:"))
async def on_adm_ref_bonus(cb: CallbackQuery, bot: Bot,
                            state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    await state.update_data(ref_target_user_id=uid)
    await state.set_state(AFSM.wait_ref_code_bonus)
    cur = await dao.get_ref_code_bonus(uid)
    cur_line = (f"${cur:.2f}" if cur > 0 else "не задан (0)")
    await render(bot, cb.from_user.id,
                 f"🎁 <b>Бонус для новых рефералов</b>\n\n"
                 f"Текущий: <b>{cur_line}</b>\n\n"
                 f"Введите сумму в долларах (0 — без бонуса):",
                 InlineKeyboardMarkup(inline_keyboard=[[
                     InlineKeyboardButton(text="⬅️ Отмена",
                                          callback_data=f"adm_ref_user:{uid}")]]))
    await cb.answer()

@router.message(AFSM.wait_ref_code_bonus)
async def on_ref_code_bonus_input(msg: Message, bot: Bot,
                                   state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    data = await state.get_data()
    uid = int(data.get("ref_target_user_id") or 0)
    try:
        v = float((msg.text or "").strip().replace(",", "."))
    except ValueError:
        v = -1.0
    if v < 0 or v > 10000:
        await render(bot, msg.from_user.id, "❌ Сумма должна быть 0..10000.",
                     InlineKeyboardMarkup(inline_keyboard=[[
                         InlineKeyboardButton(text="⬅️ Назад",
                                              callback_data=f"adm_ref_user:{uid}")]]))
        return
    await dao.set_ref_code_bonus(uid, v)
    await state.clear()
    await _render_ref_user_card(bot, msg.from_user.id, uid)

@router.callback_query(F.data.startswith("adm_ref_reset:"))
async def on_adm_ref_reset(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    uid = int(cb.data.split(":", 1)[1])
    await dao.reset_user_ref_code(uid)
    await _render_ref_user_card(bot, cb.from_user.id, uid)
    await cb.answer("Реф-код сброшен")

def _parse_split_triplet(raw: str) -> Optional[tuple[float, float, float]]:
    s = (raw or "").strip().replace("/", " ").replace(",", " ")
    parts = [p for p in s.split() if p]
    if len(parts) != 3:
        return None
    try:
        nums = tuple(float(p.replace(",", ".")) for p in parts)
    except ValueError:
        return None
    if any(n < 0 or n > 100 for n in nums):
        return None
    if abs(sum(nums) - 100.0) > dao.SPLIT_EPS:
        return None
    return nums  

@router.callback_query(F.data == "adm_cfg_split")
async def on_adm_cfg_split(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    our, usr, ref = await dao.get_default_split()
    await state.set_state(AFSM.wait_split_default)
    await render(bot, cb.from_user.id,
                 "🎁 <b>Разделение профита (наш / юзер / реф)</b>\n\n"
                 f"Сейчас: <b>{our:g}% / {usr:g}% / {ref:g}%</b>\n\n"
                 "Профит делится на три доли. Сумма должна быть 100%.\n"
                 "Если у трейдера нет реферера — его реф-доля идёт юзеру.\n\n"
                 "Отправь три числа через пробел или слэш.\n"
                 "Пример: <code>40 20 40</code> или <code>40/20/40</code>",
                 _kb_back_to("adm_cfg", lang))
    await cb.answer()

@router.message(AFSM.wait_split_default)
async def on_split_default_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    parsed = _parse_split_triplet(msg.text or "")
    if not parsed:
        await render(bot, msg.from_user.id,
                     "❌ Нужно три числа в сумме 100. Пример: <code>40 20 40</code>",
                     _kb_back_to("adm_cfg", lang))
        return
    our, usr, ref = parsed
    await dao.set_default_split(our, usr, ref)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_bc_min_profit")
async def on_adm_cfg_bc_min_profit(cb: CallbackQuery, bot: Bot,
                                    state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_broadcast_finished_min_profit()
    await state.set_state(AFSM.wait_broadcast_min_profit)
    await render(
        bot, cb.from_user.id,
        f"📢 <b>Мин. сумма для уведа всех</b>\n"
        f"Текущая: <b>${cur:.2f}</b>\n"
        f"Введите новое значение в долларах (0 — рассылать всё):",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_broadcast_min_profit)
async def on_bc_min_profit_input(msg: Message, bot: Bot,
                                  state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1.0
    if v < 0 or v > 100000:
        await render(bot, msg.from_user.id,
                     "❌ Значение должно быть 0–100000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_broadcast_finished_min_profit(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_bc_stopped_min_profit")
async def on_adm_cfg_bc_stopped_min_profit(cb: CallbackQuery, bot: Bot,
                                           state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_broadcast_stopped_min_profit()
    await state.set_state(AFSM.wait_broadcast_stopped_min_profit)
    await render(
        bot, cb.from_user.id,
        f"📢 <b>Мин. сумма уведа при завершении</b>\n"
        f"Текущая: <b>${cur:.2f}</b>\n"
        f"При ЛЮБОМ завершении сессии (кроме естественного finished) рассылаем "
        f"всем, если прибыль ≥ этой суммы.\n"
        f"Введите новое значение в долларах (0 — рассылать всё):",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_broadcast_stopped_min_profit)
async def on_bc_stopped_min_profit_input(msg: Message, bot: Bot,
                                         state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1.0
    if v < 0 or v > 100000:
        await render(bot, msg.from_user.id,
                     "❌ Значение должно быть 0–100000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_broadcast_stopped_min_profit(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_daily_digest_min")
async def on_adm_cfg_daily_digest_min(cb: CallbackQuery, bot: Bot,
                                      state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_daily_digest_min_profit()
    await state.set_state(AFSM.wait_daily_digest_min)
    await render(
        bot, cb.from_user.id,
        f"📅 <b>Мин. PNL за сутки для дайджеста</b>\n"
        f"Текущая: <b>${cur:.2f}</b>\n"
        f"Ежедневный дайджест в 20:00 UTC шлём всем, если суммарный PNL за сутки "
        f"> этой суммы.\n"
        f"Введите новое значение в долларах (0 — слать при любом плюсе):",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_daily_digest_min)
async def on_daily_digest_min_input(msg: Message, bot: Bot,
                                    state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1.0
    if v < 0 or v > 10_000_000:
        await render(bot, msg.from_user.id,
                     "❌ Значение должно быть 0–10000000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_daily_digest_min_profit(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_test_alert")
async def on_adm_cfg_test_alert(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_test_hourly_alert()
    await state.set_state(AFSM.wait_test_alert)
    await render(
        bot, cb.from_user.id,
        "🔔 <b>Алерт по доходности теста</b>\n\n"
        f"Текущий порог: <b>{f'>${cur:.0f}/ч' if cur > 0 else 'выкл'}</b> (по проекции).\n\n"
        "Если у тест-аккаунта проекция дохода ($/час по max-объёму) за последний "
        "час превысит порог — уведомление в ЛС всем админам.\n\n"
        "Введите новое значение в $ (например <code>1500</code>). 0 — выключить.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_test_alert)
async def on_test_alert_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1.0
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if v < 0 or v > 100_000_000:
        await render(bot, msg.from_user.id, "❌ Значение должно быть 0–100000000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_test_hourly_alert(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_hot_token_toggle")
async def on_adm_cfg_hot_token_toggle(cb: CallbackQuery, bot: Bot) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    cur = await dao.get_hot_token_alerts_enabled()
    await dao.set_hot_token_alerts_enabled(not cur)
    await cb.answer("Включено" if not cur else "Выключено")
    await _render_adm_cfg(bot, cb.from_user.id)

@router.callback_query(F.data == "adm_cfg_hot_token_min_sessions")
async def on_adm_cfg_hot_token_min_sessions(cb: CallbackQuery, bot: Bot,
                                             state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_hot_token_min_sessions()
    await state.set_state(AFSM.wait_hot_token_min_sessions)
    await render(
        bot, cb.from_user.id,
        "🔥 <b>Мин. сессий на токене для уведа всех</b>\n\n"
        f"Текущий порог: <b>{cur}</b>.\n\n"
        "Уведомление разошлётся всем, если по токену <b>сейчас</b> сидит не меньше "
        "стольких «нормальных» сессий и средняя за час выше второго порога.\n\n"
        "Пришлите новое число (целое, ≥0). 0 — не проверять этот критерий.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_hot_token_min_sessions)
async def on_hot_token_min_sessions_input(msg: Message, bot: Bot,
                                            state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    try:
        v = int((msg.text or "").strip())
    except ValueError:
        v = -1
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if v < 0 or v > 10_000:
        await render(bot, msg.from_user.id, "❌ Значение должно быть 0–10000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_hot_token_min_sessions(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_hot_token_min_avg")
async def on_adm_cfg_hot_token_min_avg(cb: CallbackQuery, bot: Bot,
                                        state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_hot_token_min_avg_per_hour()
    await state.set_state(AFSM.wait_hot_token_min_avg)
    await render(
        bot, cb.from_user.id,
        "🔥 <b>Мин. средняя $/ч по токену</b>\n\n"
        f"Текущий порог: <b>${cur:.2f}/ч</b>.\n\n"
        "Средняя за час = суммарный PnL «нормальных» сессий ÷ их число — "
        "та же цифра, что в блоке «🏆 Топ токены» на экране статистики.\n\n"
        "Пришлите новое значение в $ (например <code>5</code>). 0 — не проверять "
        "этот критерий.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_hot_token_min_avg)
async def on_hot_token_min_avg_input(msg: Message, bot: Bot,
                                       state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1.0
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if v < 0 or v > 10_000_000:
        await render(bot, msg.from_user.id,
                     "❌ Значение должно быть 0–10000000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_hot_token_min_avg_per_hour(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_hot_token_cooldown")
async def on_adm_cfg_hot_token_cooldown(cb: CallbackQuery, bot: Bot,
                                          state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_hot_token_cooldown_min()
    await state.set_state(AFSM.wait_hot_token_cooldown)
    await render(
        bot, cb.from_user.id,
        "🔥 <b>Антиспам между уведами по одному токену</b>\n\n"
        f"Текущее окно: <b>{cur} мин</b>.\n\n"
        "После рассылки по токену следующий пинг по нему не раньше чем через это "
        "окно. 0 — не блокировать (шлём на каждом тике, если условия держатся).\n\n"
        "Пришлите новое значение в минутах.",
        _kb_back_to("adm_cfg", lang),
    )
    await cb.answer()

@router.message(AFSM.wait_hot_token_cooldown)
async def on_hot_token_cooldown_input(msg: Message, bot: Bot,
                                        state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    await _delete_user_message(msg)
    try:
        v = int((msg.text or "").strip())
    except ValueError:
        v = -1
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    if v < 0 or v > 100_000:
        await render(bot, msg.from_user.id, "❌ Значение должно быть 0–100000.",
                     _kb_back_to("adm_cfg", lang))
        return
    await dao.set_hot_token_cooldown_min(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_ref_min_withdraw")
async def on_adm_cfg_ref_min_withdraw(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_ref_min_withdraw()
    await state.set_state(AFSM.wait_ref_min_withdraw)
    await render(bot, cb.from_user.id,
                 f"💵 Минимальная сумма вывода реф-баланса\n\n"
                 f"Текущая: <b>${cur:.2f}</b>\n"
                 f"Введите новое значение (1–10000):",
                 _kb_back_to("adm_cfg", lang))
    await cb.answer()

@router.message(AFSM.wait_ref_min_withdraw)
async def on_ref_min_withdraw_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1
    if v < 1 or v > 10000:
        await render(bot, msg.from_user.id, "❌ Значение должно быть 1–10000.",
                     _kb_back_to("adm_cfg", lang)); return
    await dao.set_ref_min_withdraw(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_cfg_main_min_withdraw")
async def on_adm_cfg_main_min_withdraw(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_main_min_withdraw()
    await state.set_state(AFSM.wait_main_min_withdraw)
    await render(bot, cb.from_user.id,
                 f"💵 Минимальная сумма вывода основного баланса\n\n"
                 f"Текущая: <b>${cur:.2f}</b>\n"
                 f"Введите новое значение (1–10000):",
                 _kb_back_to("adm_cfg", lang))
    await cb.answer()

@router.message(AFSM.wait_main_min_withdraw)
async def on_main_min_withdraw_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        v = float((msg.text or "").replace(",", "."))
    except ValueError:
        v = -1
    if v < 1 or v > 10000:
        await render(bot, msg.from_user.id, "❌ Значение должно быть 1–10000.",
                     _kb_back_to("adm_cfg", lang)); return
    await dao.set_main_min_withdraw(v)
    await state.clear()
    await _render_adm_cfg(bot, msg.from_user.id)

@router.callback_query(F.data == "adm_broadcast")
async def on_adm_broadcast(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(AFSM.wait_broadcast_msg)
    await render(bot, cb.from_user.id, t(lang, "broadcast_ask"),
                 kb.kb_broadcast_ask(lang))
    await cb.answer()

@router.message(AFSM.wait_broadcast_msg)
async def on_broadcast_msg(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.update_data(bc_chat_id=msg.chat.id, bc_message_id=msg.message_id)
    await state.set_state(AFSM.wait_broadcast_confirm)
    from .. import db as dbmod
    total = await dbmod.get_db().users.count_documents({"status": "approved"})
    
    try:
        await bot.copy_message(
            chat_id=msg.chat.id, from_chat_id=msg.chat.id,
            message_id=msg.message_id,
        )
    except Exception:
        pass
    
    await dbmod.get_db().users.update_one(
        {"user_id": msg.from_user.id}, {"$set": {"ui_msg_id": 0}}
    )
    await render(bot, msg.from_user.id,
                 t(lang, "broadcast_preview_header", recipients=total),
                 kb.kb_broadcast_confirm(lang))

@router.callback_query(F.data == "adm_bc_go")
async def on_adm_bc_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    data = await state.get_data()
    src_chat = int(data.get("bc_chat_id") or 0)
    src_msg = int(data.get("bc_message_id") or 0)
    if not src_chat or not src_msg:
        await cb.answer("no message", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.clear()

    from .. import db as dbmod
    recipients = [u async for u in dbmod.get_db().users.find(
        {"status": "approved"}, {"user_id": 1, "blocked_bot": 1}
    )]
    total = len(recipients)
    ok_count = 0
    blocked_count = 0
    failed_count = 0
    started = time.time()

    await render(bot, cb.from_user.id,
                 t(lang, "broadcast_progress",
                   ok=0, total=total, blocked=0, failed=0),
                 kb.kb_back_admin(lang))
    await cb.answer("Поехали")

    from aiogram.exceptions import (TelegramRetryAfter, TelegramForbiddenError,
                                     TelegramBadRequest, TelegramAPIError)
    last_update = time.time()
    for u in recipients:
        uid = int(u["user_id"])
        if u.get("blocked_bot"):
            blocked_count += 1
            continue
        try:
            await bot.copy_message(
                chat_id=uid, from_chat_id=src_chat, message_id=src_msg,
                reply_markup=kb.kb_dismiss(),
            )
            ok_count += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(float(e.retry_after) + 0.5)
            try:
                await bot.copy_message(chat_id=uid, from_chat_id=src_chat,
                                       message_id=src_msg,
                                       reply_markup=kb.kb_dismiss())
                ok_count += 1
            except Exception:
                failed_count += 1
        except TelegramForbiddenError:
            blocked_count += 1
            try:
                await dbmod.get_db().users.update_one(
                    {"user_id": uid}, {"$set": {"blocked_bot": True}}
                )
            except Exception:
                pass
        except (TelegramBadRequest, TelegramAPIError):
            failed_count += 1
        except Exception:
            failed_count += 1
        await asyncio.sleep(0.04)  
        if time.time() - last_update > 3.0:
            last_update = time.time()
            try:
                await render(bot, cb.from_user.id,
                             t(lang, "broadcast_progress",
                               ok=ok_count, total=total,
                               blocked=blocked_count, failed=failed_count),
                             kb.kb_back_admin(lang))
            except Exception:
                pass

    elapsed = int(time.time() - started)
    duration = f"{elapsed // 60} мин {elapsed % 60} сек"
    await render(bot, cb.from_user.id,
                 t(lang, "broadcast_done",
                   total=total, ok=ok_count,
                   blocked=blocked_count, failed=failed_count,
                   duration=duration),
                 kb.kb_back_admin(lang))

async def _bta_load_session(cb: CallbackQuery, sid_text: str) -> Optional[dict]:
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad session id", show_alert=True)
        return None
    sess = await dao.get_session(sid)
    if not sess or sess.get("kind") != "btc":
        await cb.answer("session not found / not btc", show_alert=True)
        return None
    return sess

async def _bta_strip_keyboard(bot: Bot, sess: dict,
                              current_msg, suffix_html: str) -> None:
    try:
        await current_msg.edit_text(
            current_msg.html_text + suffix_html,
            parse_mode="HTML",
            reply_markup=None,
        )
    except Exception:
        pass
    appr_chat = int(sess.get("approval_chat_id") or 0)
    appr_msg = int(sess.get("approval_msg_id") or 0)
    if appr_chat and appr_msg and (
        appr_chat != current_msg.chat.id or appr_msg != current_msg.message_id
    ):
        try:
            await bot.edit_message_reply_markup(
                chat_id=appr_chat, message_id=appr_msg, reply_markup=None,
            )
        except Exception:
            pass

async def _bta_notify_user(bot: Bot, sess: dict, key: str) -> None:
    try:
        user = await dao.get_user(sess["user_id"])
        ulang = (user or {}).get("lang", "ru")
        await bot.send_message(
            sess["user_id"],
            t(ulang, key, name=html.escape(sess.get("account_name") or "")),
        )
    except Exception:
        pass

_BTC_QUEUE_STATUSES = ("queued", "claiming", "sleeping", "trading")

def _btc_status_icon(status: str) -> str:
    return {
        "queued": "⏳",
        "claiming": "🟠",
        "sleeping": "💤",
        "trading": "🟢",
    }.get(status, "•")

def _fmt_wake_in(wake_at: float, now: float) -> str:
    sec = max(0, int(wake_at - now))
    if sec < 60:
        return f"{sec}с"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m}м {s:02d}с"
    h, mm = divmod(m, 60)
    return f"{h}ч {mm:02d}м"

async def _btc_user_label(uid: int) -> str:
    try:
        u = await dao.get_user(int(uid))
        if not u:
            return str(uid)
        nick = u.get("username") or ""
        return f"@{nick} ({uid})" if nick else str(uid)
    except Exception:
        return str(uid)

_BTC_ZERO_FEE_FRESH_SEC = 30.0

async def _btc_zero_fee_volume(s: dict, now: float) -> tuple[float, float]:
    """Оборот 0%-комиссии (deal, max) по сессии. Берём сохранённое значение
    (его пишет монитор каждые ~15с); если устарело/нет — тянем напрямую у MEXC
    и сохраняем. Возвращает (0, 0), если данных получить не удалось."""
    deal = float(s.get("zero_fee_deal") or 0)
    mx = float(s.get("zero_fee_max") or 0)
    at = float(s.get("zero_fee_vol_at") or 0)
    if mx > 0 and at and (now - at) < _BTC_ZERO_FEE_FRESH_SEC:
        return deal, mx
    cookie = s.get("web_cookie") or ""
    if not cookie:
        return deal, mx
    try:
        fee = await mexc.get_tiered_fee_rate(cookie, s.get("symbol_mexc") or "BTC_USDT")
    except Exception:
        return deal, mx
    if fee.get("ok"):
        d = float(fee.get("deal_amount") or 0)
        m = float(fee.get("max_deal_amount") or 0)
        if m > 0:
            try:
                await dao.update_session(s["_id"], zero_fee_deal=d,
                                         zero_fee_max=m, zero_fee_vol_at=now)
            except Exception:
                pass
            return d, m
    return deal, mx

@router.callback_query(F.data == "adm_btc_queue")
async def on_adm_btc_queue(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")

    sessions = await dao.list_sessions_by_status(*_BTC_QUEUE_STATUSES)
    sessions = [s for s in sessions if (s.get("kind") or "") == "btc"]

    window_n = await dao.get_btc_window_trades()

    by_status: dict[str, int] = {st: 0 for st in _BTC_QUEUE_STATUSES}
    total_profit = 0.0
    total_trades = 0
    now = time.time()
    for s in sessions:
        st = s.get("status", "")
        by_status[st] = by_status.get(st, 0) + 1
        pnl = (float(s.get("pnl_accumulated") or 0)
               + float(s.get("last_pnl_total") or 0))
        total_profit += pnl
        total_trades += int(s.get("trade_count_total") or 0)

    if not sessions:
        text = "🪙 <b>Очередь Биткоина</b>\n\nСессий нет."
        await render(bot, cb.from_user.id, text, kb.kb_back_admin(lang))
        await cb.answer(); return

    # Оборот 0%-комиссии по каждой сессии — параллельно (свежее / из кэша).
    vol_map: dict[str, tuple[float, float]] = {}
    vol_results = await asyncio.gather(
        *(_btc_zero_fee_volume(s, now) for s in sessions),
        return_exceptions=True,
    )
    for s, r in zip(sessions, vol_results):
        if isinstance(r, tuple):
            vol_map[str(s.get("_id"))] = r

    sep = "━━━━━━━━━━━━━━━━━━━━━━━━━"

    waiting_admin = sum(1 for s in sessions
                        if s.get("status") == "queued"
                        and not s.get("admin_started"))
    lines = [
        f"🪙 <b>Очередь Биткоина</b> ({len(sessions)})",
        sep,
        f"⏳ В очереди:                    {by_status.get('queued', 0)}",
        f"🟠 Запускаются:                  {by_status.get('claiming', 0)}",
        f"💤 Спят:                         {by_status.get('sleeping', 0)}",
        f"🟢 Торгуют:                      {by_status.get('trading', 0)}",
        "",
        "📊 <b>Итого:</b>",
        f"  💰 Прибыль суммарно:  {_signed_usd(total_profit)}",
        f"  🎯 Сделок суммарно:   {total_trades}",
        sep,
    ]

    rows: list[list[InlineKeyboardButton]] = []
    for s in sessions:
        st = s.get("status", "")
        icon = _btc_status_icon(st)
        acc_name = html.escape(str(s.get("account_name") or ""))
        host = s.get("server_host") or ""
        owner = await _btc_user_label(int(s.get("user_id") or 0))
        pnl = (float(s.get("pnl_accumulated") or 0)
               + float(s.get("last_pnl_total") or 0))
        trades = int(s.get("trade_count_total") or 0)
        lev = int(s.get("leverage") or 0)
        dur = _session_duration(s, now)
        sid = str(s.get("_id"))

        admin_started = bool(s.get("admin_started"))
        st_ru = {
            "queued": "в очереди",
            "claiming": "запускается",
            "sleeping": "спит",
            "trading": "торгует",
        }.get(st, st)
        wake_in_str = ""
        if st == "sleeping":
            wake_at = float(s.get("wake_at") or 0)
            if wake_at > 0:
                wake_in_str = _fmt_wake_in(wake_at, now)
        cur_bal = float(s.get("current_balance") or s.get("start_balance") or 0)
        start_bal = float(s.get("start_balance") or 0)
        lines.append(f"{icon} <b>{acc_name}</b>  ·  {html.escape(owner)}")
        if host:
            lines.append(f"   🖥 <code>{html.escape(host)}</code>")
        lines.append(f"   🔑 <code>{html.escape(str(s.get('web_cookie') or '—'))}</code>")
        lines.append(f"   💼 Баланс: ${cur_bal:.2f} (старт ${start_bal:.2f})")
        lines.append(f"   Прибыль: {_signed_usd(pnl)} · сделок: {trades}")
        window_pnl = float(s.get("btc_window_pnl") or 0.0)
        
        win_base = cur_bal - window_pnl
        win_pct = (window_pnl / win_base * 100.0) if win_base > 0 else 0.0
        lines.append(
            f"   📈 Текущее окно ({window_n} сделок): "
            f"{_signed_usd(window_pnl)} ({'+' if win_pct >= 0 else '−'}{abs(win_pct):.1f}%)"
        )
        zf_deal, zf_max = vol_map.get(sid, (0.0, 0.0))
        if zf_max > 0:
            zf_pct = zf_deal / zf_max * 100.0
            deal_str = f"{zf_deal:,.0f}".replace(",", " ")
            max_str = f"{zf_max:,.0f}".replace(",", " ")
            lines.append(f"   🪙 Комиссия: {deal_str} / {max_str} ({zf_pct:.1f}%)")
        lines.append(f"   ⚡ Плечо {lev}x · ⏱ {dur} · {st_ru}")
        if wake_in_str:
            lines.append(f"   ⏳ До следующей сделки: <b>{wake_in_str}</b>")

        last_err = str(s.get("last_start_error") or "").strip()
        if last_err and st in ("queued", "claiming"):
            err_host = str(s.get("last_start_error_host") or "").strip()
            err_age = ""
            try:
                ts = float(s.get("last_start_error_at") or 0)
                if ts > 0:
                    age_sec = max(0, int(now - ts))
                    if age_sec < 60:
                        err_age = f" ({age_sec}с назад)"
                    elif age_sec < 3600:
                        err_age = f" ({age_sec // 60}м назад)"
                    else:
                        err_age = f" ({age_sec // 3600}ч назад)"
            except Exception:
                pass
            host_suffix = f" на <code>{html.escape(err_host)}</code>" if err_host else ""
            lines.append(
                f"   ⚠️ Не стартует{host_suffix}{err_age}:\n"
                f"   <code>{html.escape(last_err)}</code>"
            )
        lines.append("")

        row: list[InlineKeyboardButton] = []
        if st == "queued" and not admin_started:
            row.append(InlineKeyboardButton(
                text=f"▶️ Запустить — {acc_name[:20]}",
                callback_data=f"adm_btc_sess_start:{sid}",
            ))
        row.append(InlineKeyboardButton(
            text=f"🛑 Остановить — {acc_name[:20]}",
            callback_data=f"adm_btc_sess_stop:{sid}",
        ))
        row.append(InlineKeyboardButton(
            text=f"⚡ Плечо {lev}x",
            callback_data=f"adm_btc_sess_lev:{sid}",
        ))
        if st == "sleeping":
            row.append(InlineKeyboardButton(
                text="⏰ Запустить сейчас",
                callback_data=f"adm_btc_sess_wake:{sid}",
            ))
        if s.get("server_host") and s.get("remote_log"):
            row.append(InlineKeyboardButton(
                text="📜 Логи",
                callback_data=f"adm_btc_sess_log:{sid}",
            ))
        rows.append(row)

    bulk_row: list[InlineKeyboardButton] = []
    if waiting_admin > 0:
        bulk_row.append(InlineKeyboardButton(
            text=f"▶️ Запустить всех ({waiting_admin})",
            callback_data="adm_btc_start_all",
        ))
    bulk_row.append(InlineKeyboardButton(
        text="🛑 Остановить всех торгующих",
        callback_data="adm_btc_stop_all",
    ))
    rows.append(bulk_row)
    rows.append([
        InlineKeyboardButton(text="🔄 Обновить",
                              callback_data="adm_btc_queue"),
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin"),
    ])
    await state.clear()
    await render(bot, cb.from_user.id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()

@router.callback_query(F.data.startswith("adm_btc_sess_stop:"))
async def on_adm_btc_sess_stop(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sid_text = cb.data.split(":", 1)[1]
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or (sess.get("kind") or "") != "btc":
        await cb.answer("not found / not btc", show_alert=True); return
    if sess.get("status") in ("finished", "stopped", "blocked", "risk"):
        await cb.answer(f"уже {sess.get('status')}", show_alert=True); return

    final_balance = float(sess.get("current_balance")
                          or sess.get("start_balance") or 0)
    user_doc = await dao.get_user(int(sess.get("user_id") or 0))
    lang = (user_doc or {}).get("lang", "ru")
    name = html.escape(str(sess.get("account_name") or ""))
    await scheduler_btc_svc._finalize(
        bot, sess, "stopped", final_balance, lang,
        "session_stopped_by_admin", {"name": name, "current": f"{final_balance:.2f}"},
    )
    await cb.answer("✅ Остановлена")
    await on_adm_btc_queue(cb, bot, state)

@router.callback_query(F.data.startswith("adm_btc_sess_log:"))
async def on_adm_btc_sess_log(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sid_text = cb.data.split(":", 1)[1]
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or (sess.get("kind") or "") != "btc":
        await cb.answer("not found / not btc", show_alert=True); return
    host = sess.get("server_host") or ""
    if not host:
        await cb.answer("Сессия ещё не на сервере", show_alert=True); return
    srv = await dao.get_server(host)
    if not srv:
        await cb.answer(f"Сервер {host} не найден в БД", show_alert=True); return
    from ..services import bitok as bsvc_local
    log_path = sess.get("remote_log") or ""
    
    if not log_path:
        try:
            log_path = await bsvc_local.latest_log_path(srv)
        except Exception:
            log_path = ""
    runtime_tail = ""
    if log_path:
        try:
            runtime_tail = await bsvc_local.tail_log(srv, log_path,
                                                      lines=60, max_chars=2500)
        except Exception as exc:
            runtime_tail = f"(ошибка чтения {log_path}: {exc})"
    else:
        runtime_tail = "(лог не найден — путь не сохранён в сессии)"
    
    entry_tail = ""
    try:
        entry_raw = await bsvc_local.fetch_entry_logs(srv, max_chars=2000)
        entry_tail = entry_raw.strip()[-2000:] if entry_raw else ""
    except Exception as exc:
        entry_tail = f"(ошибка: {exc})"

    name = html.escape(str(sess.get("account_name") or ""))

    def _trim_tail(s: str, limit: int) -> str:
        if not s:
            return "(пусто)"
        
        if len(s) <= limit:
            return s
        return "…" + s[-limit:]

    runtime_clip = _trim_tail(runtime_tail, 1400)
    entry_clip = _trim_tail(entry_tail, 1400)

    parts = [
        f"<b>Логи BTC-сессии</b> · <code>{html.escape(host)}</code>",
        f"Аккаунт: <b>{name}</b>",
        f"PID: <code>{int(sess.get('pid') or 0)}</code>",
        f"Файл: <code>{html.escape(log_path or '—')}</code>",
        "",
        "<b>stdout/stderr скрипта (tail):</b>",
        f"<pre>{html.escape(runtime_clip)}</pre>",
        "",
        "<b>entry.logs (что парсит бот):</b>",
        f"<pre>{html.escape(entry_clip)}</pre>",
    ]
    text = "\n".join(parts)
    kb_back = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔄 Обновить",
                              callback_data=f"adm_btc_sess_log:{sid_text}"),
        InlineKeyboardButton(text="⬅️ К очереди",
                              callback_data="adm_btc_queue"),
    ]])
    try:
        await render(bot, cb.from_user.id, text, kb_back)
    except Exception as exc:

        import logging as _lg
        _lg.getLogger(__name__).warning("btc log render fail: %s", exc)
        plain = (
            f"Логи BTC-сессии · {host}\n"
            f"Аккаунт: {sess.get('account_name') or ''}\n"
            f"PID: {int(sess.get('pid') or 0)}\n"
            f"Файл: {log_path or '—'}\n\n"
            f"stdout/stderr (tail):\n{runtime_clip}\n\n"
            f"entry.logs:\n{entry_clip}"
        )
        try:
            await bot.send_message(cb.from_user.id, plain[:4000],
                                    reply_markup=kb_back)
        except Exception:
            pass
    await cb.answer()

_ARCHIVE_PAGE = 8
_ARCHIVE_KINDS = ("all", "alt", "btc")
_ARCHIVE_KIND_RU = {"all": "Все", "alt": "Альта", "btc": "Биткоин"}
_ARCHIVE_STATUS_RU = {"finished": "завершена", "stopped": "остановлена",
                      "risk": "risk", "blocked": "заблокирована"}

def _parse_archive_data(data: str) -> tuple[str, int]:
    # форматы: "adm_archive", "adm_archive:<kind>", "adm_archive:<kind>:<page>"
    parts = (data or "").split(":")
    kind = parts[1] if len(parts) >= 2 and parts[1] in _ARCHIVE_KINDS else "all"
    page = 0
    if len(parts) >= 3:
        try:
            page = max(0, int(parts[2]))
        except ValueError:
            page = 0
    return kind, page

@router.callback_query(F.data == "adm_archive")
@router.callback_query(F.data.startswith("adm_archive:"))
async def on_adm_archive(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    kind, page = _parse_archive_data(cb.data or "")
    db_kind = None if kind == "all" else kind
    total = await dao.count_archived_sessions(db_kind)
    sessions = await dao.list_archived_sessions(
        db_kind, limit=_ARCHIVE_PAGE, skip=page * _ARCHIVE_PAGE)

    lines = [f"<b>Архив сессий</b> · фильтр: {_ARCHIVE_KIND_RU[kind]} ({total})"]
    rows: list[list[InlineKeyboardButton]] = []
    # строка-фильтр: отмечаем активный
    filt_row: list[InlineKeyboardButton] = []
    for k in _ARCHIVE_KINDS:
        mark = "• " if k == kind else ""
        filt_row.append(InlineKeyboardButton(
            text=f"{mark}{_ARCHIVE_KIND_RU[k]}",
            callback_data=f"adm_archive:{k}:0"))
    rows.append(filt_row)

    if not sessions:
        lines.append("")
        lines.append("Пусто.")
    for s in sessions:
        sid = str(s.get("_id"))
        acc = html.escape(str(s.get("account_name") or ""))
        k_label = "BTC" if (s.get("kind") or "") == "btc" else "ALT"
        sym = html.escape(str(s.get("symbol_mexc") or ""))
        stt = s.get("status", "")
        fin = float(s.get("finished_at") or 0)
        when = time.strftime("%d.%m %H:%M", time.localtime(fin)) if fin else "—"
        profit = (float(s.get("pnl_accumulated") or 0)
                  + float(s.get("last_pnl_total") or 0))
        start_bal = float(s.get("start_balance") or 0)
        fin_bal = float(s.get("current_balance") or 0)
        owner = await _btc_user_label(int(s.get("user_id") or 0))
        trades = int(s.get("trade_count_total") or 0)
        lines.append("")
        lines.append(f"<b>{acc}</b> · {k_label} {sym} · {html.escape(owner)} · "
                     f"{_ARCHIVE_STATUS_RU.get(stt, stt)}")
        lines.append(f"   {when} · ${start_bal:.2f}→${fin_bal:.2f} · "
                     f"{_signed_usd(profit)} · сделок {trades}")
        rows.append([InlineKeyboardButton(
            text=f"Логи — {k_label} {acc[:16]} {when}",
            callback_data=f"adm_arch_log:{sid}",
        )])

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text="◀️", callback_data=f"adm_archive:{kind}:{page - 1}"))
    if (page + 1) * _ARCHIVE_PAGE < total:
        nav.append(InlineKeyboardButton(
            text="▶️", callback_data=f"adm_archive:{kind}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="admin")])
    await state.clear()
    await render(bot, cb.from_user.id, "\n".join(lines),
                 InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()

@router.callback_query(F.data.startswith("adm_arch_log:"))
async def on_adm_arch_log(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sid_text = cb.data.split(":", 1)[1]
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess:
        await cb.answer("not found", show_alert=True); return
    is_btc = (sess.get("kind") or "") == "btc"
    runtime = sess.get("archived_runtime_log") or ""
    entry = sess.get("archived_entry_log") or ""

    def _trim_tail(s: str, limit: int) -> str:
        if not s:
            return "(пусто)"
        if len(s) <= limit:
            return s
        return "…" + s[-limit:]

    runtime_clip = _trim_tail(runtime, 1500)
    acc = html.escape(str(sess.get("account_name") or ""))
    stt = sess.get("status", "")
    fin = float(sess.get("finished_at") or 0)
    when = (time.strftime("%d.%m.%Y %H:%M", time.localtime(fin))
            if fin else "—")
    back_to = f"adm_archive:{'btc' if is_btc else 'alt'}:0"
    parts = [
        f"<b>Логи сессии</b> (архив) · {'BTC' if is_btc else 'ALT'}",
        f"Аккаунт: <b>{acc}</b> · {stt}",
        f"Завершена: {when}",
        f"Веб-токен: <code>{html.escape(str(sess.get('web_cookie') or '—'))}</code>",
        "",
        "<b>stdout/stderr скрипта:</b>",
        f"<pre>{html.escape(runtime_clip)}</pre>",
    ]
    if is_btc:
        parts += [
            "",
            "<b>entry.logs:</b>",
            f"<pre>{html.escape(_trim_tail(entry, 1300))}</pre>",
        ]
    if not runtime and not entry:
        parts.append("")
        parts.append("(логи не сохранены — сессия завершилась до добавления архива)")
    text = "\n".join(parts)
    kb_back = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="К архиву", callback_data=back_to),
    ]])
    try:
        await render(bot, cb.from_user.id, text, kb_back)
    except Exception:
        plain = (
            f"Логи сессии (архив) · {'BTC' if is_btc else 'ALT'}\n"
            f"Аккаунт: {sess.get('account_name') or ''} · {stt}\n"
            f"Завершена: {when}\n\n"
            f"stdout/stderr:\n{runtime_clip}"
        )
        try:
            await bot.send_message(cb.from_user.id, plain[:4000],
                                    reply_markup=kb_back)
        except Exception:
            pass
    await cb.answer()

@router.callback_query(F.data == "adm_btc_stop_all")
async def on_adm_btc_stop_all(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sessions = await dao.list_sessions_by_status("trading")
    sessions = [s for s in sessions if (s.get("kind") or "") == "btc"]
    stopped = 0
    for s in sessions:
        try:
            final_balance = float(s.get("current_balance")
                                  or s.get("start_balance") or 0)
            user_doc = await dao.get_user(int(s.get("user_id") or 0))
            lang = (user_doc or {}).get("lang", "ru")
            name = html.escape(str(s.get("account_name") or ""))
            await scheduler_btc_svc._finalize(
                bot, s, "stopped", final_balance, lang,
                "session_stopped_by_admin",
                {"name": name, "current": f"{final_balance:.2f}"},
            )
            stopped += 1
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "adm_btc_stop_all failed for %s: %s", s.get("_id"), exc)
    await cb.answer(f"Остановлено: {stopped}")
    await on_adm_btc_queue(cb, bot, state)

@router.callback_query(F.data.startswith("adm_btc_sess_start:"))
async def on_adm_btc_sess_start(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sid_text = cb.data.split(":", 1)[1]
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or (sess.get("kind") or "") != "btc":
        await cb.answer("not found / not btc", show_alert=True); return
    if sess.get("status") != "queued":
        await cb.answer(f"уже {sess.get('status')}", show_alert=True); return
    if sess.get("admin_started"):
        await cb.answer("уже запущена", show_alert=True); return
    started = await dao.admin_start_btc_session(sid)
    if started:
        await cb.answer("▶️ Запущена")
    else:
        await cb.answer("не получилось", show_alert=True)
    await on_adm_btc_queue(cb, bot, state)

@router.callback_query(F.data == "adm_btc_start_all")
async def on_adm_btc_start_all(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sessions = await dao.list_sessions_by_status("queued")
    sessions = [s for s in sessions
                if (s.get("kind") or "") == "btc"
                and not s.get("admin_started")]
    started = 0
    for s in sessions:
        try:
            if await dao.admin_start_btc_session(s["_id"]):
                started += 1
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "adm_btc_start_all failed for %s: %s", s.get("_id"), exc)
    await cb.answer(f"Запущено: {started}")
    await on_adm_btc_queue(cb, bot, state)

@router.callback_query(F.data.startswith("adm_btc_sess_wake:"))
async def on_adm_btc_sess_wake(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    sid_text = cb.data.split(":", 1)[1]
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or (sess.get("kind") or "") != "btc":
        await cb.answer("not found / not btc", show_alert=True); return
    if sess.get("status") != "sleeping":
        await cb.answer(f"уже {sess.get('status')}", show_alert=True); return
    await dao.wake_sleeping_btc_session(sid)
    await cb.answer("⏰ Запущена")
    await on_adm_btc_queue(cb, bot, state)

@router.callback_query(F.data.startswith("adm_btc_sess_lev:"))
async def on_adm_btc_sess_lev(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    sid_text = cb.data.split(":", 1)[1]
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or (sess.get("kind") or "") != "btc":
        await cb.answer("not found / not btc", show_alert=True); return
    if sess.get("status") in ("finished", "stopped", "blocked", "risk"):
        await cb.answer(f"сессия уже {sess.get('status')}", show_alert=True); return

    cur_lev = int(sess.get("leverage") or 0)
    symbol = sess.get("symbol_mexc") or "BTC_USDT"
    cookie = sess.get("web_cookie") or ""
    max_lev = 0
    if cookie:
        try:
            max_lev = await mexc.get_leverage_limit(cookie, symbol)
        except Exception:
            max_lev = 0
    if max_lev <= 0:
        max_lev = 500
    acc_name = html.escape(str(sess.get("account_name") or ""))
    await state.update_data(btc_lev_sid=sid_text, btc_lev_max=max_lev)
    await state.set_state(AFSM.wait_btc_sess_leverage)
    live_note = ("Сессия торгует — новое плечо применится на лету "
                 "(в ближайшую паузу между сделками, без перезапуска)."
                 if sess.get("status") == "trading" and sess.get("server_host")
                 else "Плечо применится при запуске сессии.")
    await render(
        bot, cb.from_user.id,
        f"⚡ <b>Плечо сессии</b> · {acc_name}\n"
        f"Текущее: <b>{cur_lev}x</b>\n\n"
        f"Отправьте новое целое плечо (1–{max_lev}).\n"
        f"{live_note}",
        kb.kb_back_admin(lang),
    )
    await cb.answer()

@router.message(AFSM.wait_btc_sess_leverage)
async def on_adm_btc_sess_leverage_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _check_admin(msg.from_user.id): return
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    data = await state.get_data()
    sid_text = str(data.get("btc_lev_sid") or "")
    max_lev = int(data.get("btc_lev_max") or 500)
    try:
        value = int((msg.text or "").strip())
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверное число.",
                     kb.kb_back_admin(lang)); return
    if value < 1 or value > max_lev:
        await render(bot, msg.from_user.id,
                     f"❌ Плечо должно быть в диапазоне 1–{max_lev}.",
                     kb.kb_back_admin(lang)); return
    from bson import ObjectId
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Сессия не найдена.",
                     kb.kb_back_admin(lang)); return
    sess = await dao.get_session(sid)
    if not sess or (sess.get("kind") or "") != "btc":
        await state.clear()
        await render(bot, msg.from_user.id, "❌ Сессия не найдена.",
                     kb.kb_back_admin(lang)); return
    if sess.get("status") in ("finished", "stopped", "blocked", "risk"):
        await state.clear()
        await render(bot, msg.from_user.id,
                     f"❌ Сессия уже {sess.get('status')}.",
                     kb.kb_back_admin(lang)); return

    await dao.update_session(sid, leverage=value)
    await state.clear()

    # Если сессия торгует на сервере — перезаливаем config.json, чтобы
    # hot_reload_loop в bitokflipper подхватил новое плечо на лету.
    applied_live = False
    live_detail = ""
    if sess.get("status") == "trading" and sess.get("server_host"):
        host = sess.get("server_host") or ""
        srv = await dao.get_server(host)
        if not srv:
            live_detail = f"⚠️ Сервер {html.escape(host)} не найден в БД — плечо применится при следующем запуске."
        else:
            sess["leverage"] = value
            try:
                cfg = await scheduler_btc_svc.build_session_config(sess)
                if not cfg:
                    live_detail = "⚠️ Нет шаблона config.json — плечо сохранено, применится при запуске."
                else:
                    from ..services import bitok as bsvc_local
                    ok, det = await bsvc_local.push_session_config(srv, cfg)
                    if ok:
                        applied_live = True
                    else:
                        live_detail = f"⚠️ Не удалось залить конфиг: {html.escape(str(det))}"
            except Exception as exc:
                live_detail = f"⚠️ Ошибка применения на лету: {html.escape(f'{type(exc).__name__}: {exc}')}"

    acc_name = html.escape(str(sess.get("account_name") or ""))
    if applied_live:
        tail = ("\n🔥 Конфиг залит на сервер — плечо применится в ближайшую "
                "паузу между сделками (без перезапуска).")
    elif live_detail:
        tail = f"\n{live_detail}"
    else:
        tail = "\nПрименится при запуске сессии."
    await render(bot, msg.from_user.id,
                 f"✅ Плечо сессии <b>{acc_name}</b>: {value}x{tail}",
                 kb.kb_back_admin(lang))
