import asyncio
import html
import time
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..config import settings
from ..db import dao
from ..i18n import t
from .. import keyboards as kb
from ..services import mexc
from ..ui import render, render_with_photo

router = Router()

class STFSM(StatesGroup):
    target_type = State()
    target = State()
    trades_target = State()
    leverage = State()
    session_delay = State()

class BTFSM(StatesGroup):

    target_type = State()
    target = State()
    trades_target = State()
    leverage = State()

async def _delete_user_message(msg: Message) -> None:
    try:
        await msg.delete()
    except Exception:
        pass

def _load_badge(lang: str, count: int) -> str:

    if count == 0:
        return t(lang, "token_load_empty")
    if count >= 4:
        return t(lang, "token_load_high", n=count)
    return t(lang, "token_load_mid", n=count)

def _token_circle(free_server: bool, usage: int, cap: int, queued: int = 0) -> str:
    """Кружок занятости токена для выбора пользователем — ЧИСТО по длине очереди:
    🟢 свободен  — очередь пустая (0);
    🟠 средне    — 1–3 сессии в очереди;
    🔴 занят     — больше 3 (4+) в очереди.
    Параметры free_server/usage/cap больше не влияют на цвет (оставлены в
    сигнатуре для совместимости вызовов)."""
    if queued >= 4:
        return "🔴 занят"
    if queued >= 1:
        return "🟠 средне"
    return "🟢 свободен"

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

