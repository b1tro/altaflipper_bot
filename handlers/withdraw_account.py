from __future__ import annotations

import asyncio
import html
import json
import math
import time

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from ..config import settings
from ..db import dao
from ..i18n import t
from .. import keyboards as kb
from ..services import mexc_withdraw as mw
from ..ui import render

router = Router()

class WFA(StatesGroup):
    wait_wallet = State()   
    wait_amount = State()
    wait_confirm = State()

def _is_admin(uid: int) -> bool:
    return uid in settings.admin_ids

async def _check_access(uid: int) -> bool:
    if _is_admin(uid):
        return True
    return await dao.get_withdraw_from_account_enabled()

async def _delete_user_message(msg: Message) -> None:
    try:
        await msg.delete()
    except Exception:
        pass

async def _account_label(a: dict) -> str:
    idx = int(a["idx"])
    name = (a.get("name") or "").strip() or f"#{idx}"
    return f"#{idx} {name}".strip()

async def _log_admins(bot: Bot, text: str) -> None:
    chat_id = settings.trading_results_chat_id
    if not chat_id:
        return
    try:
        await bot.send_message(chat_id, text)
    except Exception:
        pass

_NOISY_KEYS = ("addressImage", "drawImageRequest", "image", "qrcode", "qrCode")

def _clean_resp(resp):
    if isinstance(resp, dict):
        return {k: _clean_resp(v) for k, v in resp.items() if k not in _NOISY_KEYS}
    if isinstance(resp, list):
        return [_clean_resp(x) for x in resp]
    if isinstance(resp, str) and len(resp) > 300 and resp.startswith("data:image"):
        return f"<image {len(resp)}b>"
    return resp

def _fmt_resp(resp: dict | None) -> str:
    if resp is None:
        return "None"
    try:
        s = json.dumps(_clean_resp(resp), ensure_ascii=False, default=str)
    except Exception:
        s = repr(resp)
    return s[:2000]

def _fmt_avail(x: float) -> str:
    if x < 0:
        return "—"
    floored = math.floor(round(x, 8) * 100) / 100.0
    return f"${floored:.2f}"

def _withdrawable_total(spot: float, fut: float) -> float:
    if spot < 0 and fut < 0:
        return -1.0
    raw = max(0.0, spot) + max(0.0, fut)
    return max(0.0, raw - mw.WITHDRAW_FEE_USDT_BEP20)

