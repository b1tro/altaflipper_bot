import asyncio
import html
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..config import settings
from ..db import dao
from ..i18n import t
from .. import keyboards as kb
from ..services import mexc
from ..services.config_builder import session_avg_delay
from ..services.payments import compose_exact
from ..ui import render, render_with_photo

router = Router()

@router.callback_query(F.data == "dismiss")
async def on_dismiss(cb: CallbackQuery, bot: Bot) -> None:
                                                    
    try:
        await bot.delete_message(cb.message.chat.id, cb.message.message_id)
    except Exception:
        pass
    await cb.answer()

class FSM(StatesGroup):
    awaiting_token_new = State()
    awaiting_token_name = State()
    awaiting_token_edit = State()
    awaiting_deposit_amount = State()
    awaiting_target = State()
    awaiting_leverage = State()
    awaiting_invite_code = State()
    awaiting_ref_wallet = State()
    awaiting_main_wallet = State()
    awaiting_coupon = State()
    awaiting_ref_notify_min = State()
    awaiting_ref_channel = State()
    awaiting_ref_warmup = State()

async def _is_admin(user_id: int) -> bool:
    return user_id in settings.admin_ids

async def _user_take_pct(user: Optional[dict]) -> float:
    if not user:
        return 0.0
    uid = int(user.get("user_id") or 0)
    has_referrer = bool(user.get("referrer_user_id"))
    our_pct, _user_pct, ref_pct = await dao.get_effective_split_for_trader(uid)
    return our_pct + (ref_pct if has_referrer else 0.0)

async def _delete_user_message(msg: Message) -> None:
    try:
        await msg.delete()
    except Exception:
        pass

async def _refresh_account_balance(uid: int, acc: dict) -> dict:
    try:
        bal = await mexc.get_balance(acc["web_cookie"])
    except Exception:
        bal = -1.0
    if bal >= 0:
        await dao.update_account(uid, acc["idx"], balance=bal)
        acc = {**acc, "balance": bal}
        if (acc.get("last_check_status") in (None, "unchecked", "token_expired")
                and acc.get("status") not in ("blocked", "risk")):
            try:
                await dao.set_account_check_status(uid, acc["idx"], "ok")
                acc = {**acc, "last_check_status": "ok"}
            except Exception:
                pass
    else:
        try:
            await dao.set_account_check_status(uid, acc["idx"], "token_expired")
            acc = {**acc, "last_check_status": "token_expired"}
        except Exception:
            pass
    return acc

async def _refresh_account_status(uid: int, acc: dict) -> dict:
    try:
        bal = await mexc.get_balance(acc["web_cookie"])
    except Exception:
        bal = -1.0
    
    if bal < 0:
        try:
            await dao.set_account_check_status(uid, acc["idx"], "token_expired")
        except Exception:
            pass
        return {**acc, "last_check_status": "token_expired"}

    await dao.update_account(uid, acc["idx"], balance=bal)
    acc = {**acc, "balance": bal}
    
    if acc.get("status") == "blocked":
        return acc

    symbol = "BTC_USDT"
    try:
        toks = await dao.list_tokens()
        enabled = [t for t in toks if t.get("enabled", True) and t.get("symbol_mexc")]
        if enabled:
            symbol = enabled[0]["symbol_mexc"]
    except Exception:
        pass

    try:
        probe = await mexc.preflight(acc["web_cookie"], symbol, 1)
        _test_delay = await dao.get_btc_test_order_delay_sec()
        if _test_delay:
            await asyncio.sleep(_test_delay)
    except Exception:
        return acc

    reason = probe.get("reason")
    if probe.get("ok") or reason == "no_balance":
        new_status = "ok"
    elif reason == "risk":
        new_status = "risk"
    elif reason == "fee":
        new_status = "no_fee"
    else:
        
        return acc

    try:
        await dao.set_account_check_status(uid, acc["idx"], new_status)
    except Exception:
        pass
    return {**acc, "last_check_status": new_status}

async def _render_main(bot: Bot, user_id: int) -> None:
    user = await dao.get_user(user_id)
    if not user:
        return
    lang = user.get("lang", "ru")

    channel = await dao.get_effective_channel_for_user(user_id)

    text = t(lang, "main_menu_header", channel=channel).strip() or "⁣"

    await render_with_photo(bot, user_id, "main_menu", text,
                             kb.kb_main(lang, await _is_admin(user_id)))

@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    await _delete_user_message(message)
    uid = message.from_user.id
    user = await dao.get_user(uid)

    arg = ""
    if message.text:
        parts = message.text.strip().split(maxsplit=1)
        if len(parts) > 1:
            arg = parts[1].strip()

    if not user and arg:
        await _try_register_with_code(bot, message, uid, arg, state)
        return

    if not user:
        await bot.send_message(uid, t("ru", "choose_language"),
                               reply_markup=kb.kb_languages())
        return

    if user["status"] == "pending":
        await bot.send_message(uid, t(user["lang"], "not_approved"))
        return
    if user["status"] == "declined":
        await bot.send_message(uid, t(user["lang"], "access_declined_user"))
        return
    await _render_main(bot, uid)

async def _log_new_user_to_approval(
    bot: Bot, *, uid: int, username: str, full_name: str, lang: str,
    entry: str, code: str = "", doc: Optional[dict] = None,
    bonus_amount: float = 0.0,
) -> None:
    if not settings.approval_chat_id:
        return
    try:
        nick = username or ""
        user_label = f"@{nick} ({uid})" if nick else str(uid)
        entry_label = {
            "no_code": "без кода",
            "link":    "/start &lt;code&gt;",
            "manual":  "ручной ввод кода",
        }.get(entry, entry)

        kind = (doc or {}).get("kind") or "" if doc else ""
        if kind == "ref":
            owner_id = int((doc or {}).get("owner_user_id") or 0)
            rf = await dao.get_user(owner_id) if owner_id else None
            rf_nick = (rf or {}).get("username") or str(owner_id or "—")
            
            override = await dao.get_user_split_override(owner_id) if owner_id else None
            if override is not None:
                so, su, sr = override
                split_line = f"{so:g}% / {su:g}% / {sr:g}% (индивидуальное)"
            else:
                so, su, sr = await dao.get_default_split()
                split_line = f"{so:g}% / {su:g}% / {sr:g}% (глобальное)"
            header = "✅ Новый юзер по реф-ссылке"
            tail = (
                f"\n\nРеферер: @{html.escape(rf_nick)} ({owner_id or '—'})"
                f"\nРазделение профита (наш / юзер / реф): {split_line}"
            )
            if bonus_amount > 0:
                tail += f"\nБонус новому юзеру: ${bonus_amount:.2f}"
        elif kind == "bonus":
            header = "✅ Новый юзер по бонус-ссылке"
            tail = ""
            if bonus_amount > 0:
                tail = f"\n\nБонус новому юзеру: ${bonus_amount:.2f}"
        elif kind:
            header = "✅ Новый юзер по админ-коду"
            tail = ""
        else:
            header = "✅ Новый юзер (обычный)"
            tail = "\n\nРеферер: —"

        code_line = (f"\nКод: <code>{html.escape(code)}</code>"
                     if code else "")
        await bot.send_message(
            settings.approval_chat_id,
            f"{header}\n\n"
            f"Юзер: {html.escape(user_label)}\n"
            f"Имя: {html.escape(full_name or '')}\n"
            f"Язык: {lang}\n"
            f"Тип входа: {entry_label}"
            f"{code_line}"
            f"{tail}",
        )
    except Exception:
        pass

async def _try_register_with_code(bot: Bot, msg: Message, uid: int,
                                  code: str, state: FSMContext) -> None:
    lang = "ru"
    doc = await dao.get_invite_code(code)
    if doc and doc.get("kind") == "coupon":
        await bot.send_message(uid, t(lang, "choose_language"),
                               reply_markup=kb.kb_languages())
        return
    ok, reason, doc = await dao.consume_invite_code(code, uid)
    if not ok:
        await bot.send_message(uid, t(lang, "choose_language"),
                               reply_markup=kb.kb_languages())
        return

    referrer = doc.get("owner_user_id") if doc.get("kind") == "ref" else None
    await dao.create_user_with_code(
        uid, msg.from_user.username or "", msg.from_user.full_name or "",
        lang, referrer, code,
    )

    bonus_amount = 0.0
    kind = doc.get("kind") or ""

    if kind in ("bonus", "ref"):
        bonus_amount = float(doc.get("bonus_amount") or 0)
        if bonus_amount > 0:
            await dao.credit_bonus(uid, bonus_amount)

            if referrer:
                await dao.incr_influencer_stats(int(referrer),
                                                bonus_delta=bonus_amount)

    await _log_new_user_to_approval(
        bot,
        uid=uid,
        username=msg.from_user.username or "",
        full_name=msg.from_user.full_name or "",
        lang=lang,
        entry="link",
        code=code,
        doc=doc,
        bonus_amount=bonus_amount,
    )

    if bonus_amount > 0:
        await bot.send_message(
            uid,
            f"🎁 Вам начислен бонус ${bonus_amount:.2f} на торговый баланс!",
            reply_markup=kb.kb_dismiss(),
        )
    else:
        await bot.send_message(uid, t(lang, "invite_code_ok_admin"),
                               reply_markup=kb.kb_dismiss())

    try:
        from ..services import sheets
        await sheets.upsert_user_row(uid)

        if referrer:
            await sheets.upsert_influencer_row(int(referrer))
    except Exception:
        pass

    await _render_main(bot, uid)