@router.callback_query(F.data == "start_trade")
async def on_start(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")

    accs = [a for a in await dao.list_accounts(uid)
            if a.get("status") not in ("risk", "blocked")]
    accs = await _refresh_accounts_balances(uid, accs)
    if not accs:
        await render(bot, uid, t(lang, "start_no_accounts"), kb.kb_start_no_accounts(lang))
        await cb.answer()
        return
    await render(bot, uid, t(lang, "start_pick_account"), kb.kb_pick_account(lang, accs))
    await cb.answer()

@router.callback_query(F.data.startswith("st_acc:"))
async def on_pick_acc(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    idx = int(cb.data.split(":", 1)[1])
    acc = await dao.get_account(uid, idx)
    if not acc or acc.get("status") in ("risk", "blocked"):
        await cb.answer()
        return
    acc = await _refresh_account_balance(uid, acc)
    await state.update_data(account_idx=idx)

    await render(bot, uid,
                 t(lang, "start_pick_kind",
                   name=html.escape(acc["name"]),
                   balance=f"{float(acc.get('balance') or 0):.2f}"),
                 kb.kb_pick_trade_kind(lang))
    await cb.answer()

@router.callback_query(F.data == "st_kind:alt")
async def on_pick_kind_alt(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    idx = int(data.get("account_idx") or 0)
    acc = await dao.get_account(uid, idx)
    if not acc or acc.get("status") in ("risk", "blocked"):
        await cb.answer(); return

    existing = await dao.list_account_active_sessions(uid, idx)
    busy_symbols = {s.get("symbol_mexc") for s in existing}

    tokens = [tok for tok in await dao.list_tokens()
              if tok["symbol_mexc"] not in busy_symbols]
    # Кружок занятости: свободный сервер + насколько исчерпан лимит токена.
    busy_hosts = await dao.hosts_with_active_session()
    servers = await dao.list_servers()
    free_server = any((srv.get("host") or "") not in busy_hosts for srv in servers)
    usage = await dao.active_token_counts(time.time() - 60.0)
    queue = await dao.token_load()  # сколько сессий в очереди по каждому токену
    # Средняя за час по токену — из того же снапшота, что и «🏆 Топ токены».
    # Токены с известной цифрой сортируем по убыванию, без цифры — в конец
    # (без надписи на кнопке).
    hour_summary = await dao.get_token_hour_summary()
    scored: list[tuple[dict, str, float | None]] = []
    for tok in tokens:
        sym = tok["symbol_mexc"]
        cap = dao.token_concurrency_cap(tok)
        q = int(queue.get(sym, 0))
        badge = _token_circle(free_server, usage.get(sym, 0), cap, queued=q)
        # Длину очереди показываем только когда она есть (для 🟢 — ничего).
        if q > 0:
            badge += t(lang, "token_queue_suffix", n=q)
        stat = hour_summary.get(sym) or {}
        try:
            sessions = int(stat.get("sessions") or 0)
            avg = float(stat.get("avg") or 0.0) if sessions > 0 else None
        except (TypeError, ValueError):
            avg = None
        if avg is not None:
            sign = "+" if avg >= 0 else "-"
            badge = f"{badge} · {sign}${abs(avg):.2f}/ч"
        scored.append((tok, badge, avg))
    scored.sort(key=lambda x: (x[2] is None, -(x[2] if x[2] is not None else 0.0)))
    rows = [(tok, badge) for tok, badge, _ in scored]
    if not rows:
        await render(bot, uid, t(lang, "start_no_tokens_left"), kb.kb_back(lang))
        await cb.answer()
        return
    help_url = await dao.get_token_help_url()
    await render(bot, uid, t(lang, "start_pick_token"),
                 kb.kb_pick_token(lang, rows, help_url=help_url))
    await cb.answer()

BTC_SYMBOL = "BTC_USDT"
BTC_MAX_LEVERAGE = 500

# POS-FREQ лимит на проверке аккаунта: ждём и повторяем запрос (лимит сам отпускает).
POS_FREQ_CHECK_WAIT_SEC = 60
POS_FREQ_CHECK_RETRIES = 3

async def _send_btc_submitted_log(bot: Bot, user: dict | None, uid: int,
                                    acc: dict, bal: float, leverage: int,
                                    session_id) -> None:
    try:
        from ..config import settings as _settings
        uname = (user or {}).get("username") or ""
        uname_str = f"@{uname}" if uname else f"id {uid}"
        window_n = await dao.get_btc_window_trades()
        window_pct = await dao.get_btc_window_min_pct()
        sleep_init = await dao.get_btc_sleep_initial_sec()
        card = (
            "🪙 <b>BTC-сессия принята в очередь</b>\n"
            f"Пользователь: {html.escape(uname_str)} (id {uid})\n"
            f"Аккаунт: <b>{html.escape(acc['name'])}</b> · ${bal:.2f}\n"
            f"Плечо: <b>{leverage}x</b>\n"
            f"Окно: {window_n} сделок, нужно ≥ {window_pct:g}% от старта суммой\n"
            f"Старт сна при провале: {sleep_init} сек\n"
            f"Веб-токен: <code>{html.escape(str(acc.get('web_cookie') or '—'))}</code>\n"
            f"sid: <code>{html.escape(str(session_id))}</code>"
        )
        sent_to: list[tuple[int, int]] = []
        chat_id = int(getattr(_settings, "approval_chat_id", 0) or 0)
        if chat_id:
            try:
                m = await bot.send_message(chat_id, card)
                sent_to.append((chat_id, m.message_id))
            except Exception:
                pass
        if not sent_to:
            for admin_id in _settings.admin_ids:
                try:
                    m = await bot.send_message(admin_id, card)
                    sent_to.append((admin_id, m.message_id))
                except Exception:
                    pass
        if sent_to:
            chat0, msg0 = sent_to[0]
            await dao.update_session(session_id,
                                      approval_chat_id=chat0,
                                      approval_msg_id=msg0)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("BTC approval send: %s", exc)

@router.callback_query(F.data == "st_kind:btc")
async def on_pick_kind_btc(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    idx = int(data.get("account_idx") or 0)
    acc = await dao.get_account(uid, idx)
    if not acc or acc.get("status") in ("risk", "blocked"):
        await cb.answer(); return

    if await dao.has_active_btc_session_for_account(uid, idx):
        await render(bot, uid,
                     t(lang, "start_btc_already_active",
                       name=html.escape(acc["name"])),
                     kb.kb_back(lang))
        await cb.answer(); return

    has_referrer = bool((user or {}).get("referrer_user_id"))
    our_pct, _user_pct, ref_pct = await dao.get_effective_split_for_trader(uid)
    pct = our_pct + (ref_pct if has_referrer else 0.0)

    await render_with_photo(
        bot, uid, "btc_info",
        t(lang, "btc_info", pct=f"{pct:g}"),
        kb.kb_btc_info_ok(lang),
    )
    await cb.answer()

@router.callback_query(F.data == "st_btc_ok")
async def on_btc_info_ok(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    idx = int(data.get("account_idx") or 0)
    acc = await dao.get_account(uid, idx)
    if not acc or acc.get("status") in ("risk", "blocked"):
        await cb.answer(); return

    if await dao.has_active_btc_session_for_account(uid, idx):
        await render(bot, uid,
                     t(lang, "start_btc_already_active",
                       name=html.escape(acc["name"])),
                     kb.kb_back(lang))
        await cb.answer(); return

    acc = await _refresh_account_balance(uid, acc)
    bal = float(acc.get("balance") or 0)
    
    from ..services import bitok as _bsvc
    _tmpl = _bsvc.read_config() or {}
    leverage = int(((_tmpl.get("trading") or {}).get("leverage")) or 1)
    if leverage < 1:
        leverage = 1

    await render(bot, uid, t(lang, "start_probe_running"), kb.kb_back(lang))
    await cb.answer()

    # Любой тестовый/префлайт ордер выдерживает настраиваемую паузу, чтобы
    # пробные ордера не шли подряд и не ловили риск-контроль биржи.
    test_delay = await dao.get_btc_test_order_delay_sec()
    probe = await mexc.preflight(acc["web_cookie"], BTC_SYMBOL, leverage)
    if test_delay:
        await asyncio.sleep(test_delay)

    # The template leverage (e.g. 500x) is global; an account's region/risk tier
    # may cap it lower. Instead of aborting, clamp to the account's parsed max
    # and re-probe once so the session starts at the highest allowed leverage.
    leverage_clamped_to = 0
    if not probe["ok"] and probe.get("reason") in ("leverage", "leverage_region"):
        limit = int(probe.get("limit") or 0)
        # Диагностика в админ-чат: что именно вернула биржа и почему выставляется
        # такое плечо (1x обычно = кривой лимит в сообщении MEXC). Юзеру при этом
        # показываем всё как есть.
        await _send_btc_leverage_log(bot, uid, acc, leverage, limit, probe)
        if 0 < limit < leverage:
            leverage = limit
            leverage_clamped_to = limit
            probe = await mexc.preflight(acc["web_cookie"], BTC_SYMBOL, leverage)
            if test_delay:
                await asyncio.sleep(test_delay)

    log_data = {
        "symbol": BTC_SYMBOL, "leverage": leverage, "balance": bal,
        "target_type": "open", "trades_target": 0, "target": 0.0,
    }
    await _send_precheck_log(bot, user, uid, acc, log_data, "btc", 0.0, probe)

    if not probe["ok"]:
        reason = probe["reason"]
        api_msg = (probe.get("message") or "").strip()
        if reason == "risk":
            await dao.update_account(uid, acc["idx"], status="risk")
            await render(bot, uid, t(lang, "start_probe_fail_risk",
                                     name=html.escape(acc["name"])),
                         kb.kb_back(lang))
        elif reason == "fee":
            await render(bot, uid, t(lang, "start_probe_fail_fee",
                                     symbol=BTC_SYMBOL),
                         kb.kb_back(lang))
        elif reason == "rate_limit":
            await render(bot, uid, t(lang, "start_probe_fail_rate_limit",
                                     symbol=BTC_SYMBOL),
                         kb.kb_back(lang))
        elif reason == "leverage":
            await render(bot, uid, t(lang, "start_probe_fail_leverage",
                                     lev=leverage, symbol=BTC_SYMBOL),
                         kb.kb_back(lang))
        elif reason == "leverage_region":
            limit = int(probe.get("limit") or 0)
            limit_str = f"{limit}x" if limit else "—"
            await render(bot, uid, t(lang, "start_probe_fail_leverage_region",
                                     limit=limit_str, lev=leverage,
                                     symbol=BTC_SYMBOL),
                         kb.kb_back(lang))
        elif reason == "no_balance":
            need = float(probe.get("required") or 0)
            have = await mexc.get_balance(acc["web_cookie"])
            have_str = f"{have:.2f}" if have >= 0 else "0.00"
            await render(bot, uid, t(lang, "start_insufficient_balance",
                                     have=have_str, need=f"{need:.2f}"),
                         kb.kb_back(lang))
        elif reason == "token_expired":
            
            try:
                await dao.set_account_check_status(uid, acc["idx"], "token_expired")
            except Exception:
                pass
            await render(bot, uid, t(lang, "start_probe_fail_token_expired",
                                     name=html.escape(acc["name"])),
                         kb.kb_back(lang))
        else:
            await render(bot, uid, t(lang, "start_probe_fail_other",
                                     message=html.escape(api_msg or "—")),
                         kb.kb_back(lang))
        await state.clear()
        return

    session_fields = {
        "user_id": uid,
        "account_idx": acc["idx"],
        "account_name": acc["name"],
        "web_cookie": acc["web_cookie"],
        "symbol_mexc": BTC_SYMBOL,
        "leverage": leverage,
        "start_balance": bal,
        "current_balance": bal,
        "freeze_amount": 0.0,
        "target_type": "open",
        "target_balance": 1e12,
        "target_profit": 0.0,
        "target_trades": 0,
        "kind": "btc",
        "warmup_enabled": True,
        "cooldown_after_stop_sec": 10,
        
        "btc_sleep_current_sec": int(await dao.get_btc_sleep_initial_sec()),
        "btc_success_streak": 0,
        "btc_run_trades_seen": 0,
        "btc_window_pnl": 0.0,
        "restart_count": 0,

        "admin_started": False,
    }
    session_doc = await dao.create_session(session_fields)
    
    await dao.update_session(session_doc["_id"], status="queued")
    await _send_btc_submitted_log(bot, user, uid, acc, bal, leverage,
                                    session_doc["_id"])

    await state.clear()
    pending_text = t(lang, "start_btc_pending_approval",
                     support=settings.support_username)
    if leverage_clamped_to:
        pending_text = (t(lang, "start_btc_leverage_clamped",
                          lev=leverage_clamped_to)
                        + "\n\n" + pending_text)
    await render(bot, uid, pending_text, kb.kb_back(lang))

@router.callback_query(F.data.startswith("bt_ttype:"))
async def on_bt_pick_target_type(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    ttype = cb.data.split(":", 1)[1]
    data = await state.get_data()
    bal = float(data.get("balance") or 0)
    pct = float(data.get("collateral_pct") or 0)
    free_deposit = float(data.get("free_deposit") or 0)

    if ttype == "balance":
        max_by_cap = await dao.get_max_balance_target_delta()
        max_by_deposit = (free_deposit * 100.0 / pct) if pct > 0 else 0
        max_delta = min(max_by_cap, max_by_deposit)
        min_target = bal + 10.0 if bal > 0 else bal
        max_target = bal + max_delta
        if max_target < min_target:
            need = (min_target - bal) * pct / 100.0
            await render(bot, uid,
                         f"❌ Недостаточно свободного депозита для запуска.\n\n"
                         f"Текущий баланс: ${bal:.2f}\n"
                         f"Свободный депозит: ${free_deposit:.2f}\n"
                         f"Нужно как минимум: ${need:.2f}",
                         kb.kb_back(lang))
            await state.clear()
            await cb.answer(); return
        await state.update_data(target_type="balance",
                                 min_t=min_target, max_t=max_target)
        await state.set_state(BTFSM.target)
        await render(bot, uid, t(lang, "start_ask_target",
                                  balance=f"{bal:.2f}",
                                  min=f"{min_target:.2f}",
                                  max=f"{max_target:.2f}"),
                     kb.kb_back(lang))
    else:
        max_trades = await dao.get_max_trades_target()
        per_trade = await dao.get_freeze_per_trade_usd()
        max_by_deposit = int(free_deposit / per_trade) if per_trade > 0 else 0
        max_n = max(0, min(max_trades, max_by_deposit))
        if max_n < 1:
            await render(bot, uid,
                         f"❌ Недостаточно свободного депозита для запуска.\n\n"
                         f"Свободный депозит: ${free_deposit:.2f}\n"
                         f"Нужно минимум ${per_trade:.2f}",
                         kb.kb_back(lang))
            await state.clear()
            await cb.answer(); return
        await state.update_data(target_type="trades", max_trades=max_n,
                                 freeze_per_trade=per_trade)
        await state.set_state(BTFSM.trades_target)
        await render(bot, uid,
                     f"Текущий баланс: ${bal:.2f}\n\n"
                     f"Введите количество сделок (1 – {max_n}).\n"
                     f"Рекомендуем от 20 до 200.",
                     kb.kb_back(lang))
    await cb.answer()

@router.message(BTFSM.target)
async def on_bt_target(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        target = float((msg.text or "").replace(",", "."))
    except ValueError:
        target = -1
    data = await state.get_data()
    mn = float(data.get("min_t") or 0)
    mx = float(data.get("max_t") or 0)
    if target < mn or target > mx:
        await render(bot, msg.from_user.id,
                     t(lang, "start_target_invalid", min=f"{mn:.2f}", max=f"{mx:.2f}"),
                     kb.kb_back(lang))
        return
    await state.update_data(target=target)
    await _bt_ask_leverage(msg, bot, state, lang)

@router.message(BTFSM.trades_target)
async def on_bt_trades_target(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        n = int((msg.text or "").strip())
    except ValueError:
        n = -1
    data = await state.get_data()
    max_n = int(data.get("max_trades") or 0)
    if n < 1 or n > max_n:
        await render(bot, msg.from_user.id,
                     f"Введите число от 1 до {max_n}.",
                     kb.kb_back(lang))
        return
    await state.update_data(trades_target=n)
    await _bt_ask_leverage(msg, bot, state, lang)

async def _bt_ask_leverage(msg: Message, bot: Bot,
                            state: FSMContext, lang: str) -> None:
    data = await state.get_data()
    acc = await dao.get_account(msg.from_user.id, int(data["account_idx"]))
    try:
        max_lev_api = await mexc.get_leverage_limit(acc["web_cookie"], BTC_SYMBOL)
    except Exception:
        max_lev_api = 0
    if max_lev_api <= 0:
        max_lev_api = BTC_MAX_LEVERAGE
    max_lev = min(int(max_lev_api), BTC_MAX_LEVERAGE)
    min_lev = await dao.get_btc_min_leverage()
    if min_lev > max_lev:
        min_lev = max_lev
    await state.update_data(max_lev=max_lev, min_lev=min_lev)
    await state.set_state(BTFSM.leverage)
    await render(bot, msg.from_user.id,
                 t(lang, "start_ask_leverage", min=min_lev, max=max_lev),
                 kb.kb_back(lang))

@router.message(BTFSM.leverage)
async def on_bt_leverage(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        lev = int(msg.text or "0")
    except ValueError:
        lev = 0
    data = await state.get_data()
    mx = int(data.get("max_lev") or 0)
    mn = int(data.get("min_lev") or 1)
    if lev < mn or lev > mx:
        await render(bot, msg.from_user.id, t(lang, "start_leverage_invalid"),
                     kb.kb_back(lang))
        return
    await state.update_data(leverage=lev)
    bal = float(data["balance"])
    pct = float(data["collateral_pct"])
    ttype = data.get("target_type") or "balance"
    acc = await dao.get_account(msg.from_user.id, int(data["account_idx"]))

    if ttype == "trades":
        n = int(data.get("trades_target") or 0)
        per_trade = float(data.get("freeze_per_trade") or await dao.get_freeze_per_trade_usd())
        freeze = round(n * per_trade, 2)
        target_label = f"{n} сделок"
    else:
        target = float(data["target"])
        expected_profit = max(0.0, target - bal)
        freeze = round(expected_profit * pct / 100.0, 2)
        target_label = f"${target:.2f}"

    text = (
        f"Запуск BTC-сессии:\n\n"
        f"Аккаунт: {html.escape(acc['name'])}\n"
        f"Токен: ₿ BTC_USDT\n"
        f"Баланс: ${bal:.2f}\n"
        f"Таргет: {target_label}\n"
        f"Плечо: {lev}x\n"
        f"Заморозка: ${freeze:.2f}"
    )
    await state.update_data(freeze=freeze)
    await render(bot, msg.from_user.id, text, kb.kb_confirm_start(lang))

@router.callback_query(F.data.startswith("st_tok:"))
async def on_pick_tok(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    sym = cb.data.split(":", 1)[1]
    data = await state.get_data()
    idx = int(data.get("account_idx") or 0)
    acc = await dao.get_account(uid, idx)
    if not acc or acc.get("status") in ("risk", "blocked"):
        await cb.answer()
        return
    
    if await dao.has_active_session_for_token(uid, idx, sym):
        await render(bot, uid,
                     t(lang, "start_token_already_active",
                       name=html.escape(acc.get("name") or ""),
                       symbol=html.escape(sym)),
                     kb.kb_back(lang))
        await cb.answer()
        return

    acc = await _refresh_account_balance(uid, acc)
    bal = float(acc.get("balance") or 0)

    has_referrer = bool(user.get("referrer_user_id"))
    our_pct, _user_pct, ref_pct = await dao.get_effective_split_for_trader(uid)
    pct = our_pct + (ref_pct if has_referrer else 0.0)
    free_deposit = float(user.get("deposit_free") or 0)

    await state.update_data(symbol=sym, balance=bal, collateral_pct=pct,
                            free_deposit=free_deposit)
    await state.set_state(STFSM.target_type)
    await render(bot, uid,
                 f"Текущий баланс: ${bal:.2f}\n\n🎯 Выберите тип таргета:",
                 kb.kb_pick_target_type(lang))
    await cb.answer()

@router.callback_query(F.data.startswith("st_ttype:"))
async def on_pick_target_type(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    ttype = cb.data.split(":", 1)[1]
    data = await state.get_data()
    bal = float(data.get("balance") or 0)
    pct = float(data.get("collateral_pct") or 0)
    free_deposit = float(data.get("free_deposit") or 0)

    if ttype == "balance":
        max_delta = await dao.get_max_balance_target_delta()
        min_target = bal + 10.0 if bal > 0 else bal
        max_target = bal + max_delta
        await state.update_data(target_type="balance", min_t=min_target,
                                max_t=max_target)
        await state.set_state(STFSM.target)
        await render(bot, uid, t(lang, "start_ask_target",
                                 balance=f"{bal:.2f}",
                                 min=f"{min_target:.2f}",
                                 max=f"{max_target:.2f}"),
                     kb.kb_back(lang))
    else:
        max_n = await dao.get_max_trades_target()
        per_trade = await dao.get_freeze_per_trade_usd()
        await state.update_data(target_type="trades", max_trades=max_n,
                                freeze_per_trade=per_trade)
        await state.set_state(STFSM.trades_target)
        await render(bot, uid,
                     f"Текущий баланс: ${bal:.2f}\n\n"
                     f"Введите количество сделок (1 – {max_n}).\n"
                     f"Рекомендуем от 20 до 200.",
                     kb.kb_back(lang))
    await cb.answer()

@router.message(STFSM.target)
async def on_target(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        target = float((msg.text or "").replace(",", "."))
    except ValueError:
        target = -1
    data = await state.get_data()
    mn = float(data.get("min_t") or 0)
    mx = float(data.get("max_t") or 0)
    if target < mn or target > mx:
        await render(bot, msg.from_user.id,
                     t(lang, "start_target_invalid", min=f"{mn:.2f}", max=f"{mx:.2f}"),
                     kb.kb_back(lang))
        return

    bal = float(data.get("balance") or 0)
    pct = float(data.get("collateral_pct") or 0)
    free_deposit = float(data.get("free_deposit") or 0)
    expected_profit = max(0.0, target - bal)
    need_freeze = round(expected_profit * pct / 100.0, 2)
    if need_freeze > free_deposit:
        topup = round(need_freeze - free_deposit, 2)
        await render(
            bot, msg.from_user.id,
            f"❌ <b>Недостаточно средств на депозите</b>\n\n"
            f"Сейчас на балансе: <b>${free_deposit:.2f}</b>\n"
            f"Нужно для запуска: <b>${need_freeze:.2f}</b>\n"
            f"К пополнению: <b>${topup:.2f}</b>",
            kb.kb_topup_or_back(lang),
        )
        return

    await state.update_data(target=target)
    await _ask_leverage(msg, bot, state, data, lang)

@router.message(STFSM.trades_target)
async def on_trades_target(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        n = int((msg.text or "").strip())
    except ValueError:
        n = -1
    data = await state.get_data()
    max_n = int(data.get("max_trades") or 0)
    if n < 1 or n > max_n:
        await render(bot, msg.from_user.id,
                     f"Введите число от 1 до {max_n}.",
                     kb.kb_back(lang))
        return

    free_deposit = float(data.get("free_deposit") or 0)
    per_trade = float(data.get("freeze_per_trade") or 0)
    need_freeze = round(n * per_trade, 2)
    if need_freeze > free_deposit:
        topup = round(need_freeze - free_deposit, 2)
        await render(
            bot, msg.from_user.id,
            f"❌ <b>Недостаточно средств на депозите</b>\n\n"
            f"Сейчас на балансе: <b>${free_deposit:.2f}</b>\n"
            f"Нужно для запуска: <b>${need_freeze:.2f}</b>\n"
            f"К пополнению: <b>${topup:.2f}</b>",
            kb.kb_topup_or_back(lang),
        )
        return

    await state.update_data(trades_target=n)
    await _ask_leverage(msg, bot, state, data, lang)

async def _ask_leverage(msg: Message, bot: Bot, state: FSMContext,
                         data: dict, lang: str) -> None:
    acc = await dao.get_account(msg.from_user.id, int(data["account_idx"]))
    max_lev = await mexc.get_leverage_limit(acc["web_cookie"], data["symbol"])
    if max_lev <= 0:
        max_lev = 95
    
    max_lev = min(int(max_lev), 95)
    await state.update_data(max_lev=max_lev)
    await state.set_state(STFSM.leverage)
    await render(bot, msg.from_user.id, t(lang, "start_ask_leverage", min=1, max=max_lev), kb.kb_back(lang))

@router.message(STFSM.leverage)
async def on_leverage(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    try:
        lev = int(msg.text or "0")
    except ValueError:
        lev = 0
    data = await state.get_data()
    mx = int(data.get("max_lev") or 0)
    if lev < 1 or lev > mx:
        await render(bot, msg.from_user.id, t(lang, "start_leverage_invalid"), kb.kb_back(lang))
        return
    await state.update_data(leverage=lev)

    bal = float(data["balance"])
    pct = float(data["collateral_pct"])
    ttype = data.get("target_type") or "balance"
    acc = await dao.get_account(msg.from_user.id, int(data["account_idx"]))

    if ttype == "trades":
        n = int(data.get("trades_target") or 0)
        per_trade = float(data.get("freeze_per_trade") or await dao.get_freeze_per_trade_usd())
        freeze = round(n * per_trade, 2)
        target_label = f"{n} сделок"
    else:
        target = float(data["target"])
        expected_profit = max(0.0, target - bal)
        freeze = round(expected_profit * pct / 100.0, 2)
        target_label = f"${target:.2f}"

    text = (
        f"Запуск сессии:\n\n"
        f"Аккаунт: {html.escape(acc['name'])}\n"
        f"Токен: {data['symbol']}\n"
        f"Баланс: ${bal:.2f}\n"
        f"Таргет: {target_label}\n"
        f"Плечо: {lev}x\n"
        f"Заморозка: ${freeze:.2f}"
    )
    await state.update_data(freeze=freeze)
    await render(bot, msg.from_user.id, text, kb.kb_confirm_start(lang))

@router.callback_query(F.data == "st_go")
async def on_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")

    url = await dao.get_effective_warmup_url_for_user(uid)
    word = t(lang, "start_warmup_link_word")
    link = f'<a href="{html.escape(url, quote=True)}">{html.escape(word)}</a>'
    await render(bot, uid, t(lang, "start_warmup_warning", link=link),
                 kb.kb_confirm_warmup(lang))
    await cb.answer()

@router.callback_query(F.data == "st_go_confirm")
async def on_go_confirm(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    if not data.get("account_idx"):
        await cb.answer()
        return
    await render(
        bot, uid,
        "🔥 <b>Прогревать ли аккаунт во время сессии?</b>\n\n"
        "Параллельно с основной торговлей бот будет открывать-закрывать "
        "небольшие позиции на BTC/ETH. Это снижает риск получить нулевую "
        "комиссию за рост профита.",
        kb.kb_ask_account_warmup(lang),
    )
    await cb.answer()

@router.callback_query(F.data.in_({"st_warmup_yes", "st_warmup_no"}))
async def on_st_warmup_choice(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    warmup = (cb.data == "st_warmup_yes")
    await state.update_data(warmup_enabled=warmup)
    
    await _ask_session_delay(cb, bot, state)

async def _ask_session_delay(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    symbol = data.get("symbol") or ""

    recommended = 10
    max_allowed = 80
    if symbol:
        tok = await dao.get_token(symbol)
        if tok:
            tcfg = ((tok.get("default_config") or {}).get("trading") or {})
            # Верхняя граница задержки = «макс задержка» из конфига токена
            # (жёсткий потолок). Если не задана (0) — стандартные 80 сек.
            try:
                md = int(tcfg.get("max_delay_sec") or 0)
                if md > 0:
                    max_allowed = md
            except (TypeError, ValueError):
                pass
            try:
                rec = int(tcfg.get("cooldown_after_stop_sec") or 10)
                if 1 <= rec <= max_allowed:
                    recommended = rec
            except (TypeError, ValueError):
                pass
    if recommended > max_allowed:
        recommended = max_allowed
    await state.update_data(delay_recommended=recommended, delay_max=max_allowed)
    await state.set_state(STFSM.session_delay)
    await render(
        bot, uid,
        "⏱ <b>Задержка между сделками</b>\n\n"
        f"Рекомендуем <b>{recommended} сек</b> — безопасное значение, при "
        "котором MEXC не выдаёт rate-limit.\n\n"
        f"Допустимо <b>1..{max_allowed}</b> секунд. Меньше — быстрее темп, но выше "
        "шанс поймать rate-limit (сессия встанет на паузу).\n\n"
        f"Нажмите «Рекомендуемое» или введите своё число от 1 до {max_allowed}:",
        kb.kb_ask_session_delay(lang, recommended),
    )
    await cb.answer()

@router.callback_query(F.data == "st_delay_default")
async def on_st_delay_default(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    data = await state.get_data()
    rec = int(data.get("delay_recommended") or 10)
    await state.update_data(cooldown_after_stop_sec=rec)
    await _go_finalize(cb, bot, state)

@router.message(STFSM.session_delay)
async def on_st_delay_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    raw = (msg.text or "").strip()
    await _delete_user_message(msg)
    data = await state.get_data()
    mx = int(data.get("delay_max") or 80)
    try:
        val = int(raw)
    except ValueError:
        rec = int(data.get("delay_recommended") or 10)
        await render(bot, uid,
                     f"❌ Это не число. Введите целое от 1 до {mx}, либо "
                     "нажмите «Рекомендуемое».",
                     kb.kb_ask_session_delay(lang, rec))
        return
    if not (1 <= val <= mx):
        rec = int(data.get("delay_recommended") or 10)
        await render(bot, uid,
                     f"❌ Допустимо только 1..{mx}.",
                     kb.kb_ask_session_delay(lang, rec))
        return
    await state.update_data(cooldown_after_stop_sec=val)

    await _go_finalize_msg(msg, bot, state)

async def _go_finalize_msg(msg: Message, bot: Bot, state: FSMContext) -> None:

    class _Shim:
        from_user = msg.from_user
        async def answer(self, *a, **kw): pass
    await _go_finalize(_Shim(), bot, state)  

_PRECHECK_REASON_RU: dict[str, str] = {
    "fee": "💸 ненулевая комиссия (taker/maker > 0)",
    "risk": "🚫 риск-флаг (аккаунт помечен risk)",
    "leverage": "📈 плечо недоступно",
    "rate_limit": "⏱ rate-limit MEXC",
    "pos_freq": "⏱ лимит частоты открытия (POS-FREQ)",
    "no_balance": "💰 недостаточно средств",
    "token": "🪙 проблема с токеном",
    "token_expired": "🔑 токен просрочен (нужна замена)",
}

async def _send_btc_leverage_log(bot: Bot, uid: int, acc: dict,
                                 requested_lev: int, parsed_limit: int,
                                 probe: dict) -> None:
    """Диагностика в админ-чат, когда биржа ограничивает плечо BTC-сессии:
    что именно вернула MEXC и почему выставляется такое плечо. Помогает ловить
    случаи «снижено до 1x» (обычно кривой парс лимита из текста ответа)."""
    chat_id = int(settings.check_log_chat_id or settings.approval_chat_id or 0)
    if not chat_id:
        return
    try:
        raw_msg = (probe.get("message") or "").strip() or "—"
        reason = str(probe.get("reason") or "—")
        limit_str = f"{parsed_limit}x" if parsed_limit > 0 else "не распознан"
        will_clamp = 0 < parsed_limit < requested_lev
        tail = (f"Сессия запустится на <b>{limit_str}</b> (как вернула биржа)."
                if will_clamp else
                "Плечо не понижается (лимит не распознан или ≥ запрошенного).")
        text = (
            "⚠️ <b>BTC: биржа ограничила плечо</b>\n"
            f"Аккаунт: <b>{html.escape(str(acc.get('name') or ''))}</b> (id {uid})\n"
            f"Запрошено из конфига: <b>{requested_lev}x</b>\n"
            f"Причина MEXC: <code>{html.escape(reason)}</code>\n"
            f"Распознанный лимит: <b>{limit_str}</b>\n"
            f"Ответ биржи: <code>{html.escape(raw_msg)}</code>\n\n"
            f"{tail}"
        )
        await bot.send_message(chat_id, text)
    except Exception:
        pass

async def _send_precheck_log(bot: Bot, user: dict | None, uid: int,
                             acc: dict, data: dict, trade_kind: str,
                             freeze: float, probe: dict) -> None:
    chat_id = int(settings.check_log_chat_id or settings.approval_chat_id or 0)
    if not chat_id:
        return
    try:
        uname = (user or {}).get("username") or ""
        user_label = f"@{uname} (id {uid})" if uname else f"id {uid}"
        bal = float(data.get("balance") or 0)
        symbol = str(data.get("symbol") or "")
        lev = int(data.get("leverage") or 0)
        is_btc = (trade_kind == "btc")
        head_parts = [
            f"Пользователь: {html.escape(user_label)}",
            f"Аккаунт: <b>{html.escape(acc['name'])}</b> · ${bal:.2f}",
            f"Токен: <b>{html.escape(symbol)}</b> · плечо <b>{lev}x</b>",
        ]
        if is_btc:
            head_parts.append("Режим: <b>open-ended Биткоин</b>")

            fi = probe.get("fee_info") or {}
            if fi.get("ok"):
                rt = float(fi.get("real_taker") or 0) * 100
                rm = float(fi.get("real_maker") or 0) * 100
                head_parts.append(
                    f"Ставки: taker <b>{rt:g}%</b> · maker <b>{rm:g}%</b>"
                )
                max_d = float(fi.get("max_deal_amount") or 0)
                if max_d > 0:
                    deal = float(fi.get("deal_amount") or 0)
                    remaining = float(fi.get("remaining") or 0)
                    head_parts.append(
                        f"0%-промо: наторговано <b>${deal:,.0f}</b> / "
                        f"${max_d:,.0f} (осталось <b>${remaining:,.0f}</b>)"
                    )
                end_ts = int(fi.get("end_ts") or 0)
                if end_ts > 0:
                    import datetime as _dt
                    try:
                        dt = _dt.datetime.utcfromtimestamp(end_ts / 1000)
                        head_parts.append(
                            f"Промо до: <b>{dt:%Y-%m-%d %H:%M UTC}</b>"
                        )
                    except Exception:
                        pass
        else:
            ttype = data.get("target_type") or "balance"
            if ttype == "trades":
                target_label = f"{int(data.get('trades_target') or 0)} сделок"
            else:
                target_label = f"${float(data.get('target') or 0):.2f}"
            head_parts.append(
                f"Тип: {html.escape(trade_kind)} · цель: <b>{target_label}</b>"
            )
        head = "\n".join(head_parts)
        if probe.get("ok"):
            tail = ("→ Заявка ушла на апрув админу" if is_btc
                    else f"Заморожено: <b>${freeze:.2f}</b>\n→ Уходит в очередь")
            text = (
                "✅ <b>Проверка аккаунта пройдена</b>\n"
                f"{head}\n"
                f"{tail}"
            )
        else:
            reason = str(probe.get("reason") or "")
            reason_ru = _PRECHECK_REASON_RU.get(reason, f"⚠️ другая ошибка ({reason or '—'})")
            extra = ""
            if reason == "no_balance":
                need = float(probe.get("required") or 0)
                extra = f"\nТребуется: <b>${need:.2f}</b>"
            api_msg = (probe.get("message") or "").strip()
            api_line = ""
            if api_msg:
                api_line = f"\nОтвет MEXC: <code>{html.escape(api_msg)}</code>"
            text = (
                "❌ <b>Проверка аккаунта не пройдена</b>\n"
                f"{head}\n"
                f"Причина: {reason_ru}{extra}{api_line}"
            )
        await bot.send_message(chat_id, text)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("precheck log send failed: %s", exc)

async def _go_finalize(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    data = await state.get_data()
    if not data.get("account_idx"):
        
        await cb.answer()
        return
    acc = await dao.get_account(uid, int(data["account_idx"]))
    if not acc or acc.get("status") in ("risk", "blocked"):
        await cb.answer()
        return

    if await dao.has_active_session_for_token(uid, acc["idx"], data["symbol"]):
        await render(bot, uid,
                     t(lang, "start_token_race",
                       symbol=html.escape(data["symbol"])),
                     kb.kb_back(lang))
        await cb.answer()
        return

    freeze = float(data.get("freeze") or 0)
    free = float((user or {}).get("deposit_free") or 0)
    if free < freeze:
        await render(bot, uid, t(lang, "start_insufficient_deposit",
                                 need=f"{freeze:.2f}", have=f"{free:.2f}"),
                     kb.kb_back(lang))
        await cb.answer()
        return

    await render(bot, uid, t(lang, "start_probe_running"), kb.kb_back(lang))
    await cb.answer()

    trade_kind = (data.get("trade_kind") or "alt")
    test_delay = await dao.get_btc_test_order_delay_sec()
    probe = await mexc.preflight(acc["web_cookie"], data["symbol"], int(data["leverage"]))

    # Лимит частоты открытия (POS-FREQ) на проверке — не валим проверку: говорим
    # юзеру про лимит, ждём 60с и повторяем запрос (несколько попыток). Лимит
    # обычно отпускает сам.
    pf_attempt = 0
    while (not probe["ok"] and probe.get("reason") == "pos_freq"
           and pf_attempt < POS_FREQ_CHECK_RETRIES):
        pf_attempt += 1
        await render(bot, uid,
                     t(lang, "start_probe_pos_freq_retry",
                       wait=POS_FREQ_CHECK_WAIT_SEC, n=pf_attempt,
                       total=POS_FREQ_CHECK_RETRIES),
                     kb.kb_back(lang))
        await asyncio.sleep(POS_FREQ_CHECK_WAIT_SEC)
        probe = await mexc.preflight(acc["web_cookie"], data["symbol"],
                                     int(data["leverage"]))

    if test_delay:
        await asyncio.sleep(test_delay)

    await _send_precheck_log(bot, user, uid, acc, data, trade_kind, freeze, probe)

    if not probe["ok"]:
        reason = probe["reason"]
        api_msg = (probe.get("message") or "").strip()
        if reason == "risk":
            await dao.update_account(uid, acc["idx"], status="risk")
            await render(bot, uid, t(lang, "start_probe_fail_risk",
                                     name=html.escape(acc["name"])),
                         kb.kb_back(lang))
        elif reason == "fee":
            await render(bot, uid, t(lang, "start_probe_fail_fee",
                                     symbol=data["symbol"]),
                         kb.kb_back(lang))
        elif reason == "rate_limit":
            await render(bot, uid, t(lang, "start_probe_fail_rate_limit",
                                     symbol=data["symbol"]),
                         kb.kb_back(lang))
        elif reason == "pos_freq":
            await render(bot, uid, t(lang, "start_probe_fail_pos_freq",
                                     symbol=data["symbol"]),
                         kb.kb_back(lang))
        elif reason == "leverage":
            limit = int(probe.get("limit") or 0)
            if limit > 0:
                await render(bot, uid, t(lang, "start_probe_fail_leverage",
                                         lev=int(data["leverage"]),
                                         symbol=data["symbol"], limit=limit),
                             kb.kb_back(lang))
            else:
                await render(bot, uid, t(lang, "start_probe_fail_leverage_nolimit",
                                         lev=int(data["leverage"]),
                                         symbol=data["symbol"]),
                             kb.kb_back(lang))
        elif reason == "leverage_region":
            limit = int(probe.get("limit") or 0)
            limit_str = f"{limit}x" if limit else "—"
            await render(bot, uid, t(lang, "start_probe_fail_leverage_region",
                                     limit=limit_str, lev=int(data["leverage"]),
                                     symbol=data["symbol"]),
                         kb.kb_back(lang))
        elif reason == "no_balance":
            need = float(probe.get("required") or 0)
            have = await mexc.get_balance(acc["web_cookie"])
            have_str = f"{have:.2f}" if have >= 0 else "0.00"
            await render(bot, uid, t(lang, "start_insufficient_balance",
                                     have=have_str, need=f"{need:.2f}"),
                         kb.kb_back(lang))
        elif reason == "token_expired":
            
            try:
                await dao.set_account_check_status(uid, acc["idx"], "token_expired")
            except Exception:
                pass
            await render(bot, uid, t(lang, "start_probe_fail_token_expired",
                                     name=html.escape(acc["name"])),
                         kb.kb_back(lang))
        else:
            await render(bot, uid, t(lang, "start_probe_fail_other",
                                     message=html.escape(api_msg or "—")),
                         kb.kb_back(lang))
        await state.clear()
        return

    await dao.adjust_deposit(uid, free_delta=-freeze, frozen_delta=+freeze)

    bal = float(data["balance"])
    ttype = data.get("target_type") or "balance"
    session_fields: dict = {
        "user_id": uid,
        "account_idx": acc["idx"],
        "account_name": acc["name"],
        "web_cookie": acc["web_cookie"],
        "symbol_mexc": data["symbol"],
        "leverage": int(data["leverage"]),
        "start_balance": bal,
        "current_balance": bal,
        "freeze_amount": freeze,
        "target_type": ttype,
        "kind": trade_kind,

        "warmup_enabled": bool(data.get("warmup_enabled", True)),

        "cooldown_after_stop_sec": int(data.get("cooldown_after_stop_sec") or 10),
    }
    if ttype == "trades":
        n = int(data.get("trades_target") or 0)

        session_fields.update({
            "target_balance": 1e12,
            "target_profit": 0.0,
            "target_trades": n,
        })
    else:
        target = float(data["target"])
        session_fields.update({
            "target_balance": target,

            "target_profit": max(0.0, target - bal),
        })
    session_doc = await dao.create_session(session_fields)
    _ = session_doc  

    await state.clear()
    await render(bot, uid, t(lang, "start_queued"), kb.kb_back(lang))