@router.callback_query(F.data == "wfa_start")
async def on_wfa_start(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    if not await _check_access(uid):
        await cb.answer(t(lang, "wfa_disabled"), show_alert=True)
        return
    await state.clear()
    accounts = await dao.list_accounts(uid)
    if not accounts:
        await render(bot, uid, t(lang, "wfa_no_accounts"), kb.kb_wfa_done(lang))
        await cb.answer(); return

    async def _balance(a):
        try:
            spot, fut = await mw.get_balances(a.get("web_cookie") or "")
        except Exception:
            spot, fut = -1.0, -1.0
        if spot < 0 and fut < 0:
            total = -1.0
        else:
            total = max(0.0, spot) + max(0.0, fut)
        return int(a["idx"]), total

    results = await asyncio.gather(*[_balance(a) for a in accounts])
    balances = dict(results)

    await render(bot, uid, t(lang, "wfa_choose_account"),
                 kb.kb_wfa_accounts(lang, accounts, balances))
    await cb.answer()

@router.callback_query(F.data.startswith("wfa_pick:"))
async def on_wfa_pick(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    if not await _check_access(uid):
        await cb.answer(t(lang, "wfa_disabled"), show_alert=True); return

    try:
        idx = int(cb.data.split(":", 1)[1])
    except Exception:
        await cb.answer(); return
    acc = await dao.get_account(uid, idx)
    if not acc:
        await cb.answer(); return

    cookie = acc.get("web_cookie") or ""

    fw_task = asyncio.create_task(mw.quick_withdraw_enabled(cookie))
    balances_task = asyncio.create_task(mw.get_balances(cookie))
    book_task = asyncio.create_task(mw.get_address_book(cookie))
    try:
        fw_on, fw_resp = await fw_task
    except Exception as exc:
        fw_on, fw_resp = False, {"_exception": repr(exc)}
    try:
        spot, fut = await balances_task
    except Exception:
        spot, fut = -1.0, -1.0
    try:
        book_resp = await book_task
    except Exception as exc:
        book_resp = {"_exception": repr(exc)}

    if not fw_on:
        uname = (user.get("username") or "").strip()
        uname_str = f"@{uname}" if uname else f"id={uid}"
        if mw.mexc.is_auth_error(fw_resp):
            await render(bot, uid, t(lang, "wfa_err_token_expired"),
                         kb.kb_wfa_done(lang))
        else:
            await render(bot, uid, t(lang, "wfa_err_fast_withdraw_off"),
                         kb.kb_wfa_done(lang))
        await _log_admins(bot,
            f"⚠️ <b>Fast Withdrawal выключен — кошельки не показаны</b>\n"
            f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
            f"Аккаунт MEXC: {html.escape(await _account_label(acc))}\n"
            f"<i>config:</i> <code>{html.escape(_fmt_resp(fw_resp))}</code>",
        )
        return

    wallets = mw.filter_usdt_bep20_addresses(book_resp)
    if not wallets:

        uname = (user.get("username") or "").strip()
        uname_str = f"@{uname}" if uname else f"id={uid}"
        await render(bot, uid, t(lang, "wfa_no_wallets"), kb.kb_wfa_done(lang))
        await _log_admins(bot,
            f"⚠️ <b>Адресная книга пуста</b>\n"
            f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
            f"Аккаунт MEXC: {html.escape(await _account_label(acc))}\n\n"
            f"На бирже нет ни одного адреса USDT BEP20 для этого аккаунта — "
            f"вывод предложить нечего.\n"
            f"<i>raw:</i> <code>{html.escape(_fmt_resp(book_resp))}</code>",
        )
        return

    await state.set_state(WFA.wait_wallet)
    await state.update_data(
        wfa_idx=idx,
        wfa_acc_label=await _account_label(acc),
        wfa_spot=spot,
        wfa_fut=fut,
        wfa_wallets=wallets,  
    )
    spot_str = _fmt_avail(spot)
    fut_str = _fmt_avail(fut)
    total_str = _fmt_avail(_withdrawable_total(spot, fut))
    await render(bot, uid,
                 t(lang, "wfa_choose_wallet",
                   spot=spot_str, futures=fut_str, total=total_str,
                   count=len(wallets)),
                 kb.kb_wfa_wallets(lang, wallets))
    await cb.answer()

@router.callback_query(F.data.startswith("wfa_wallet:"))
async def on_wfa_wallet(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    if not await _check_access(uid):
        await cb.answer(t(lang, "wfa_disabled"), show_alert=True); return

    try:
        widx = int(cb.data.split(":", 1)[1])
    except Exception:
        await cb.answer(); return

    data = await state.get_data()
    wallets = data.get("wfa_wallets") or []
    if widx < 0 or widx >= len(wallets):
        await cb.answer(); return
    wallet = wallets[widx]
    address = (wallet.get("address") or "").strip()
    if not address:
        await cb.answer(); return

    spot = float(data.get("wfa_spot") or -1.0)
    fut = float(data.get("wfa_fut") or -1.0)
    spot_str = _fmt_avail(spot)
    fut_str = _fmt_avail(fut)
    total_str = _fmt_avail(_withdrawable_total(spot, fut))

    await state.update_data(wfa_address=address)
    await state.set_state(WFA.wait_amount)
    await render(bot, uid,
                 t(lang, "wfa_ask_amount",
                   spot=spot_str, futures=fut_str, total=total_str,
                   address=html.escape(address)),
                 kb.kb_wfa_cancel(lang))
    await cb.answer()

@router.message(WFA.wait_amount)
async def on_wfa_amount(msg: Message, bot: Bot, state: FSMContext) -> None:
    uid = msg.from_user.id
    user = await dao.get_user(uid)
    if not user:
        return
    lang = user.get("lang", "ru")
    raw = (msg.text or "").strip().replace(",", ".")
    await _delete_user_message(msg)
    try:
        amount = float(raw)
    except Exception:
        amount = -1.0
    if amount <= 0:
        await render(bot, uid, t(lang, "wfa_invalid_amount"),
                     kb.kb_wfa_cancel(lang))
        return

    data = await state.get_data()
    spot = float(data.get("wfa_spot") or -1.0)
    fut = float(data.get("wfa_fut") or -1.0)
    fee = mw.WITHDRAW_FEE_USDT_BEP20

    if spot >= 0 or fut >= 0:
        avail = _withdrawable_total(spot, fut)
        if amount > avail + 1e-8:
            await render(bot, uid,
                         t(lang, "wfa_amount_exceeds",
                           total=_fmt_avail(avail),
                           requested=f"{amount:.8f}".rstrip("0").rstrip(".") or "0"),
                         kb.kb_wfa_cancel(lang))
            return

    if spot < 0:
        to_transfer = amount + fee
    else:
        to_transfer = max(0.0, amount + fee - spot)
    await state.update_data(wfa_amount=amount, wfa_to_transfer=to_transfer)
    await state.set_state(WFA.wait_confirm)
    spot_str = _fmt_avail(spot)
    fut_str = _fmt_avail(fut)
    transfer_str = (f"${to_transfer:.8f}".rstrip("0").rstrip(".") or "$0")                   if to_transfer > 0 else "—"
    await render(
        bot, uid,
        t(lang, "wfa_confirm",
          account=html.escape(data.get("wfa_acc_label") or ""),
          address=html.escape(data.get("wfa_address") or ""),
          amount=f"{amount:.8f}".rstrip("0").rstrip(".") or "0",
          spot=spot_str, futures=fut_str, transfer=transfer_str),
        kb.kb_wfa_confirm(lang),
    )

@router.callback_query(F.data == "wfa_go")
async def on_wfa_go(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    uid = cb.from_user.id
    user = await dao.get_user(uid)
    if not user:
        await cb.answer(); return
    lang = user.get("lang", "ru")
    if not await _check_access(uid):
        await cb.answer(t(lang, "wfa_disabled"), show_alert=True); return

    data = await state.get_data()
    idx = data.get("wfa_idx")
    address = data.get("wfa_address")
    amount = float(data.get("wfa_amount") or 0)
    if not (idx and address and amount > 0):
        await cb.answer(); return
    acc = await dao.get_account(uid, int(idx))
    if not acc:
        await cb.answer(); return
    await state.clear()
    await cb.answer()

    cookie = acc.get("web_cookie") or ""
    mtoken = acc.get("mtoken") or ""
    mhash = acc.get("mhash") or ""
    acc_label = await _account_label(acc)
    uname = (user.get("username") or "").strip()
    uname_str = f"@{uname}" if uname else f"id={uid}"

    await render(bot, uid, t(lang, "wfa_step_check"), kb.kb_wfa_cancel(lang))

    book_resp: dict = {}
    try:
        book_resp = await mw.get_address_book(cookie)
    except Exception as exc:
        book_resp = {"_exception": repr(exc)}
    if not mw.is_address_in_book(book_resp, address, currency="USDT"):
        await render(bot, uid,
                     t(lang, "wfa_err_address_not_whitelisted"),
                     kb.kb_wfa_done(lang))
        await _log_admins(bot,
            f"⚠️ <b>Вывод заблокирован — адрес не в адресной книге</b>\n"
            f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
            f"Аккаунт MEXC: {html.escape(acc_label)}\n"
            f"Сумма: {amount} USDT BEP20\n"
            f"Адрес: <code>{html.escape(address)}</code>",
        )
        return

    spot_now = -1.0
    try:
        spot_now = await mw.get_spot_usdt(cookie)
    except Exception:
        pass
    fee = mw.WITHDRAW_FEE_USDT_BEP20
    if spot_now < 0:
        
        to_transfer = float(data.get("wfa_to_transfer") or (amount + fee))
    else:

        to_transfer = max(0.0, amount + fee - spot_now)

    transfer_resp: dict | None = None
    transfer_ok = True  

    if to_transfer > 0:
        
        await render(bot, uid,
                     t(lang, "wfa_step_transfer",
                       amount=f"{to_transfer:.8f}".rstrip("0").rstrip(".") or "0"),
                     kb.kb_wfa_cancel(lang))
        try:
            transfer_resp = await mw.transfer_swap_to_spot(
                cookie, mtoken, mhash, to_transfer)
        except Exception as exc:
            transfer_resp = {"_exception": repr(exc)}
        transfer_ok = mw.is_ok(transfer_resp)

    if not transfer_ok:
        err_key = mw.map_error(transfer_resp or {}, "transfer")
        await render(bot, uid, t(lang, err_key), kb.kb_wfa_done(lang))
        await _log_admins(bot,
            f"❌ <b>Не удалось перевести с фьюч на спот</b>\n"
            f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
            f"Аккаунт MEXC: {html.escape(acc_label)}\n"
            f"Сумма вывода: {amount} USDT\n"
            f"Адрес: <code>{html.escape(address)}</code>\n"
            f"Спот сейчас: {spot_now}, нужно перекинуть: {to_transfer}\n\n"
            f"Биржа отклонила перевод SWAP→MAIN. Вывод отменён, save_withdraw "
            f"не отправлялся.\n"
            f"<i>raw:</i> <code>{html.escape(_fmt_resp(transfer_resp))}</code>",
        )
        return

    if to_transfer > 0:
        await render(bot, uid, t(lang, "wfa_step_wait"), kb.kb_wfa_cancel(lang))
        await asyncio.sleep(3.0)

    await render(bot, uid, t(lang, "wfa_step_withdraw"), kb.kb_wfa_cancel(lang))
    save_resp: dict = {}
    try:
        save_resp = await mw.withdraw_usdt_bep20(cookie, address, amount)
    except Exception as exc:
        save_resp = {"_exception": repr(exc)}

    save_ok = mw.is_ok(save_resp)
    request_id = mw.extract_withdraw_id(save_resp) if save_ok else None
    address_text = mw.extract_address_text(save_resp) if save_ok else ""

    submit_resp: dict | None = None
    if save_ok:
        try:
            submit_resp = await mw.submit_withdraw(
                cookie, mtoken, mhash, request_id or "", address_text)
        except Exception as exc:
            submit_resp = {"_exception": repr(exc)}

    withdraw_ok = save_ok and mw.is_ok(submit_resp or {})

    withdraw_resp = submit_resp if submit_resp is not None else save_resp

    if withdraw_ok:
        amount_str = f"{amount:.8f}".rstrip("0").rstrip(".") or "0"

        withdraw_id = mw.extract_withdraw_id(submit_resp or {}) or request_id

        await render(bot, uid,
                     t(lang, "wfa_track_pending",
                       account=html.escape(acc_label),
                       address=html.escape(address),
                       amount=amount_str),
                     kb.kb_wfa_done(lang))

        await _log_admins(bot,
            f"📤 <b>Заявка на вывод отправлена на MEXC</b>\n"
            f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
            f"Аккаунт MEXC: {html.escape(acc_label)}\n"
            f"Сумма: {amount} USDT BEP20\n"
            f"Адрес: <code>{html.escape(address)}</code>\n"
            f"Перевели на SPOT: {to_transfer}\n\n"
            f"Ожидаем ответ от mexc",
        )

        if withdraw_id:
            asyncio.create_task(_track_withdraw(
                bot, cookie, withdraw_id,
                uid=uid, lang=lang,
                uname_str=uname_str, acc_label=acc_label,
                address=address, amount_str=amount_str,
            ))
        else:

            await _log_admins(bot,
                f"⚠️ <b>save_withdraw вернул успех без requestId</b>\n"
                f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
                f"Трекинг статуса не запущен.\n"
                f"<i>raw:</i> <code>{html.escape(_fmt_resp(withdraw_resp))}</code>",
            )
        return

    err_key = mw.map_error(withdraw_resp, "withdraw")
    await render(bot, uid, t(lang, err_key), kb.kb_wfa_done(lang))
    
    failed_stage = "save_withdraw" if not save_ok else "submit_withdraw"
    await _log_admins(bot,
        f"❌ <b>Биржа отклонила заявку на вывод ({failed_stage})</b>\n"
        f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
        f"Аккаунт MEXC: {html.escape(acc_label)}\n"
        f"Сумма: {amount} USDT BEP20\n"
        f"Адрес: <code>{html.escape(address)}</code>\n\n"
        f"<i>save raw:</i> <code>{html.escape(_fmt_resp(save_resp))}</code>\n"
        f"<i>submit raw:</i> <code>{html.escape(_fmt_resp(submit_resp))}</code>",
    )

_TRACK_TIMEOUT_SEC = 15 * 60
_TRACK_POLL_SCHEDULE = (5, 5, 5, 10, 10, 15, 15, 20, 30, 30, 30, 60)

def _short_tx(txid: str | None) -> str:
    if not txid:
        return "—"
    if len(txid) <= 18:
        return txid
    return f"{txid[:10]}…{txid[-6:]}"

async def _track_withdraw(
    bot: Bot, cookie: str, withdraw_id: str, *,
    uid: int, lang: str, uname_str: str, acc_label: str,
    address: str, amount_str: str,
) -> None:
    deadline = time.time() + _TRACK_TIMEOUT_SEC
    last_state: str | None = None
    detail: dict = {}
    poll_idx = 0
    while time.time() < deadline:
        
        wait = _TRACK_POLL_SCHEDULE[poll_idx] if poll_idx < len(_TRACK_POLL_SCHEDULE) else 60
        poll_idx += 1
        await asyncio.sleep(wait)

        try:
            detail = await mw.get_withdraw_detail(cookie, withdraw_id)
        except Exception as exc:
            detail = {"_exception": repr(exc)}
        data = detail.get("data") if isinstance(detail, dict) else None
        if not isinstance(data, dict):
            continue
        state = (data.get("state") or "").upper()
        if state and state != last_state:
            last_state = state

        if state in mw.TERMINAL_OK_STATES:
            txid = data.get("txid") or data.get("transactionHash") or ""
            explorer = data.get("explorerUrl") or ""
            actual = data.get("actualAmount") or "—"
            fee = data.get("fee") or "—"
            await bot.send_message(uid, t(lang, "wfa_track_success",
                account=html.escape(acc_label),
                address=html.escape(address),
                amount=amount_str,
                actual=html.escape(str(actual)),
                fee=html.escape(str(fee)),
                txid_short=html.escape(_short_tx(txid)),
                explorer=html.escape(explorer or "https://bscscan.com"),
            ), reply_markup=kb.kb_dismiss(), disable_web_page_preview=True)
            
            tx_link = (f'<a href="{html.escape(explorer)}"><code>'
                       f'{html.escape(txid or "—")}</code></a>'
                       if explorer and txid else f"<code>{html.escape(txid or '—')}</code>")
            await _log_admins(bot,
                f"✅ <b>Вывод выполнен биржей</b>\n"
                f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
                f"Аккаунт MEXC: {html.escape(acc_label)}\n"
                f"Сумма: {amount_str} USDT (получено {actual}, комиссия {fee})\n"
                f"Адрес: <code>{html.escape(address)}</code>\n"
                f"TxHash: {tx_link}",
            )
            return

        if state in mw.TERMINAL_FAIL_STATES:
            reason = (data.get("rejectDefaultMsg")
                      or data.get("rejectCode") or state)
            await bot.send_message(uid, t(lang, "wfa_track_rejected",
                account=html.escape(acc_label),
                address=html.escape(address),
                amount=amount_str,
                reason=html.escape(str(reason)),
            ), reply_markup=kb.kb_dismiss())
            await _log_admins(bot,
                f"❌ <b>Биржа отменила/отклонила вывод после приёма заявки</b>\n"
                f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
                f"Аккаунт MEXC: {html.escape(acc_label)}\n"
                f"Сумма: {amount_str} USDT\n"
                f"Адрес: <code>{html.escape(address)}</code>\n"
                f"Статус: <code>{html.escape(state)}</code>\n"
                f"Причина: {html.escape(str(reason))}",
            )
            return

    await bot.send_message(uid, t(lang, "wfa_track_timeout",
        account=html.escape(acc_label),
        address=html.escape(address),
        amount=amount_str,
    ), reply_markup=kb.kb_dismiss())
    await _log_admins(bot,
        f"⏱ <b>Не дождался финального статуса вывода за 15 минут</b>\n"
        f"Юзер: {html.escape(uname_str)} (<code>{uid}</code>)\n"
        f"Аккаунт MEXC: {html.escape(acc_label)}\n"
        f"Сумма: {amount_str} USDT\n"
        f"Адрес: <code>{html.escape(address)}</code>\n"
        f"Последний статус: <code>{html.escape(last_state or '—')}</code>",
    )