@router.callback_query(F.data.startswith("lang:"))
async def on_lang(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    lang = cb.data.split(":", 1)[1]
    if lang not in ("ru", "uk", "en"):
        await cb.answer()
        return
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        if await dao.get_open_registration():
            await dao.create_user_with_code(
                uid, cb.from_user.username or "",
                cb.from_user.full_name or "", lang, None, "",
            )
            try:
                from ..services import sheets
                await sheets.upsert_user_row(uid)
            except Exception:
                pass
            
            await _log_new_user_to_approval(
                bot,
                uid=uid,
                username=cb.from_user.username or "",
                full_name=cb.from_user.full_name or "",
                lang=lang,
                entry="no_code",
            )
            await cb.answer(t(lang, "language_set"), show_alert=False)
            await _render_main(bot, uid)
            return
        await state.set_state(FSM.awaiting_invite_code)
        await state.update_data(pending_lang=lang)
        await render(bot, uid, t(lang, "ask_invite_code"), kb.kb_back_to_language(lang))
        await cb.answer()
        return

    await dao.set_user_lang(uid, lang)
    try:
        await cb.answer(t(lang, "language_set"), show_alert=False)
    except Exception:
        pass
    await _render_main(bot, uid)

@router.message(FSM.awaiting_invite_code)
async def on_invite_code(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    code = (msg.text or "").strip()
    await _delete_user_message(msg)
    data = await state.get_data()
    lang = data.get("pending_lang") or "ru"

    existing = await dao.get_user(uid)
    if existing:
        await state.clear()
        await _render_main(bot, uid)
        return

    if not code:
        await render(bot, uid, t(lang, "invite_code_invalid"), kb.kb_back_to_language(lang))
        return

    ok, reason, doc = await dao.consume_invite_code(code, uid)
    if not ok:
        if reason == "exhausted":
            key = "invite_code_exhausted"
        elif reason == "disabled":
            key = "invite_code_disabled"
        elif reason == "self":
            key = "invite_code_self"
        else:
            key = "invite_code_not_found"
        await render(bot, uid, t(lang, key), kb.kb_back_to_language(lang))
        return

    referrer = doc.get("owner_user_id") if doc.get("kind") == "ref" else None
    await dao.create_user_with_code(
        uid, msg.from_user.username or "", msg.from_user.full_name or "",
        lang, referrer, code,
    )
    bonus_amount = 0.0
    kind = doc.get("kind") or ""
    if kind in ("bonus", "ref"):
        bonus_amount = float(doc.get("bonus_amount") or 0)
        if bonus_amount > 0:
            await dao.credit_bonus(uid, bonus_amount)

            if referrer:
                await dao.incr_influencer_stats(int(referrer),
                                                bonus_delta=bonus_amount)
    await state.clear()
    try:
        from ..services import sheets
        await sheets.upsert_user_row(uid)
        if referrer:
            await sheets.upsert_influencer_row(int(referrer))
    except Exception:
        pass

    await _log_new_user_to_approval(
        bot,
        uid=uid,
        username=msg.from_user.username or "",
        full_name=msg.from_user.full_name or "",
        lang=lang,
        entry="manual",
        code=code,
        doc=doc,
        bonus_amount=bonus_amount,
    )

    if bonus_amount > 0:
        await bot.send_message(
            uid,
            f"🎁 Вам начислен бонус ${bonus_amount:.2f} на торговый баланс!",
            reply_markup=kb.kb_dismiss(),
        )
        await render(bot, uid, t(lang, "invite_code_ok_admin"),
                     kb.kb_continue_to_main(lang))
    elif referrer:
        ref_user = await dao.get_user(referrer)
        nick = (ref_user or {}).get("username") or str(referrer)
        await render(bot, uid, t(lang, "invite_code_ok_ref", nick=html.escape(nick)),
                     kb.kb_continue_to_main(lang))
    else:
        await render(bot, uid, t(lang, "invite_code_ok_admin"),
                     kb.kb_continue_to_main(lang))

@router.callback_query(F.data == "back_to_language")
async def on_back_to_language(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    await render(bot, cb.from_user.id, t("ru", "choose_language"), kb.kb_languages())
    await cb.answer()

@router.callback_query(F.data == "continue_to_main")
async def on_continue_to_main(cb: CallbackQuery, bot: Bot) -> None:
    await _render_main(bot, cb.from_user.id)
    await cb.answer()

@router.callback_query(F.data == "language")
async def on_language(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await render(bot, cb.from_user.id, t(lang, "choose_language"), kb.kb_languages())
    await cb.answer()

@router.callback_query(F.data.startswith("approve:"))
async def on_approve(cb: CallbackQuery, bot: Bot) -> None:
    if cb.from_user.id not in settings.admin_ids:
        await cb.answer("forbidden", show_alert=True)
        return
    uid = int(cb.data.split(":", 1)[1])
    await dao.set_user_status(uid, "approved")
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
        await cb.message.reply(t(lang, "access_approved_admin"))
    except Exception:
        pass
                     
    await _render_main(bot, uid)
    await cb.answer()

@router.callback_query(F.data.startswith("decline:"))
async def on_decline(cb: CallbackQuery, bot: Bot) -> None:
    if cb.from_user.id not in settings.admin_ids:
        await cb.answer("forbidden", show_alert=True)
        return
    uid = int(cb.data.split(":", 1)[1])
    await dao.set_user_status(uid, "declined")
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
        await cb.message.reply(t(lang, "access_declined_admin"))
    except Exception:
        pass
    try:
        await bot.send_message(uid, t(lang, "access_declined_user"))
    except Exception:
        pass
    await cb.answer()

@router.callback_query(F.data == "back_main")
async def on_back(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    await _render_main(bot, cb.from_user.id)
    await cb.answer()

async def _profile_text(lang: str, uid: int, user: dict) -> str:
    accounts = await dao.list_accounts(uid)
    from .. import db as dbmod
    cur = dbmod.get_db().sessions.find({"user_id": uid})

    trades = 0
    pnl = 0.0
    today_pnl = 0.0

    trades_24h = 0
    pnl_24h = 0.0
    day_ago = time.time() - 86400
    ACTIVE_STATUSES = {"trading", "queued", "claiming"}
    BTC_ACTIVE_STATUSES = {"trading", "queued", "claiming", "sleeping"}
    active = 0          
    active_btc = 0      
    async for s in cur:
        is_btc = (s.get("kind") or "alt") == "btc"
        if is_btc:
            
            if s.get("status") in BTC_ACTIVE_STATUSES:
                active_btc += 1
            continue
        if s.get("status") in ACTIVE_STATUSES:
            active += 1
        sess_trades = int(s.get("trade_count_total") or 0)
        sess_pnl = float(s.get("pnl_accumulated") or 0) + float(s.get("last_pnl_total") or 0)
        trades += sess_trades
        pnl += sess_pnl

        finished_at = float(s.get("finished_at") or 0)
        is_active = (s.get("status") in ACTIVE_STATUSES)
        if finished_at >= day_ago or is_active:
            trades_24h += sess_trades
            pnl_24h += sess_pnl

        if float(s.get("finished_at") or s.get("created_at") or 0) >= day_ago:
            today_pnl += sess_pnl

    freeze_per_trade = await dao.get_freeze_per_trade_usd()
    volume = trades * freeze_per_trade * 50.0
    volume_24h = trades_24h * freeze_per_trade * 50.0
    limit_total = await dao.get_max_balance_target_delta()
    pnl_str = f"{'+' if pnl >= 0 else '-'}${abs(pnl):.2f}"
    pnl_24h_str = f"{'+' if pnl_24h >= 0 else '-'}${abs(pnl_24h):.2f}"

    deposit_free = float(user.get("deposit_free") or 0)
    deposit_frozen = float(user.get("deposit_frozen") or 0)
    deposit_total = deposit_free + deposit_frozen

    fee_pct = await _user_take_pct(user)
    fee_pct_note = ""

    ref_earned = float(user.get("ref_earned_total") or 0)
    ref_available = float(user.get("ref_available") or 0)

    base = t(lang, "profile_header",
             accounts_count=len(accounts),
             active_sessions=active,
             balance_total=f"{deposit_total:.2f}",
             balance_free=f"{deposit_free:.2f}",
             balance_frozen=f"{deposit_frozen:.2f}",
             fee_pct=f"{fee_pct:g}",
             fee_pct_note=fee_pct_note,
             trades_24h=trades_24h,
             pnl_24h=pnl_24h_str,
             volume_24h=f"{volume_24h:.0f}",
             trades=trades,
             pnl=pnl_str,
             volume=f"{volume:.0f}",
             limit_used=f"{max(0.0, today_pnl):.2f}",
             limit_total=f"{limit_total:.2f}",
             ref_earned=f"{ref_earned:.2f}",
             ref_available=f"{ref_available:.2f}")
    if active_btc > 0:
        base += "\n\n" + t(lang, "profile_btc_active", count=active_btc)
    return base

@router.callback_query(F.data == "coupon_activate")
async def on_coupon_activate(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(FSM.awaiting_coupon)
    await render(
        bot, uid,
        "🎟 Введите код купона (16 символов):",
        kb.kb_back_profile(lang),
    )
    await cb.answer()

@router.message(FSM.awaiting_coupon)
async def on_coupon_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    code = (msg.text or "").strip()
    await _delete_user_message(msg)
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    if not code:
        await render(bot, uid, "❌ Введите корректный код купона.",
                     kb.kb_back_profile(lang))
        return
    ok, reason, doc = await dao.redeem_coupon(code, uid)
    if not ok:
        text_map = {
            "not_found": "❌ Купон не найден.",
            "wrong_kind": "❌ Этот код не является купоном.",
            "disabled": "❌ Купон отключён.",
            "exhausted": "❌ Купон уже исчерпан.",
            "already_used": "❌ Вы уже активировали этот купон.",
        }
        await render(bot, uid, text_map.get(reason, "❌ Не удалось активировать."),
                     kb.kb_back_profile(lang))
        return
    amount = float((doc or {}).get("bonus_amount") or 0)
    if amount > 0:
        await dao.credit_bonus(uid, amount)
    await state.clear()
    try:
        from ..services import sheets
        await sheets.upsert_user_row(uid)
    except Exception:
        pass
    await bot.send_message(
        uid,
        f"🎁 Купон активирован! На баланс зачислено ${amount:.2f}",
        reply_markup=kb.kb_dismiss(),
    )

@router.callback_query(F.data == "profile")
async def on_profile(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    text = await _profile_text(lang, uid, user)
    is_admin = uid in settings.admin_ids
    wfa_enabled = await dao.get_withdraw_from_account_enabled()
    show_wfa = is_admin or wfa_enabled
    await render(bot, uid, text, kb.kb_profile(lang, show_withdraw_from_account=show_wfa))
    await cb.answer()

@router.callback_query(F.data == "how_it_works")
async def on_how_it_works(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    channel = await dao.get_effective_channel_for_user(cb.from_user.id)
    warmup_url = await dao.get_effective_warmup_url_for_user(cb.from_user.id)
    await render(bot, cb.from_user.id,
                 t(lang, "how_it_works_text",
                    channel=channel, warmup_url=warmup_url),
                 kb.kb_how_it_works(lang))
    await cb.answer()

def _withdrawable_main(user: dict) -> float:
    free = float((user or {}).get("deposit_free") or 0)
    bonus_locked = float((user or {}).get("bonus_outstanding") or 0)
    return max(0.0, free - bonus_locked)

@router.callback_query(F.data == "withdraw")
async def on_withdraw(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    main_avail = _withdrawable_main(user)
    ref_avail = float(user.get("ref_available") or 0)
    main_min = await dao.get_main_min_withdraw()
    ref_min = await dao.get_ref_min_withdraw()
    pending_main = await dao.list_pending_main_payouts_for_user(uid)
    pending_ref = await dao.list_pending_ref_payouts_for_user(uid)
    main_enabled = (not pending_main) and (main_avail >= main_min)
    ref_enabled = (not pending_ref) and (ref_avail >= ref_min)
    text = t(lang, "withdraw_choose",
             main_avail=f"{main_avail:.2f}", main_min=f"{main_min:.2f}",
             ref_avail=f"{ref_avail:.2f}", ref_min=f"{ref_min:.2f}")
    if pending_main:
        amt = float(pending_main[0].get("amount") or 0)
        text += "\n\n" + t(lang, "withdraw_main_has_pending", amount=f"{amt:.2f}")
    if pending_ref:
        amt = float(pending_ref[0].get("amount") or 0)
        text += "\n\n" + t(lang, "ref_withdraw_has_pending", amount=f"{amt:.2f}")
    await render(bot, uid, text,
                 kb.kb_withdraw_choose(lang, main_avail, ref_avail,
                                        main_enabled, ref_enabled))
    await cb.answer()

@router.callback_query(F.data == "withdraw_main")
async def on_withdraw_main_start(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    available = _withdrawable_main(user)
    min_w = await dao.get_main_min_withdraw()
    if available < min_w:
        await render(bot, uid, t(lang, "withdraw_main_below_min",
                                  min=f"{min_w:.2f}", available=f"{available:.2f}"),
                     kb.kb_back_profile(lang))
        await cb.answer(); return
    pending = await dao.list_pending_main_payouts_for_user(uid)
    if pending:
        amt = float(pending[0].get("amount") or 0)
        await render(bot, uid, t(lang, "withdraw_main_has_pending", amount=f"{amt:.2f}"),
                     kb.kb_back_profile(lang))
        await cb.answer(); return
    await state.set_state(FSM.awaiting_main_wallet)
    await render(bot, uid, t(lang, "withdraw_main_ask_wallet",
                              available=f"{available:.2f}"),
                 kb.kb_back_profile(lang))
    await cb.answer()

@router.message(FSM.awaiting_main_wallet)
async def on_main_wallet(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    wallet = (msg.text or "").strip()
    await _delete_user_message(msg)
    if not (wallet.startswith("0x") and len(wallet) == 42):
        await render(bot, uid, t(lang, "withdraw_main_invalid_wallet"),
                     kb.kb_back_profile(lang))
        return
    available = _withdrawable_main(user)
    min_w = await dao.get_main_min_withdraw()
    if available < min_w:
        await state.clear()
        await render(bot, uid, t(lang, "withdraw_main_below_min",
                                  min=f"{min_w:.2f}", available=f"{available:.2f}"),
                     kb.kb_back_profile(lang))
        return
    await state.update_data(main_wallet=wallet, main_amount=available)
    await render(bot, uid, t(lang, "withdraw_main_confirm",
                              amount=f"{available:.2f}",
                              wallet=html.escape(wallet)),
                 kb.kb_withdraw_main_confirm(lang))

@router.callback_query(F.data == "withdraw_main_go")
async def on_withdraw_main_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    data = await state.get_data()
    wallet = data.get("main_wallet")
    if not wallet:
        await cb.answer(); return
    
    available = _withdrawable_main(user)
    min_w = await dao.get_main_min_withdraw()
    if available < min_w:
        await state.clear()
        await render(bot, uid, t(lang, "withdraw_main_below_min",
                                  min=f"{min_w:.2f}", available=f"{available:.2f}"),
                     kb.kb_back_profile(lang))
        await cb.answer(); return
    pending = await dao.list_pending_main_payouts_for_user(uid)
    if pending:
        await state.clear()
        amt = float(pending[0].get("amount") or 0)
        await render(bot, uid, t(lang, "withdraw_main_has_pending", amount=f"{amt:.2f}"),
                     kb.kb_back_profile(lang))
        await cb.answer(); return
    
    amount = available
    await dao.adjust_deposit(uid, free_delta=-amount, frozen_delta=amount)
    payout = await dao.create_main_payout(uid, amount, wallet)
    await state.clear()
    if settings.approval_chat_id:
        try:
            nick = (user or {}).get("username") or ""
            user_label = f"@{nick} ({uid})" if nick else str(uid)
            balance_after = float(user.get("deposit_free") or 0) - amount
            deposit_total = await dao.get_user_total_deposited(uid)
            withdrawn_all = await dao.total_main_withdrawn(uid)
            text_log = t(lang, "withdraw_main_admin_log",
                         user_label=html.escape(user_label),
                         amount=f"{amount:.2f}",
                         wallet=html.escape(wallet),
                         date=time.strftime('%Y-%m-%d %H:%M', time.localtime(payout['created_at'])),
                         deposit_total=f"{deposit_total:.2f}",
                         withdrawn_all=f"{withdrawn_all:.2f}",
                         balance_after=f"{max(0.0, balance_after):.2f}")
            sent = await bot.send_message(
                settings.approval_chat_id, text_log,
                reply_markup=kb.kb_main_payout_decision(str(payout["_id"])),
            )
            await dao.set_main_payout_log_msg(payout["_id"],
                                               sent.chat.id, sent.message_id)
        except Exception:
            pass
    await render(bot, uid, t(lang, "withdraw_main_created",
                              amount=f"{amount:.2f}", wallet=html.escape(wallet)),
                 kb.kb_back_profile(lang))
    await cb.answer()

@router.callback_query(F.data.startswith("main_pay_paid:"))
async def on_main_pay_paid(cb: CallbackQuery, bot: Bot) -> None:
    if cb.from_user.id not in settings.admin_ids:
        await cb.answer("forbidden", show_alert=True); return
    from bson import ObjectId
    pid = cb.data.split(":", 1)[1]
    try:
        oid = ObjectId(pid)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    upd = await dao.mark_main_payout(oid, "paid", cb.from_user.id)
    if not upd:
        await cb.answer("уже обработано", show_alert=True); return
    
    await dao.adjust_deposit(int(upd["user_id"]),
                              frozen_delta=-float(upd["amount"]))
    try:
        from ..services import sheets
        await sheets.upsert_user_row(int(upd["user_id"]))
    except Exception:
        pass
    admin = await dao.get_user(cb.from_user.id)
    admin_nick = (admin or {}).get("username") or str(cb.from_user.id)
    src_user = await dao.get_user(int(upd["user_id"]))
    nick = (src_user or {}).get("username") or ""
    user_label = f"@{nick} ({upd['user_id']})" if nick else str(upd["user_id"])
    new_text = (
        "💸 Вывод основного баланса · ✅ ВЫПЛАЧЕНО\n\n"
        f"Юзер: {html.escape(user_label)}\n"
        f"Сумма: ${float(upd['amount']):.2f}\n"
        f"Адрес: <code>{html.escape(upd.get('wallet',''))}</code>\n"
        f"Обработал: @{html.escape(admin_nick)} · "
        f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(upd['decided_at']))}"
    )
    try:
        await cb.message.edit_text(new_text)
    except Exception:
        pass
    lang_u = (src_user or {}).get("lang", "ru")
    try:
        await bot.send_message(int(upd["user_id"]),
                               t(lang_u, "withdraw_main_paid",
                                 amount=f"{float(upd['amount']):.2f}",
                                 wallet=html.escape(upd.get('wallet', ''))))
    except Exception:
        pass
    await cb.answer("Выплачено")

@router.callback_query(F.data.startswith("main_pay_decl:"))
async def on_main_pay_decline(cb: CallbackQuery, bot: Bot) -> None:
    if cb.from_user.id not in settings.admin_ids:
        await cb.answer("forbidden", show_alert=True); return
    from bson import ObjectId
    pid = cb.data.split(":", 1)[1]
    try:
        oid = ObjectId(pid)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    upd = await dao.mark_main_payout(oid, "declined", cb.from_user.id)
    if not upd:
        await cb.answer("уже обработано", show_alert=True); return
    
    amount = float(upd["amount"])
    await dao.adjust_deposit(int(upd["user_id"]),
                              free_delta=amount, frozen_delta=-amount)
    try:
        from ..services import sheets
        await sheets.upsert_user_row(int(upd["user_id"]))
    except Exception:
        pass
    admin = await dao.get_user(cb.from_user.id)
    admin_nick = (admin or {}).get("username") or str(cb.from_user.id)
    src_user = await dao.get_user(int(upd["user_id"]))
    nick = (src_user or {}).get("username") or ""
    user_label = f"@{nick} ({upd['user_id']})" if nick else str(upd["user_id"])
    new_text = (
        "💸 Вывод основного баланса · ❌ ОТКЛОНЕНА\n\n"
        f"Юзер: {html.escape(user_label)}\n"
        f"Сумма: ${amount:.2f}\n"
        f"Адрес: <code>{html.escape(upd.get('wallet',''))}</code>\n"
        f"Обработал: @{html.escape(admin_nick)} · "
        f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(upd['decided_at']))}"
    )
    try:
        await cb.message.edit_text(new_text)
    except Exception:
        pass
    lang_u = (src_user or {}).get("lang", "ru")
    try:
        await bot.send_message(int(upd["user_id"]),
                               t(lang_u, "withdraw_main_declined",
                                 amount=f"{amount:.2f}"))
    except Exception:
        pass
    await cb.answer("Отклонено")

_CHECK_BADGE = {
    "ok": "🟢 (Аккаунт в норме)",
    "no_fee": "🟠 (без комсы)",
    "token_expired": "⚫️ (Истек токен)",
    "risk": "🔴 (RISK CONTROL)",
    "unchecked": "⚪️ (не проверяли)",
}

def _check_badge(a: dict) -> str:
    status = a.get("last_check_status")
    if not status:
        if a.get("status") == "risk":
            return _CHECK_BADGE["risk"]
        if a.get("status") == "blocked":
            return _CHECK_BADGE["no_fee"]
        return _CHECK_BADGE["unchecked"]
    return _CHECK_BADGE.get(status, _CHECK_BADGE["unchecked"])

def _account_line(lang: str, a: dict, sessions: list[dict]) -> str:
    bal = f"{float(a.get('balance') or 0):.2f}"
    name = html.escape(a["name"])
    raw_status = a.get("status", "free")
    n = a["idx"]
    badge = _check_badge(a)
    if raw_status == "blocked":
        reason = a.get("blocked_reason") or ""
        suffix = f" ({html.escape(reason)})" if reason else ""
        return (f"#{n} <b>{name}</b> — ${bal} • {badge}"
                f" · {t(lang, 'account_line_blocked_inline')}{suffix}")
    if raw_status == "risk":
        return f"#{n} <b>{name}</b> — ${bal} • {badge}"
    my = [s for s in sessions if s.get("account_idx") == n]
    if not my:
        return f"#{n} <b>{name}</b> — ${bal} • {badge}"
    trading = [s for s in my if s.get("status") == "trading"]
    queued = [s for s in my if s.get("status") in ("queued", "claiming")]
    parts = []
    for s in trading:
        parts.append(t(lang, "acc_status_trading_token",
                       symbol=html.escape(s.get("symbol_mexc", ""))))
    for s in queued:
        parts.append(t(lang, "acc_status_queued_token",
                       symbol=html.escape(s.get("symbol_mexc", ""))))
    if trading:
        head = (f"#{n} <b>{name}</b> — ${bal} • {badge}"
                f" · {t(lang, 'account_line_trading_inline')}")
    else:
        head = (f"#{n} <b>{name}</b> — ${bal} • {badge}"
                f" · {t(lang, 'account_line_queued_inline')}")
    return head + "\n   " + " · ".join(parts)

async def _pnl_24h_by_account_token(uid: int) -> dict[int, dict[str, float]]:
    from .. import db as dbmod
    day_ago = time.time() - 86400
    active = {"trading", "queued", "claiming"}
    out: dict[int, dict[str, float]] = {}
    cur = dbmod.get_db().sessions.find({"user_id": uid})
    async for s in cur:
        if (s.get("kind") or "alt") == "btc":
            continue
        finished_at = float(s.get("finished_at") or 0)
        is_active = s.get("status") in active
        if not (finished_at >= day_ago or is_active):
            continue
        idx = int(s.get("account_idx") or 0)
        sym = str(s.get("symbol_mexc") or "?")
        pnl = (float(s.get("pnl_accumulated") or 0)
               + float(s.get("last_pnl_total") or 0))
        out.setdefault(idx, {})
        out[idx][sym] = out[idx].get(sym, 0.0) + pnl
    return out

def _fmt_pnl_24h_block(accs: list[dict],
                         by_acc: dict[int, dict[str, float]]) -> str:
    lines = []
    for a in accs:
        idx = int(a.get("idx") or 0)
        by_token = by_acc.get(idx)
        if not by_token:
            continue
        name = html.escape(a.get("name") or f"#{idx}")
        parts = []
        for sym, pnl in by_token.items():
            sign = "+" if pnl >= 0 else "-"
            parts.append(f"{html.escape(sym)} / {sign}${abs(pnl):.2f}")
        lines.append(f"{idx}. <b>{name}</b> - " + " - ".join(parts))
    if not lines:
        return ""
    return "\n\n💰 <b>Профит за 24 часа:</b>\n" + "\n".join(lines)

@router.callback_query(F.data == "accounts")
async def on_accounts(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    accs = await dao.list_accounts(uid)
    sessions = await dao.list_user_active_sessions(uid)
    if not accs:
        text = t(lang, "accounts_empty")
    else:
        text = t(lang, "accounts_header") + "\n\n" + "\n".join(
            _account_line(lang, a, sessions) for a in accs
        )
        by_acc = await _pnl_24h_by_account_token(uid)
        text += _fmt_pnl_24h_block(accs, by_acc)
    await render(bot, uid, text, kb.kb_accounts(lang, accs))
    await cb.answer()

async def _alert_duplicate_account_across_users(bot: Bot, current_uid: int,
                                                current_name: str,
                                                mexc_uid: str,
                                                action: str) -> None:
    try:
        others = await dao.find_accounts_by_uid_other_users(mexc_uid, current_uid)
        if not others:
            return
        cur_user = await dao.get_user(current_uid)
        cur_uname = (cur_user or {}).get("username") or ""
        cur_label = f"@{cur_uname} (id {current_uid})" if cur_uname else f"id {current_uid}"
        lines = [
            f"⚠️ <b>ДУБЛЬ MEXC-АККАУНТА</b> @{settings.support_username}",
            "",
            f"Сейчас {action}: {html.escape(cur_label)}",
            f"Аккаунт: <b>{html.escape(current_name)}</b>",
            f"MEXC uid: <code>{html.escape(str(mexc_uid))}</code>",
            "",
            f"Тот же MEXC-аккаунт уже у других ({len(others)}):",
        ]
        for a in others[:10]:
            other_uid = int(a.get("user_id") or 0)
            other_user = await dao.get_user(other_uid)
            other_uname = (other_user or {}).get("username") or ""
            other_label = f"@{other_uname} (id {other_uid})" if other_uname else f"id {other_uid}"
            lines.append(f"  • {html.escape(other_label)} · "
                          f"аккаунт <b>{html.escape(a.get('name') or '?')}</b>")
        if len(others) > 10:
            lines.append(f"  …и ещё {len(others) - 10}")
        text = "\n".join(lines)
        chat_id = int(getattr(settings, "check_log_chat_id", 0)
                       or getattr(settings, "approval_chat_id", 0)
                       or 0)
        if chat_id:
            try:
                await bot.send_message(chat_id, text)
                return
            except Exception:
                pass
        for admin_id in settings.admin_ids:
            try:
                await bot.send_message(admin_id, text)
            except Exception:
                continue
    except Exception:
        
        import logging
        logging.getLogger(__name__).exception("duplicate-account alert failed")

@router.callback_query(F.data == "acc_add")
async def on_acc_add(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(FSM.awaiting_token_new)
    await render(bot, cb.from_user.id, t(lang, "add_account_ask_token"), kb.kb_add_account(lang))
    await cb.answer()

@router.message(FSM.awaiting_token_new)
async def on_token_new(msg: Message, bot: Bot, state: FSMContext) -> None:
    token = (msg.text or "").strip()
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await _delete_user_message(msg)
    if not token.startswith("WEB"):
        await render(bot, msg.from_user.id, t(lang, "token_invalid_prefix"), kb.kb_add_account(lang))
        return

    # Identify the account by its stable MEXC uid (the WEB token rotates on
    # re-login, so the same account can arrive under a brand-new cookie). A
    # failed fetch means the session is dead — reject before asking for a name.
    mexc_uid = await mexc.get_account_uid(token)
    if not mexc_uid:
        await render(bot, msg.from_user.id, t(lang, "token_check_failed"), kb.kb_add_account(lang))
        return
    existing = await dao.list_accounts(msg.from_user.id)
    dup = next((a for a in existing
                if (a.get("mexc_uid") and a.get("mexc_uid") == mexc_uid)
                or (a.get("web_cookie") or "") == token), None)
    if dup:
        await render(bot, msg.from_user.id,
                     t(lang, "token_duplicate",
                       name=html.escape(dup.get("name") or f"#{dup.get('idx','?')}")),
                     kb.kb_add_account(lang))
        return
    await state.update_data(pending_token=token, pending_uid=mexc_uid)
    await state.set_state(FSM.awaiting_token_name)
    await render(bot, msg.from_user.id, t(lang, "ask_account_name"), kb.kb_add_account(lang))

@router.message(FSM.awaiting_token_name)
async def on_token_name(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    name = (msg.text or "").strip()[:40]
    await _delete_user_message(msg)
    if not name:
        return
    data = await state.get_data()
    token = data.get("pending_token")
    mexc_uid = data.get("pending_uid") or ""
    bal = await mexc.get_balance(token)
    if bal < 0:
        await state.set_state(FSM.awaiting_token_new)
        await render(bot, msg.from_user.id, t(lang, "token_check_failed"), kb.kb_add_account(lang))
        return
    await dao.add_account(msg.from_user.id, name, token, bal, mexc_uid=mexc_uid)
    await _alert_duplicate_account_across_users(bot, msg.from_user.id, name,
                                                mexc_uid, "добавил")
    try:
        from ..services import sheets
        await sheets.upsert_user_row(msg.from_user.id)
    except Exception:
        pass
    await state.clear()
    await render(bot, msg.from_user.id,
                 t(lang, "account_added", name=html.escape(name), balance=f"{bal:.2f}"),
                 kb.kb_back(lang))

@router.callback_query(F.data.startswith("acc_refresh:"))
async def on_acc_refresh(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    n = int(cb.data.split(":", 1)[1])
    acc = await dao.get_account(uid, n)
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    if not acc:
        await cb.answer()
        return
    acc = await _refresh_account_status(uid, acc)
    bal = float(acc.get("balance") or 0)
    badge = _CHECK_BADGE.get(acc.get("last_check_status"), _CHECK_BADGE["unchecked"])
    await cb.answer(
        t(lang, "account_refreshed", n=n, balance=f"{bal:.2f}") + f"\n{badge}",
        show_alert=False,
    )
    await on_accounts(cb, bot)

@router.callback_query(F.data.startswith("acc_edit:"))
async def on_acc_edit(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    n = int(cb.data.split(":", 1)[1])
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(FSM.awaiting_token_edit)
    await state.update_data(edit_idx=n)
    await render(bot, cb.from_user.id, t(lang, "account_edit_ask_token", n=n), kb.kb_add_account(lang))
    await cb.answer()

@router.message(FSM.awaiting_token_edit)
async def on_token_edit(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    token = (msg.text or "").strip()
    await _delete_user_message(msg)
    if not token.startswith("WEB"):
        await render(bot, msg.from_user.id, t(lang, "token_invalid_prefix"), kb.kb_add_account(lang))
        return
    
    data = await state.get_data()
    edit_idx = int(data.get("edit_idx") or 0)
    mexc_uid = await mexc.get_account_uid(token)
    if not mexc_uid:
        await render(bot, msg.from_user.id, t(lang, "token_check_failed"), kb.kb_add_account(lang))
        return
    existing = await dao.list_accounts(msg.from_user.id)
    dup = next((a for a in existing
                if int(a.get("idx", 0)) != edit_idx
                and ((a.get("mexc_uid") and a.get("mexc_uid") == mexc_uid)
                     or (a.get("web_cookie") or "") == token)), None)
    if dup:
        await render(bot, msg.from_user.id,
                     t(lang, "token_duplicate",
                       name=html.escape(dup.get("name") or f"#{dup.get('idx','?')}")),
                     kb.kb_add_account(lang))
        return
    bal = await mexc.get_balance(token)
    if bal < 0:
        await render(bot, msg.from_user.id, t(lang, "token_check_failed"), kb.kb_add_account(lang))
        return
    n = edit_idx
    await dao.update_account(msg.from_user.id, n, web_cookie=token,
                             mexc_uid=mexc_uid, balance=bal)

    cur_acc = await dao.get_account(msg.from_user.id, n)
    await _alert_duplicate_account_across_users(
        bot, msg.from_user.id,
        (cur_acc or {}).get("name") or f"#{n}",
        mexc_uid, "перепривязал",
    )
    await state.clear()
    await render(bot, msg.from_user.id,
                 t(lang, "account_refreshed", n=n, balance=f"{bal:.2f}"),
                 kb.kb_back(lang))

@router.callback_query(F.data.startswith("acc_del:"))
async def on_acc_del(cb: CallbackQuery, bot: Bot) -> None:
    n = int(cb.data.split(":", 1)[1])
    await dao.delete_account(cb.from_user.id, n)
    try:
        from ..services import sheets
        await sheets.upsert_user_row(cb.from_user.id)
    except Exception:
        pass
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await cb.answer(t(lang, "account_deleted", n=n), show_alert=False)
    await on_accounts(cb, bot)

def _progress_bar(current: float, start: float, target: float) -> str:
    if target <= start:
        pct = 100
    else:
        pct = int(round((current - start) / (target - start) * 100))
        pct = max(0, min(100, pct))
    full = pct // 10
    has_running = 1 if (pct % 10) != 0 and full < 10 else 0
    empty = 10 - full - has_running
    return "🟨" * full + ("🟥" if has_running else "") + "⬜" * empty

def _signed_usd(amount: float) -> str:
    sign = "+" if amount >= 0 else "-"
    return f"{sign}${abs(amount):.2f}"

def _session_duration(session: dict, now: float) -> str:
    # Длительность от ПЕРВОГО прокрута. first_started_at ставится один раз и
    # переживает сон/перезапуск (важно для BTC: сон убивает скрипт и заново
    # ставит started_at, иначе длительность обнулялась бы каждый цикл сна).
    first = session.get("first_started_at")
    if first:
        started = float(first)
    else:
        if session.get("status") in ("queued", "claiming"):
            return "00:00:00"
        started = float(session.get("started_at") or session.get("created_at") or now)
    dur_sec = max(0, int(now - started))
    h, rem = divmod(dur_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"

def _stop_price_for_user(user: dict, base_price: float) -> float:
    used = int(user.get("free_stops_used") or 0)
    granted = int(user.get("free_stops_granted") or 0)
    free_cap = dao.FREE_STOPS_DEFAULT + granted
    return 0.0 if used < free_cap else float(base_price)

@router.callback_query(F.data == "sessions")
async def on_sessions(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    sessions = await dao.list_user_active_sessions(uid)
    if not sessions:
        await render(bot, uid, t(lang, "sessions_empty"), kb.kb_back(lang))
        await cb.answer()
        return
    parts = [t(lang, "sessions_header"), ""]
    now = time.time()
    
    def _sort_key(s: dict):
        st = s.get("status") or ""
        order = 0 if st == "trading" else 1
        return (order, float(s.get("created_at") or 0))
    sessions = sorted(sessions, key=_sort_key)
    for s in sessions:
        start = float(s.get("start_balance") or 0)
        cur = float(s.get("current_balance") or start)
        ttype = s.get("target_type") or "balance"

        pnl_val = float(s.get("pnl_accumulated") or 0) + float(s.get("last_pnl_total") or 0)
        pnl = f"{'+' if pnl_val >= 0 else '−'}${abs(pnl_val):.2f}"
        
        if s.get("status") == "trading":
            parts.append(t(lang, "session_status_trading"))
        else:
            parts.append(t(lang, "session_status_queued"))
            pos, total = await dao.session_queue_position(s)
            parts.append(t(lang, "session_queue_position", pos=pos, total=total))
        if ttype == "trades":
            n_target = int(s.get("target_trades") or 0)
            n_done = int(s.get("trade_count_total") or 0)
            pct = max(0, min(100, int(round(n_done / n_target * 100)))) if n_target > 0 else 0
            bar_filled = max(0, min(10, pct // 10))
            bar = "▰" * bar_filled + "▱" * (10 - bar_filled)
            parts.append(
                f"<b>{html.escape(s.get('account_name', ''))}</b> · "
                f"{html.escape(s.get('symbol_mexc', ''))}\n"
                f"{bar}  {pct}%\n"
                f"{n_done}/{n_target} сделок  ({pnl})"
            )
        else:
            tgt = float(s.get("target_balance") or 0)
            
            target_profit = float(s.get("target_profit") or 0) or max(0.0, tgt - start)
            if target_profit > 0:
                pct = max(0, min(100, int(round(pnl_val / target_profit * 100))))
            else:
                pct = 0 if s.get("status") != "trading" else 100

            full = max(0, min(10, pct // 10))
            has_running = 1 if (pct % 10) != 0 and full < 10 else 0
            empty = 10 - full - has_running
            bar = "🟨" * full + ("🟥" if has_running else "") + "⬜" * empty
            parts.append(t(lang, "session_line",
                           name=html.escape(s.get("account_name", "")),
                           symbol=html.escape(s.get("symbol_mexc", "")),
                           bar=bar,
                           pct=pct,
                           pnl=pnl,
                           current=f"{cur:.2f}",
                           target=f"{tgt:.2f}"))
        parts.append(t(lang, "session_time_profit",
                       duration=_session_duration(s, now), pnl=pnl))
        parts.append("")
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    stop_price = await dao.get_stop_price()
    rows = []
    for s in sessions:
        price = _stop_price_for_user(user or {}, stop_price)
        label = f"🛑 Стоп — {s.get('account_name','')} {s.get('symbol_mexc','')} (${price:.0f})"
        rows.append([InlineKeyboardButton(
            text=label,
            callback_data=f"usr_stop_ask:{s['_id']}",
        )])
    rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="sessions")])
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="back_main")])
    await render(bot, uid, "\n".join(parts), InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()

@router.callback_query(F.data.startswith("usr_stop_ask:"))
async def on_user_stop_ask(cb: CallbackQuery, bot: Bot) -> None:
    from bson import ObjectId
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    sid_text = cb.data.split(":", 1)[1]
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or sess.get("user_id") != uid:
        await cb.answer(t(lang, "session_not_found"), show_alert=True); return
    if sess.get("status") not in ("queued", "trading"):
        await cb.answer(t(lang, "session_not_active"), show_alert=True); return

    base_price = await dao.get_stop_price()
    price = _stop_price_for_user(user or {}, base_price)

    text = t(lang, "stop_confirm",
             name=html.escape(sess.get("account_name", "")),
             symbol=html.escape(sess.get("symbol_mexc", "")),
             price=f"{price:.2f}")
    rows = [[
        InlineKeyboardButton(text=t(lang, "btn_confirm"),
                             callback_data=f"usr_stop_go:{sid}"),
        InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="sessions"),
    ]]
    await render(bot, uid, text, InlineKeyboardMarkup(inline_keyboard=rows))
    await cb.answer()

@router.callback_query(F.data.startswith("usr_stop_go:"))
async def on_user_stop_go(cb: CallbackQuery, bot: Bot) -> None:
    from bson import ObjectId
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    sid_text = cb.data.split(":", 1)[1]
    try:
        sid = ObjectId(sid_text)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    sess = await dao.get_session(sid)
    if not sess or sess.get("user_id") != uid:
        await cb.answer(t(lang, "session_not_found"), show_alert=True); return
    if sess.get("status") not in ("queued", "trading"):
        await cb.answer(t(lang, "session_not_active"), show_alert=True); return

    base_price = await dao.get_stop_price()
    price = _stop_price_for_user(user or {}, base_price)

    freeze = float(sess.get("freeze_amount") or 0)
    start = float(sess.get("start_balance") or 0)
    cur = float(sess.get("current_balance") or start)
    pct = await _user_take_pct(user)
    est_profit = max(0.0, cur - start)
    est_fee = min(est_profit * pct / 100.0, freeze)
    est_refund = freeze - est_fee
    free = float((user or {}).get("deposit_free") or 0)
    after = free + est_refund - price
    if after < 0:
        need = -after
        await cb.answer(t(lang, "stop_insufficient", need=f"{need:.2f}"), show_alert=True)
        return

    if sess.get("status") == "trading":
        if not await dao.try_lock_session_for_finalize(sid):
            await cb.answer(t(lang, "session_not_active"), show_alert=True)
            return

    if price > 0:
        await dao.adjust_deposit(uid, free_delta=-price)
    await dao.increment_free_stops_used(uid, 1)

    from ..services.scheduler import finish_session as sched_finish
    final_balance = float(sess.get("current_balance") or sess.get("start_balance") or 0)
    stop_meta = {
        "stop_requested_by_user_id": uid,
        "stop_requested_by_username": cb.from_user.username or "",
        "stop_requested_by_full_name": cb.from_user.full_name or "",
        "stop_requested_at": time.time(),
    }
    await dao.update_session(sid, **stop_meta)
    sess.update(stop_meta)
    await sched_finish(bot, sess, "stopped", final_balance, reason="stopped by user")

    await cb.answer(t(lang, "stop_done"), show_alert=False)
    await on_sessions(cb, bot)

@router.callback_query(F.data == "deposit")
async def on_deposit(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await state.set_state(FSM.awaiting_deposit_amount)
    await render(bot, cb.from_user.id, t(lang, "deposit_ask_amount"), kb.kb_back(lang))
    await cb.answer()

@router.message(FSM.awaiting_deposit_amount)
async def on_deposit_amount(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    raw = (msg.text or "").strip().replace(",", ".")
    await _delete_user_message(msg)
    try:
        amount = float(raw)
    except ValueError:
        await render(bot, msg.from_user.id, t(lang, "deposit_amount_invalid"), kb.kb_back(lang))
        return
    if amount < 1 or amount > 1_000_000:
        await render(bot, msg.from_user.id, t(lang, "deposit_amount_invalid"), kb.kb_back(lang))
        return

    amount = round(amount + 1e-9, 2)
    exact = compose_exact(amount)
    wallet = await dao.get_wallet()
    if not wallet:
        await render(bot, msg.from_user.id, "⚠️ wallet not configured", kb.kb_back(lang))
        return

    existing = await dao.get_user_pending_deposit(msg.from_user.id)
    if existing:
        await dao.mark_deposit_expired(existing["_id"])
    expires_at = time.time() + settings.session_payment_window_min * 60
    dep_doc = await dao.create_deposit(msg.from_user.id, amount, exact, wallet, expires_at)

    try:
        from ..services import sheets as _sheets
        sheet_row = await _sheets.append_deposit_row(
            msg.from_user.id, exact, tx_hash="", status="pending",
        )
        if sheet_row:
            await dao.set_deposit_sheet_row(dep_doc["_id"], sheet_row)
    except Exception:
        pass

    from ..services.payments import kick as _kick_payments
    _kick_payments()
    await state.clear()
    await render(
        bot, msg.from_user.id,
        t(lang, "deposit_invoice",
          amount=f"{exact:.6f}", wallet=wallet,
          minutes=settings.session_payment_window_min),
        kb.kb_back(lang),
    )

@router.callback_query(F.data == "notifications")
async def on_notif(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    enabled = bool((user or {}).get("notifications", True))
    fin_others = bool((user or {}).get("notify_finished_others", True))
    ref_notify = bool((user or {}).get("ref_notify", True))
    ref_notify_min = float((user or {}).get("ref_notify_min") or 0)
    status = t(lang, "notif_status_on" if enabled else "notif_status_off")
    if ref_notify:
        ref_line = "🟢 включены"
        if ref_notify_min > 0:
            ref_line += f" (от ${ref_notify_min:.2f})"
    else:
        ref_line = "🔴 выключены"
    text = (
        f"{status}\n\n{t(lang, 'notif_description')}\n\n"
        f"<b>Уведомления о чужих успехах:</b> "
        f"{'🟢 включены' if fin_others else '🔴 выключены'}\n"
        f"<i>Сообщения «Юзер X достиг цели» — рассылка по всем юзерам "
        f"бота (social proof).</i>\n\n"
        f"<b>Уведомления о реф-начислениях:</b> {ref_line}\n"
        f"<i>Сообщения «Вам начислено $X с рефералки». Можно отключить "
        f"или задать минимальную сумму уведомления.</i>"
    )
    await render(bot, cb.from_user.id, text,
                 kb.kb_notifications(lang, enabled, fin_others,
                                     ref_notify, ref_notify_min))
    await cb.answer()

@router.callback_query(F.data == "notif_toggle")
async def on_notif_toggle(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    enabled = not bool((user or {}).get("notifications", True))
    await dao.set_user_notifications(cb.from_user.id, enabled)
    await on_notif(cb, bot)

@router.callback_query(F.data == "mute_finished_others")
async def on_mute_finished_others(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    await dao.set_user_notify_finished_others(uid, False)
    try:
        await cb.answer("Окей, больше не пришлём. Включить обратно — в Профиле.",
                        show_alert=True)
    except Exception:
        pass
    try:
        await bot.delete_message(uid, cb.message.message_id)
    except Exception:
        pass

async def _reset_ui_after_alert(bot: Bot, cb: CallbackQuery) -> None:
    """Кнопки на всплывающем уведомлении (не главный UI). Прежде чем открыть
    экран стата/выбор токена, удаляем само уведомление и сбрасываем ui_msg_id —
    иначе render() отредактирует «где-то выше» старый главный UI, а юзер этого
    не увидит и решит, что кнопка не работает."""
    uid = cb.from_user.id
    try:
        await bot.delete_message(uid, cb.message.message_id)
    except Exception:
        pass
    from .. import db as dbmod
    try:
        await dbmod.get_db().users.update_one(
            {"user_id": uid}, {"$unset": {"ui_msg_id": ""}}
        )
    except Exception:
        pass

@router.callback_query(F.data == "hot_open_stats")
async def on_hot_open_stats(cb: CallbackQuery, bot: Bot) -> None:
    await _reset_ui_after_alert(bot, cb)
    await on_stats(cb, bot)

@router.callback_query(F.data == "hot_open_choose")
async def on_hot_open_choose(cb: CallbackQuery, bot: Bot,
                              state: FSMContext) -> None:
    await _reset_ui_after_alert(bot, cb)
    from .trading import on_start as _on_start
    await _on_start(cb, bot, state)

@router.callback_query(F.data == "mute_hot_token")
async def on_mute_hot_token(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    await dao.set_user_notify_hot_tokens(uid, False)
    try:
        await cb.answer(t(lang, "hot_token_muted"), show_alert=True)
    except Exception:
        pass
    try:
        await bot.delete_message(uid, cb.message.message_id)
    except Exception:
        pass

@router.callback_query(F.data == "notif_finished_others_toggle")
async def on_notif_finished_others_toggle(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    enabled = not bool((user or {}).get("notify_finished_others", True))
    await dao.set_user_notify_finished_others(cb.from_user.id, enabled)
    await on_notif(cb, bot)

@router.callback_query(F.data == "ref_notify_toggle")
async def on_ref_notify_toggle(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    enabled = not bool((user or {}).get("ref_notify", True))
    await dao.set_user_ref_notify(cb.from_user.id, enabled)
    await on_notif(cb, bot)

@router.callback_query(F.data == "ref_notify_min")
async def on_ref_notify_min(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    cur = float((user or {}).get("ref_notify_min") or 0)
    await state.set_state(FSM.awaiting_ref_notify_min)
    await render(
        bot, cb.from_user.id,
        f"💵 Минимальная сумма реф-уведомления: <b>${cur:.2f}</b>\n\n"
        "Отправьте новое число в USD — уведомления о реф-начислениях ниже этой "
        "суммы приходить не будут.\n"
        "Отправьте <code>0</code>, чтобы получать уведомления о любом начислении.",
        kb.kb_back(lang),
    )
    await cb.answer()

@router.message(FSM.awaiting_ref_notify_min)
async def on_ref_notify_min_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    user = await dao.get_user(msg.from_user.id)
    lang = (user or {}).get("lang", "ru")
    raw = (msg.text or "").strip().replace(",", ".")
    await _delete_user_message(msg)
    try:
        value = float(raw)
    except ValueError:
        await render(bot, msg.from_user.id, "❌ Неверная сумма. Отправьте число, например 0.5",
                     kb.kb_back(lang))
        return
    if value < 0:
        await render(bot, msg.from_user.id, "❌ Сумма не может быть отрицательной.",
                     kb.kb_back(lang))
        return
    await dao.set_user_ref_notify_min(msg.from_user.id, round(value, 2))
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Минимальная сумма реф-уведомления: ${value:.2f}",
                 kb.kb_back_profile(lang))

@router.callback_query(F.data == "instruction")
async def on_instruction(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    pct = await _user_take_pct(user)

    need = 500.0 * pct / 100.0
    await render(bot, cb.from_user.id,
                 t(lang, "instruction_text",
                    pct=f"{pct:g}", need=f"{need:.0f}"),
                 kb.kb_back(lang))
    await cb.answer()

@router.callback_query(F.data == "support")
async def on_support(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")
    await render(bot, cb.from_user.id,
                 t(lang, "support_text", username=settings.support_username),
                 kb.kb_back(lang))
    await cb.answer()

@router.callback_query(F.data == "stats")
async def on_stats(cb: CallbackQuery, bot: Bot) -> None:
    user = await dao.get_user(cb.from_user.id)
    lang = (user or {}).get("lang", "ru")

    now = time.time()
    blocks: list[str] = []

    # Источник ОДИН для верхнего и нижнего блоков — сессии Mongo, чтобы цифры
    # были согласованы. Раньше «Топ токены» брались из локальной SQLite-истории
    # сделок и расходились с нижним блоком (в SQLite нет уже завершившихся
    # токенов — например, LINK был лидером внизу, но отсутствовал вверху).
    active = await dao.list_sessions_by_status("trading")
    since = now - 86400
    from .. import db as dbmod
    cursor = dbmod.get_db().sessions.find({
        "status": {"$in": ["finished", "stopped", "risk", "blocked"]},
        "finished_at": {"$gte": since},
    })
    finished_24h = [s async for s in cursor]

    per_symbol_24h: dict[str, float] = {}
    count_24h: dict[str, int] = {}
    total_24h = 0.0
    for s in finished_24h + active:
        sym = s.get("symbol_mexc") or "?"
        p = float(s.get("pnl_accumulated") or 0) + float(s.get("last_pnl_total") or 0)
        per_symbol_24h[sym] = per_symbol_24h.get(sym, 0.0) + p
        count_24h[sym] = count_24h.get(sym, 0) + 1
        total_24h += p

    # ── Сводка по токенам за последний час (вверху) ──────────────────────────
    # Средняя за час по токену = суммарный PnL «нормальных» сессий (цель / ещё
    # торгует / стоп юзера/админа) ÷ число этих сессий. Берём готовый снапшот,
    # который фоновый цикл пересчитывает раз в 5 минут (тот же, что у авто-лимита),
    # чтобы значение не «плавало» на каждое открытие экрана.
    hour_summary = await dao.get_token_hour_summary()
    hour_ranked = sorted(hour_summary.items(), key=lambda kv: -kv[1]["avg"])
    # Макс. объём токена (position_max_usd из конфига) — отдельной строкой.
    _toks = await dao.list_tokens(enabled_only=False)
    max_map = {
        tk.get("symbol_mexc"): float(
            ((tk.get("default_config") or {}).get("trading") or {}).get("position_max_usd") or 0)
        for tk in _toks
    }
    blocks.append(t(lang, "stats_hour_header"))
    if hour_ranked:
        for sym, d in hour_ranked:
            blocks.append(t(lang, "stats_hour_row",
                            symbol=sym, amount=_signed_usd(d["avg"])))
            pmax = max_map.get(sym, 0.0)
            if pmax > 0:
                blocks.append(t(lang, "stats_hour_max_proj", vol=f"{pmax:g}"))
            else:
                blocks.append(t(lang, "stats_hour_max_unknown"))
    else:
        blocks.append(t(lang, "stats_hour_empty"))
    blocks.append("━━━━━━━━━━━━━━━━━━")
    blocks.append("")

    # ── Серверный блок (как было) ────────────────────────────────────────────
    servers = await dao.list_servers(enabled_only=True)
    servers.sort(key=lambda s: (s.get("created_at") or 0, s.get("host") or ""))
    sess_by_host = {s.get("server_host"): s for s in active if s.get("server_host")}

    blocks.append(t(lang, "stats_header"))
    blocks.append("")
    token_cache: dict[str, dict | None] = {}

    for i, srv in enumerate(servers, 1):
        sess = sess_by_host.get(srv.get("host"))
        blocks.append(t(lang, "stats_server_n", n=i))
        if not sess:
            blocks.append(t(lang, "stats_server_free"))
        else:
            symbol = sess.get("symbol_mexc") or "?"
            profit = float(sess.get("pnl_accumulated") or 0) + float(sess.get("last_pnl_total") or 0)
            # От ПЕРВОГО прокрута (first_started_at), а не started_at — иначе
            # uptime обнулялся бы после каждого ребута/рестарта скрипта.
            uptime = _session_duration(sess, now)
            ttype = sess.get("target_type") or "balance"
            n_trades = int(sess.get("trade_count_total") or 0)
            if ttype == "trades":
                n_target = int(sess.get("target_trades") or 0)
                pct = max(0, min(100, int(round(n_trades / n_target * 100)))) if n_target > 0 else 0
            else:
                start = float(sess.get("start_balance") or 0)
                tgt = float(sess.get("target_balance") or 0)
                target_profit = float(sess.get("target_profit") or 0) or max(0.0, tgt - start)
                pct = max(0, min(100, int(round(profit / target_profit * 100)))) if target_profit > 0 else 0
            full = max(0, min(10, pct // 10))
            has_running = 1 if (pct % 10) != 0 and full < 10 else 0
            empty = 10 - full - has_running
            bar = "🟨" * full + ("🟥" if has_running else "") + "⬜" * empty
            blocks.append(f"🟢 {symbol}")
            blocks.append(f"{bar}  {pct}%")
            blocks.append(t(lang, "stats_server_uptime",
                            profit=_signed_usd(profit), uptime=uptime,
                            n_trades=n_trades))
            if symbol not in token_cache:
                token_cache[symbol] = await dao.get_token(symbol) if symbol != "?" else None
            avg_delay = session_avg_delay(sess, token_cache.get(symbol))
            if avg_delay > 0:
                blocks.append(t(lang, "stats_server_delay", avg=f"{avg_delay:.0f}"))
        blocks.append("")

    # ── Блок «За последние 24 часа» (та же агрегация, что выше) ──────────────
    blocks.append("━━━━━━━━━━━━━━━━━━")
    blocks.append(t(lang, "stats_24h_header"))
    if per_symbol_24h:
        ranked = sorted(per_symbol_24h.items(), key=lambda x: -x[1])
        for sym, val in ranked:
            n = count_24h.get(sym, 0)
            blocks.append(t(lang, "stats_24h_row",
                            symbol=sym, amount=_signed_usd(val), n=n))
        blocks.append("")
        blocks.append(t(lang, "stats_24h_total", amount=_signed_usd(total_24h)))
        top_sym = ranked[0][0] if ranked[0][1] > 0 else None
        if top_sym:
            blocks.append(t(lang, "stats_24h_top", symbol=top_sym))
    else:
        blocks.append(t(lang, "stats_24h_empty"))

    text = "\n".join(blocks).rstrip()
    await render(bot, cb.from_user.id, text, kb.kb_stats(lang))
    await cb.answer()

@router.callback_query(F.data == "referrals")
async def on_referrals(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    
    code_doc = await dao.get_or_create_user_ref_code(uid)
    earned = float((user or {}).get("ref_earned_total") or 0)
    available = float((user or {}).get("ref_available") or 0)
    used = int(code_doc.get("uses") or 0)
    max_inv = int(code_doc.get("max_uses") or 0)
    pending = await dao.list_pending_ref_payouts_for_user(uid)
    has_pending = bool(pending)
    min_w = await dao.get_ref_min_withdraw()

    code_val = code_doc.get("code", "")
    try:
        me = await bot.get_me()
        bot_username = me.username or ""
    except Exception:
        bot_username = ""
    ref_link = (f"https://t.me/{bot_username}?start={code_val}"
                if bot_username else code_val)

    ref_bonus_val = await dao.get_ref_code_bonus(uid)
    ref_bonus_str = (f"${ref_bonus_val:.2f}" if ref_bonus_val > 0 else "—")

    text = t(lang, "ref_program",
             earned=f"{earned:.2f}",
             available=f"{available:.2f}",
             used=used, max_inv=max_inv,
             ref_bonus=ref_bonus_str,
             link=ref_link,
             code=code_val)

    # Процент, который пользователь получает с профита своих рефералов
    # (реф-доля его эффективного сплита — с учётом индивидуального оверрайда).
    _our, _usr, ref_pct = await dao.get_effective_split_for_referrer(uid)
    text += f"\n\n💰 Твой процент с рефералов: <b>{ref_pct:g}%</b>"

    own_channel = await dao.get_user_referral_channel(uid)
    own_warmup = await dao.get_user_warmup_url(uid)
    ch_line = own_channel or f"дефолт ({dao.DEFAULT_REFERRAL_CHANNEL})"
    wu_line = own_warmup or f"дефолт ({dao.DEFAULT_WARMUP_URL})"
    text += (f"\n\n📣 Канал для рефов: <code>{html.escape(ch_line)}</code>"
             f"\n🔥 Статья про прогрев: <code>{html.escape(wu_line)}</code>")
    if has_pending:
        amt = float(pending[0].get("amount") or 0)
        text += "\n\n" + t(lang, "ref_pending_note", amount=f"{amt:.2f}")
    can_withdraw = (not has_pending) and (available >= min_w)
    await render(bot, uid, text, kb.kb_referrals(lang, can_withdraw))
    await cb.answer()

def _kb_back_to_referrals(lang: str):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="referrals"),
    ]])

def _is_valid_channel(s: str) -> bool:
    s = (s or "").strip()
    return s.startswith("@") and len(s) >= 2 and " " not in s

def _is_valid_url(s: str) -> bool:
    s = (s or "").strip().lower()
    return s.startswith("http://") or s.startswith("https://") or s.startswith("t.me/") or s.startswith("@")

@router.callback_query(F.data == "ref_set_channel")
async def on_ref_set_channel(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_user_referral_channel(uid)
    cur_line = (cur if cur else
                f"— (используется дефолт {dao.DEFAULT_REFERRAL_CHANNEL})")
    await state.set_state(FSM.awaiting_ref_channel)
    await render(
        bot, uid,
        "📣 <b>Канал для твоих рефов</b>\n"
        f"Сейчас: <code>{html.escape(cur_line)}</code>\n"
        "Все, кого ты пригласишь по своей реф-ссылке, увидят твой канал.\n"
        "Отправь @username канала",
        _kb_back_to_referrals(lang),
    )
    await cb.answer()

@router.message(FSM.awaiting_ref_channel)
async def on_ref_channel_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    raw = (msg.text or "").strip()
    await _delete_user_message(msg)
    if raw == "-":
        await dao.set_user_referral_channel(uid, None)
        await state.clear()
        await render(bot, uid, "✅ Канал сброшен — рефы видят дефолт.",
                     _kb_back_to_referrals(lang))
        return
    if not _is_valid_channel(raw):
        await render(bot, uid,
                     "❌ Нужен @username. Пример: <code>@my_channel</code>.",
                     _kb_back_to_referrals(lang))
        return
    await dao.set_user_referral_channel(uid, raw)

    try:
        from ..services import sheets
        await sheets.upsert_influencer_row(uid)
    except Exception:
        pass
    await state.clear()
    await render(bot, uid,
                 f"✅ Канал сохранён: <code>{html.escape(raw)}</code>",
                 _kb_back_to_referrals(lang))

@router.callback_query(F.data == "ref_set_warmup")
async def on_ref_set_warmup(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    cur = await dao.get_user_warmup_url(uid)
    cur_line = (cur if cur else
                f"— (используется дефолт {dao.DEFAULT_WARMUP_URL})")
    await state.set_state(FSM.awaiting_ref_warmup)
    await render(
        bot, uid,
        "🔥 <b>Статья «как прогревать аккаунт»</b>\n"
        f"Сейчас: <code>{html.escape(cur_line)}</code>\n"
        "Твои рефералы будут видеть эту статью прогрева\n"
        "Отправь ссылку (http(s)://… или t.me/…) или <code>-</code> чтобы сбросить.",
        _kb_back_to_referrals(lang),
    )
    await cb.answer()

@router.message(FSM.awaiting_ref_warmup)
async def on_ref_warmup_input(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    raw = (msg.text or "").strip()
    await _delete_user_message(msg)
    if raw == "-":
        await dao.set_user_warmup_url(uid, None)
        await state.clear()
        await render(bot, uid, "✅ Ссылка сброшена — рефы видят дефолт.",
                     _kb_back_to_referrals(lang))
        return
    if not _is_valid_url(raw):
        await render(bot, uid,
                     "❌ Неверный формат. Пример: <code>https://teletype.in/.../warmup</code>.",
                     _kb_back_to_referrals(lang))
        return
    await dao.set_user_warmup_url(uid, raw)
    await state.clear()
    await render(bot, uid,
                 f"✅ Ссылка сохранена: <code>{html.escape(raw)}</code>",
                 _kb_back_to_referrals(lang))

@router.callback_query(F.data == "ref_invitees")
async def on_ref_invitees(cb: CallbackQuery, bot: Bot) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    stats = await dao.list_user_invitees_stats(uid)
    code_doc = await dao.get_or_create_user_ref_code(uid)
    used = int(code_doc.get("uses") or 0)
    max_inv = int(code_doc.get("max_uses") or 0)
    lines = [t(lang, "ref_invitees_header", used=used, max_inv=max_inv), ""]
    total = 0.0
    if not stats:
        lines.append(t(lang, "ref_invitees_empty"))
    else:
        for row in stats:
            u = await dao.get_user(row["source_user_id"])
            nick = (u or {}).get("username") or str(row["source_user_id"])
            lines.append(f"@{html.escape(nick)} — ${row['amount']:.2f} ({row['n']} сессий)")
            total += row["amount"]
        lines.append("")
        lines.append(t(lang, "ref_invitees_total", total=f"{total:.2f}"))
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    kb_back_to_ref = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="referrals"),
    ]])
    await render(bot, uid, "\n".join(lines), kb_back_to_ref)
    await cb.answer()

@router.callback_query(F.data == "ref_withdraw")
async def on_ref_withdraw_start(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    available = float((user or {}).get("ref_available") or 0)
    min_w = await dao.get_ref_min_withdraw()
    pending = await dao.list_pending_ref_payouts_for_user(uid)
    if pending:
        amt = float(pending[0].get("amount") or 0)
        await render(bot, uid, t(lang, "ref_withdraw_has_pending", amount=f"{amt:.2f}"),
                     kb.kb_referrals(lang, False))
        await cb.answer(); return
    if available < min_w:
        await render(bot, uid, t(lang, "ref_withdraw_below_min",
                                  min=f"{min_w:.2f}", available=f"{available:.2f}"),
                     kb.kb_referrals(lang, False))
        await cb.answer(); return
    await state.set_state(FSM.awaiting_ref_wallet)
    await render(bot, uid, t(lang, "ref_withdraw_ask_wallet",
                              available=f"{available:.2f}"),
                 kb.kb_back(lang))
    await cb.answer()

@router.message(FSM.awaiting_ref_wallet)
async def on_ref_wallet(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    user = await dao.get_user(uid)
    lang = (user or {}).get("lang", "ru")
    wallet = (msg.text or "").strip()
    await _delete_user_message(msg)
    
    if not (wallet.startswith("0x") and len(wallet) == 42):
        await render(bot, uid, t(lang, "ref_withdraw_invalid_wallet"), kb.kb_back(lang))
        return
    available = float((user or {}).get("ref_available") or 0)
    min_w = await dao.get_ref_min_withdraw()
    if available < min_w:
        await state.clear()
        await render(bot, uid, t(lang, "ref_withdraw_below_min",
                                  min=f"{min_w:.2f}", available=f"{available:.2f}"),
                     kb.kb_back(lang))
        return
    
    pending = await dao.list_pending_ref_payouts_for_user(uid)
    if pending:
        await state.clear()
        amt = float(pending[0].get("amount") or 0)
        await render(bot, uid, t(lang, "ref_withdraw_has_pending", amount=f"{amt:.2f}"),
                     kb.kb_back(lang))
        return
    payout = await dao.create_ref_payout(uid, available, wallet)
    await state.clear()

    if settings.ref_log_chat_id:
        try:
            nick = user.get("username") or ""
            user_label = f"@{nick} ({uid})" if nick else str(uid)
            text_log = (
                "🧾 Заявка на вывод реф-баланса\n\n"
                f"Юзер: {html.escape(user_label)}\n"
                f"Сумма: ${available:.2f}\n"
                f"Адрес: <code>{html.escape(wallet)}</code>\n"
                f"Дата: {time.strftime('%Y-%m-%d %H:%M', time.localtime(payout['created_at']))}"
            )
            sent = await bot.send_message(
                settings.ref_log_chat_id, text_log,
                reply_markup=kb.kb_ref_payout_decision(str(payout["_id"])),
            )
            await dao.set_ref_payout_log_msg(payout["_id"],
                                              sent.chat.id, sent.message_id)
        except Exception:
            pass
    await render(bot, uid, t(lang, "ref_withdraw_created",
                              amount=f"{available:.2f}", wallet=html.escape(wallet)),
                 kb.kb_back(lang))

@router.callback_query(F.data.startswith("ref_pay_paid:"))
async def on_ref_pay_paid(cb: CallbackQuery, bot: Bot) -> None:
    if cb.from_user.id not in settings.admin_ids:
        await cb.answer("forbidden", show_alert=True); return
    from bson import ObjectId
    pid = cb.data.split(":", 1)[1]
    try:
        oid = ObjectId(pid)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    upd = await dao.mark_ref_payout(oid, "paid", cb.from_user.id)
    if not upd:
        await cb.answer("уже обработано", show_alert=True); return
    await dao.apply_ref_payout_paid(int(upd["user_id"]), float(upd["amount"]))
    try:
        from ..services import sheets
        await sheets.upsert_user_row(int(upd["user_id"]))
    except Exception:
        pass
    
    admin = await dao.get_user(cb.from_user.id)
    admin_nick = (admin or {}).get("username") or str(cb.from_user.id)
    src_user = await dao.get_user(int(upd["user_id"]))
    nick = (src_user or {}).get("username") or ""
    user_label = f"@{nick} ({upd['user_id']})" if nick else str(upd["user_id"])
    new_text = (
        "🧾 Заявка на вывод реф-баланса · ✅ ВЫПЛАЧЕНО\n\n"
        f"Юзер: {html.escape(user_label)}\n"
        f"Сумма: ${float(upd['amount']):.2f}\n"
        f"Адрес: <code>{html.escape(upd.get('wallet',''))}</code>\n"
        f"Обработал: @{html.escape(admin_nick)} · "
        f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(upd['decided_at']))}"
    )
    try:
        await cb.message.edit_text(new_text)
    except Exception:
        pass
    
    lang_u = (src_user or {}).get("lang", "ru")
    try:
        await bot.send_message(int(upd["user_id"]),
                               t(lang_u, "ref_payout_paid",
                                 amount=f"{float(upd['amount']):.2f}"))
    except Exception:
        pass
    await cb.answer("Выплачено")

@router.callback_query(F.data.startswith("ref_pay_decl:"))
async def on_ref_pay_decline(cb: CallbackQuery, bot: Bot) -> None:
    if cb.from_user.id not in settings.admin_ids:
        await cb.answer("forbidden", show_alert=True); return
    from bson import ObjectId
    pid = cb.data.split(":", 1)[1]
    try:
        oid = ObjectId(pid)
    except Exception:
        await cb.answer("bad id", show_alert=True); return
    upd = await dao.mark_ref_payout(oid, "declined", cb.from_user.id)
    if not upd:
        await cb.answer("уже обработано", show_alert=True); return
    admin = await dao.get_user(cb.from_user.id)
    admin_nick = (admin or {}).get("username") or str(cb.from_user.id)
    src_user = await dao.get_user(int(upd["user_id"]))
    nick = (src_user or {}).get("username") or ""
    user_label = f"@{nick} ({upd['user_id']})" if nick else str(upd["user_id"])
    new_text = (
        "🧾 Заявка на вывод реф-баланса · ❌ ОТКЛОНЕНА\n\n"
        f"Юзер: {html.escape(user_label)}\n"
        f"Сумма: ${float(upd['amount']):.2f}\n"
        f"Адрес: <code>{html.escape(upd.get('wallet',''))}</code>\n"
        f"Обработал: @{html.escape(admin_nick)} · "
        f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(upd['decided_at']))}"
    )
    try:
        await cb.message.edit_text(new_text)
    except Exception:
        pass
    lang_u = (src_user or {}).get("lang", "ru")
    try:
        await bot.send_message(int(upd["user_id"]),
                               t(lang_u, "ref_payout_declined",
                                 amount=f"{float(upd['amount']):.2f}"))
    except Exception:
        pass
    await cb.answer("Отклонено")
