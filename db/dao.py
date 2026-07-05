import time
from typing import Any, Optional
from .. import db as dbmod

ACTIVE_SESSION_STATUSES = ("queued", "claiming", "trading",
                            "awaiting_approval", "sleeping")

async def get_user(user_id: int) -> Optional[dict]:
    return await dbmod.get_db().users.find_one({"user_id": user_id})

async def get_user_by_username(username: str) -> Optional[dict]:
    return await dbmod.get_db().users.find_one({"username": username.lstrip("@")})

async def create_user_pending(user_id: int, username: str, full_name: str, lang: str) -> dict:
    doc = {
        "user_id": user_id,
        "username": username or "",
        "full_name": full_name or "",
        "lang": lang,
        "status": "pending",
        "notifications": True,
        "deposit_free": 0.0,
        "deposit_frozen": 0.0,
        "free_stops_used": 0,
        "free_stops_granted": 0,
        "created_at": time.time(),
    }
    await dbmod.get_db().users.insert_one(doc)
    return doc

async def create_user_with_code(user_id: int, username: str, full_name: str,
                                  lang: str, referrer_user_id: Optional[int],
                                  entered_code: str) -> dict:
    doc = {
        "user_id": user_id,
        "username": username or "",
        "full_name": full_name or "",
        "lang": lang,
        "status": "approved",
        "notifications": True,
        "deposit_free": 0.0,
        "deposit_frozen": 0.0,
        "free_stops_used": 0,
        "free_stops_granted": 0,
        "created_at": time.time(),
        "entered_code": entered_code,
        "referrer_user_id": referrer_user_id,
        "ref_max_invites": USER_REF_DEFAULT_MAX,
        "ref_earned_total": 0.0,
        "ref_available": 0.0,
        "ref_withdrawn": 0.0,
    }
    await dbmod.get_db().users.insert_one(doc)
    return doc

async def set_user_status(user_id: int, status: str) -> None:
    await dbmod.get_db().users.update_one({"user_id": user_id}, {"$set": {"status": status}})

async def set_user_lang(user_id: int, lang: str) -> None:
    await dbmod.get_db().users.update_one({"user_id": user_id}, {"$set": {"lang": lang}})

async def set_user_notifications(user_id: int, enabled: bool) -> None:
    await dbmod.get_db().users.update_one({"user_id": user_id}, {"$set": {"notifications": enabled}})

async def get_broadcast_finished_min_profit() -> float:
    return float(await get_setting("broadcast_finished_min_profit", 50.0) or 50.0)

async def set_broadcast_finished_min_profit(value: float) -> None:
    await set_setting("broadcast_finished_min_profit", float(value))

async def get_broadcast_stopped_min_profit() -> float:
    return float(await get_setting("broadcast_stopped_min_profit", 100.0) or 100.0)

async def set_broadcast_stopped_min_profit(value: float) -> None:
    await set_setting("broadcast_stopped_min_profit", float(value))

async def get_daily_digest_min_profit() -> float:
    return float(await get_setting("daily_digest_min_profit", 2000.0) or 2000.0)

async def set_daily_digest_min_profit(value: float) -> None:
    await set_setting("daily_digest_min_profit", float(value))

# Порог алерта по доходности тест-аккаунта: если проекция дохода ($/час по
# max-объёму) за последний час превысит это значение — DM всем админам.
# 0 = алерт выключен.
async def get_test_hourly_alert() -> float:
    return float(await get_setting("test_hourly_alert", 0.0) or 0.0)

async def set_test_hourly_alert(value: float) -> None:
    await set_setting("test_hourly_alert", float(value))

# Уведомление «Горячий токен» всем юзерам: если по токену сейчас торгует
# ≥ min_sessions «нормальных» сессий И средняя за час ≥ min_avg_per_hour,
# один раз в cooldown_min минут рассылаем всем. Читаем ту же сводку, что и
# экран «🏆 Топ токены» — token_hour_summary, обновляемую каждые 5 минут.
async def get_hot_token_alerts_enabled() -> bool:
    return bool(await get_setting("hot_token_alerts_enabled", False))

async def set_hot_token_alerts_enabled(value: bool) -> None:
    await set_setting("hot_token_alerts_enabled", bool(value))

async def get_hot_token_min_sessions() -> int:
    return int(await get_setting("hot_token_min_sessions", 0) or 0)

async def set_hot_token_min_sessions(value: int) -> None:
    await set_setting("hot_token_min_sessions", max(0, int(value)))

async def get_hot_token_min_avg_per_hour() -> float:
    return float(await get_setting("hot_token_min_avg_per_hour", 0.0) or 0.0)

async def set_hot_token_min_avg_per_hour(value: float) -> None:
    await set_setting("hot_token_min_avg_per_hour", max(0.0, float(value)))

async def get_hot_token_cooldown_min() -> int:
    return int(await get_setting("hot_token_cooldown_min", 360) or 360)

async def set_hot_token_cooldown_min(value: int) -> None:
    await set_setting("hot_token_cooldown_min", max(0, int(value)))

async def get_hot_token_last_alerts() -> dict[str, float]:
    doc = await get_setting("hot_token_last_alerts", {}) or {}
    return {str(k): float(v) for k, v in doc.items()} if isinstance(doc, dict) else {}

async def set_hot_token_last_alerts(mapping: dict[str, float]) -> None:
    await set_setting("hot_token_last_alerts",
                      {str(k): float(v) for k, v in mapping.items()})

# Пороги витрины «Топ токены» (экран статистики у юзеров):
#  • min_session_pnl — сессии с доходом ниже не идут в усреднение по токену;
#  • min_token_per_day — токены со средним $/день ниже не показываются.
async def get_stats_top_min_session_pnl() -> float:
    return float(await get_setting("stats_top_min_session_pnl", 10.0) or 0.0)

async def set_stats_top_min_session_pnl(value: float) -> None:
    await set_setting("stats_top_min_session_pnl", max(0.0, float(value)))

async def get_stats_top_min_token_per_day() -> float:
    # Формула витрины — средний профит за сделку × 24, числа небольшие,
    # поэтому дефолтный порог низкий ($1/день). Меняется в админке.
    return float(await get_setting("stats_top_min_token_per_day", 1.0) or 0.0)

async def set_stats_top_min_token_per_day(value: float) -> None:
    await set_setting("stats_top_min_token_per_day", max(0.0, float(value)))

async def set_user_notify_finished_others(user_id: int, enabled: bool) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"notify_finished_others": bool(enabled)}},
    )

async def set_user_notify_hot_tokens(user_id: int, enabled: bool) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"notify_hot_tokens": bool(enabled)}},
    )

async def set_user_ref_notify(user_id: int, enabled: bool) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"ref_notify": bool(enabled)}},
    )

async def set_user_ref_notify_min(user_id: int, value: float) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"ref_notify_min": float(value)}},
    )

async def count_user_referrals(user_id: int) -> int:
    return await dbmod.get_db().users.count_documents(
        {"referrer_user_id": int(user_id)}
    )

async def set_ref_code_bonus(owner_user_id: int, amount: float) -> None:
    await dbmod.get_db().invite_codes.update_one(
        {"kind": "ref", "owner_user_id": int(owner_user_id)},
        {"$set": {"bonus_amount": float(amount)}},
    )

async def get_ref_code_bonus(owner_user_id: int) -> float:
    doc = await dbmod.get_db().invite_codes.find_one(
        {"kind": "ref", "owner_user_id": int(owner_user_id)}
    )
    if not doc:
        return 0.0
    try:
        return float(doc.get("bonus_amount") or 0)
    except (TypeError, ValueError):
        return 0.0

SPLIT_DEFAULT_OUR = 40.0
SPLIT_DEFAULT_USER = 20.0
SPLIT_DEFAULT_REF = 40.0
SPLIT_EPS = 0.01  

def _splits_sum_ok(our: float, user: float, ref: float) -> bool:
    return abs((our + user + ref) - 100.0) <= SPLIT_EPS

def _coerce_pct(value: Any, default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default

async def get_default_split() -> tuple[float, float, float]:
    our = _coerce_pct(await get_setting("split_our_pct"), SPLIT_DEFAULT_OUR)
    usr = _coerce_pct(await get_setting("split_user_pct"), SPLIT_DEFAULT_USER)
    ref = _coerce_pct(await get_setting("split_ref_pct"), SPLIT_DEFAULT_REF)
    return our, usr, ref

async def set_default_split(our: float, user: float, ref: float) -> None:
    if not _splits_sum_ok(our, user, ref):
        raise ValueError(f"split sum must be 100, got {our+user+ref}")
    await set_setting("split_our_pct", float(our))
    await set_setting("split_user_pct", float(user))
    await set_setting("split_ref_pct", float(ref))

async def get_user_split_override(user_id: int) -> Optional[tuple[float, float, float]]:
    u = await get_user(user_id)
    if not u:
        return None
    o = u.get("split_our_pct_override")
    us = u.get("split_user_pct_override")
    r = u.get("split_ref_pct_override")
    if o is None or us is None or r is None:
        return None
    return float(o), float(us), float(r)

async def set_user_split_override(user_id: int, our: Optional[float],
                                    user_p: Optional[float],
                                    ref: Optional[float]) -> None:
    if our is None and user_p is None and ref is None:
        await dbmod.get_db().users.update_one(
            {"user_id": user_id},
            {"$unset": {"split_our_pct_override": "",
                        "split_user_pct_override": "",
                        "split_ref_pct_override": ""}},
        )
        return
    if our is None or user_p is None or ref is None:
        raise ValueError("split override needs all three values or all None")
    if not _splits_sum_ok(our, user_p, ref):
        raise ValueError(f"split sum must be 100, got {our+user_p+ref}")
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"split_our_pct_override": float(our),
                  "split_user_pct_override": float(user_p),
                  "split_ref_pct_override": float(ref)}},
    )

DEFAULT_REFERRAL_CHANNEL = "@mexc_softs"
DEFAULT_WARMUP_URL = "@mexc_softs"  

async def set_user_referral_channel(user_id: int, value: Optional[str]) -> None:
    if value is None or value == "":
        await dbmod.get_db().users.update_one(
            {"user_id": user_id},
            {"$unset": {"referral_channel": ""}},
        )
    else:
        await dbmod.get_db().users.update_one(
            {"user_id": user_id},
            {"$set": {"referral_channel": str(value)}},
        )

async def set_user_warmup_url(user_id: int, value: Optional[str]) -> None:
    if value is None or value == "":
        await dbmod.get_db().users.update_one(
            {"user_id": user_id},
            {"$unset": {"warmup_url": ""}},
        )
    else:
        await dbmod.get_db().users.update_one(
            {"user_id": user_id},
            {"$set": {"warmup_url": str(value)}},
        )

async def get_user_referral_channel(user_id: int) -> Optional[str]:
    u = await get_user(user_id)
    return (u or {}).get("referral_channel") or None

async def get_user_warmup_url(user_id: int) -> Optional[str]:
    u = await get_user(user_id)
    return (u or {}).get("warmup_url") or None

async def get_effective_channel_for_user(user_id: int) -> str:
    u = await get_user(user_id)
    if u:
        ref_uid = u.get("referrer_user_id")
        if ref_uid:
            v = await get_user_referral_channel(int(ref_uid))
            if v:
                return v
    return DEFAULT_REFERRAL_CHANNEL

async def get_effective_warmup_url_for_user(user_id: int) -> str:
    u = await get_user(user_id)
    if u:
        ref_uid = u.get("referrer_user_id")
        if ref_uid:
            v = await get_user_warmup_url(int(ref_uid))
            if v:
                return v
    try:
        admin_url = await get_warmup_url()
        if admin_url:
            return admin_url
    except Exception:
        pass
    return DEFAULT_WARMUP_URL

async def incr_influencer_stats(referrer_user_id: int,
                                  paid_delta: float = 0.0,
                                  bonus_delta: float = 0.0,
                                  our_cut_delta: float = 0.0) -> None:
    if referrer_user_id is None:
        return
    await dbmod.get_db().users.update_one(
        {"user_id": int(referrer_user_id)},
        {"$inc": {
            "infl_invitees_pnl_paid": float(paid_delta),
            "infl_invitees_pnl_bonus": float(bonus_delta),
            "infl_our_cut": float(our_cut_delta),
        }},
    )

async def get_influencer_stats(user_id: int) -> tuple[float, float, float]:
    u = await get_user(user_id)
    if not u:
        return 0.0, 0.0, 0.0
    return (float(u.get("infl_invitees_pnl_paid") or 0.0),
            float(u.get("infl_invitees_pnl_bonus") or 0.0),
            float(u.get("infl_our_cut") or 0.0))

async def set_user_sheets_infls_row(user_id: int, row_n: int) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": int(user_id)},
        {"$set": {"sheets_infls_row_n": int(row_n)}},
    )

async def get_effective_split_for_referrer(referrer_user_id: Optional[int]) -> tuple[float, float, float]:
    if referrer_user_id is not None:
        override = await get_user_split_override(int(referrer_user_id))
        if override is not None:
            return override
    return await get_default_split()

async def get_user_personal_split(user_id: int) -> Optional[tuple[float, float, float]]:
    u = await get_user(user_id)
    if not u:
        return None
    o = u.get("personal_split_our_pct_override")
    us = u.get("personal_split_user_pct_override")
    r = u.get("personal_split_ref_pct_override")
    if o is None or us is None or r is None:
        return None
    return float(o), float(us), float(r)

async def set_user_personal_split(user_id: int, our: Optional[float],
                                    user_p: Optional[float],
                                    ref: Optional[float]) -> None:
    if our is None and user_p is None and ref is None:
        await dbmod.get_db().users.update_one(
            {"user_id": user_id},
            {"$unset": {"personal_split_our_pct_override": "",
                        "personal_split_user_pct_override": "",
                        "personal_split_ref_pct_override": ""}},
        )
        return
    if our is None or user_p is None or ref is None:
        raise ValueError("personal split needs all three values or all None")
    if not _splits_sum_ok(our, user_p, ref):
        raise ValueError(f"split sum must be 100, got {our+user_p+ref}")
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"personal_split_our_pct_override": float(our),
                  "personal_split_user_pct_override": float(user_p),
                  "personal_split_ref_pct_override": float(ref)}},
    )

async def get_effective_split_for_trader(trader_user_id: int) -> tuple[float, float, float]:
    personal = await get_user_personal_split(int(trader_user_id))
    if personal is not None:
        return personal
    u = await get_user(int(trader_user_id))
    ref_uid = (u or {}).get("referrer_user_id")
    return await get_effective_split_for_referrer(
        int(ref_uid) if ref_uid else None
    )

async def set_user_cooldown_override(user_id: int, value: int) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$set": {"cooldown_after_stop_sec_override": int(value)}},
    )

async def adjust_deposit(user_id: int, free_delta: float = 0.0, frozen_delta: float = 0.0) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$inc": {"deposit_free": free_delta, "deposit_frozen": frozen_delta}},
    )

async def credit_bonus(user_id: int, amount: float) -> None:
    amount = float(amount)
    if amount <= 0:
        return
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$inc": {"deposit_free": amount, "bonus_outstanding": amount}},
    )

async def consume_bonus_outstanding(user_id: int, fee: float) -> float:
    if fee <= 0:
        return 0.0
    user = await get_user(user_id)
    outstanding = float((user or {}).get("bonus_outstanding") or 0)
    if outstanding <= 0:
        return 0.0
    consumed = min(fee, outstanding)
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$inc": {"bonus_outstanding": -consumed}},
    )
    return consumed

async def list_users() -> list[dict]:
    return [u async for u in dbmod.get_db().users.find({})]

async def list_users_page(skip: int, limit: int) -> tuple[list[dict], int]:
    coll = dbmod.get_db().users
    total = await coll.count_documents({})
    cursor = coll.find({}).sort("created_at", -1).skip(skip).limit(limit)
    return [u async for u in cursor], total

async def set_user_sheets_row(user_id: int, row_n: int) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id}, {"$set": {"sheets_row_n": int(row_n)}}
    )

async def get_user_total_deposited(user_id: int) -> float:
    pipeline = [
        {"$match": {"user_id": int(user_id), "status": "paid"}},
        {"$group": {"_id": None, "s": {"$sum": "$amount_requested"}}},
    ]
    async for row in dbmod.get_db().deposits.aggregate(pipeline):
        return float(row.get("s") or 0)
    return 0.0

async def get_user_sessions_aggregate(user_id: int) -> tuple[float, int]:
    pipeline = [
        {"$match": {"user_id": int(user_id),
                    "status": {"$in": ["finished", "stopped", "blocked", "risk"]}}},
        {"$group": {
            "_id": None,
            "pnl": {"$sum": {"$add": [
                {"$ifNull": ["$pnl_accumulated", 0]},
                {"$ifNull": ["$last_pnl_total", 0]},
            ]}},
            "deals": {"$sum": {"$ifNull": ["$trade_count_total", 0]}},
        }},
    ]
    async for row in dbmod.get_db().sessions.aggregate(pipeline):
        return float(row.get("pnl") or 0), int(row.get("deals") or 0)
    return 0.0, 0

async def count_user_accounts(user_id: int) -> int:
    return await dbmod.get_db().accounts.count_documents({"user_id": int(user_id)})

async def increment_free_stops_used(user_id: int, by: int = 1) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id}, {"$inc": {"free_stops_used": int(by)}}
    )

async def grant_free_stops(user_id: int, by: int) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id}, {"$inc": {"free_stops_granted": int(by)}}
    )

async def next_account_idx(user_id: int) -> int:
    last = await dbmod.get_db().accounts.find_one(
        {"user_id": user_id}, sort=[("idx", -1)]
    )
    return (last["idx"] + 1) if last else 1

async def add_account(user_id: int, name: str, web_cookie: str, balance: float,
                      mexc_uid: str = "") -> dict:
    idx = await next_account_idx(user_id)
    doc = {
        "user_id": user_id,
        "idx": idx,
        "name": name,
        "web_cookie": web_cookie,
        "mexc_uid": mexc_uid,
        "status": "free",
        "balance": balance,
        "updated_at": time.time(),
    }
    await dbmod.get_db().accounts.insert_one(doc)
    return doc

async def find_account_by_uid(user_id: int, mexc_uid: str,
                              exclude_idx: Optional[int] = None) -> Optional[dict]:
    if not mexc_uid:
        return None
    q: dict = {"user_id": user_id, "mexc_uid": mexc_uid}
    if exclude_idx is not None:
        q["idx"] = {"$ne": int(exclude_idx)}
    return await dbmod.get_db().accounts.find_one(q)

async def find_accounts_by_uid_other_users(mexc_uid: str,
                                           exclude_user_id: int) -> list[dict]:
    if not mexc_uid:
        return []
    return [a async for a in dbmod.get_db().accounts.find(
        {"mexc_uid": mexc_uid, "user_id": {"$ne": exclude_user_id}},
    )]

async def get_account(user_id: int, idx: int) -> Optional[dict]:
    return await dbmod.get_db().accounts.find_one({"user_id": user_id, "idx": idx})

async def list_accounts(user_id: int) -> list[dict]:
    return [a async for a in dbmod.get_db().accounts.find({"user_id": user_id}).sort("idx", 1)]

async def find_accounts_by_cookie_other_users(web_cookie: str, exclude_user_id: int) -> list[dict]:
    if not web_cookie:
        return []
    return [a async for a in dbmod.get_db().accounts.find(
        {"web_cookie": web_cookie, "user_id": {"$ne": exclude_user_id}},
    )]

async def update_account(user_id: int, idx: int, **fields: Any) -> None:
    fields["updated_at"] = time.time()
    # Keep the displayed check-badge (last_check_status) consistent with the
    # working status. When an account gets flagged "risk", the accounts list
    # would otherwise keep showing the stale "🟢 в норме" badge while the
    # start-trading filter silently excludes it ("нет свободных аккаунтов").
    if fields.get("status") == "risk" and "last_check_status" not in fields:
        fields["last_check_status"] = "risk"
        fields["last_check_at"] = time.time()
    await dbmod.get_db().accounts.update_one(
        {"user_id": user_id, "idx": idx}, {"$set": fields}
    )

async def delete_account(user_id: int, idx: int) -> None:
    await dbmod.get_db().accounts.delete_one({"user_id": user_id, "idx": idx})

async def update_account_balance_by_name(name: str, balance: float) -> Optional[dict]:
    res = await dbmod.get_db().accounts.find_one_and_update(
        {"name": name}, {"$set": {"balance": balance, "updated_at": time.time()}}
    )
    return res

async def list_accounts_by_status(status: str) -> list[dict]:
    return [a async for a in dbmod.get_db().accounts.find({"status": status})]

async def increment_account_stats(user_id: int, idx: int, *,
                                  status_field: str,
                                  profit: float,
                                  duration_sec: int) -> None:
    await dbmod.get_db().accounts.update_one(
        {"user_id": user_id, "idx": idx},
        {"$inc": {
            "stats_sessions_total": 1,
            status_field: 1,
            "stats_profit_total": float(profit),
            "stats_duration_total_sec": int(duration_sec),
        }},
    )

ACCOUNT_CHECK_STATUSES = ("ok", "no_fee", "token_expired", "risk", "unchecked")

async def set_account_check_status(user_id: int, idx: int, status: str) -> None:
    if status not in ACCOUNT_CHECK_STATUSES:
        return
    await dbmod.get_db().accounts.update_one(
        {"user_id": user_id, "idx": idx},
        {"$set": {"last_check_status": status, "last_check_at": time.time()}},
    )

async def set_account_zero_fee(user_id: int, idx: int,
                               zero_amount: float, zero_saved_fee: float) -> None:
    await dbmod.get_db().accounts.update_one(
        {"user_id": user_id, "idx": idx},
        {"$set": {
            "zero_amount": float(zero_amount),
            "zero_saved_fee": float(zero_saved_fee),
            "zero_updated_at": time.time(),
        }},
    )

async def set_account_blocked(user_id: int, idx: int, *,
                              reason: str,
                              start_balance: float,
                              last_balance: float,
                              api_balance: float) -> None:
    await dbmod.get_db().accounts.update_one(
        {"user_id": user_id, "idx": idx},
        {"$set": {
            "status": "blocked",
            "blocked_reason": reason,
            "blocked_at": time.time(),
            "blocked_start_balance": float(start_balance),
            "blocked_last_balance": float(last_balance),
            "blocked_api_balance": float(api_balance),
            "updated_at": time.time(),
        }},
    )

async def unblock_account(user_id: int, idx: int) -> None:
    await dbmod.get_db().accounts.update_one(
        {"user_id": user_id, "idx": idx},
        {"$set": {"status": "free", "updated_at": time.time()},
         "$unset": {"blocked_reason": "", "blocked_at": "",
                    "blocked_start_balance": "", "blocked_last_balance": "",
                    "blocked_api_balance": ""}},
    )

# Сколько сессий одного токена может крутиться одновременно по умолчанию,
# если в документе токена лимит явно не задан.
DEFAULT_TOKEN_MAX_CONCURRENT = 5

def token_concurrency_cap(token: Optional[dict]) -> int:
    """Лимит одновременных сессий токена. Поле отсутствует → дефолт.
    0 = ПРОКРУТ ОСТАНОВЛЕН: сессии токена не запускаются и ждут в очереди
    (кнопка «Остановить прокрут»). Возобновляется установкой лимита > 0."""
    if not token:
        return DEFAULT_TOKEN_MAX_CONCURRENT
    raw = token.get("max_concurrent_sessions")
    if raw is None:
        return DEFAULT_TOKEN_MAX_CONCURRENT
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_TOKEN_MAX_CONCURRENT

async def add_token(symbol_mexc: str, symbol_binance: str, default_config: dict) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {
            "symbol_mexc": symbol_mexc,
            "symbol_binance": symbol_binance,
            "default_config": default_config,
            "enabled": True,
        },
         # Лимит конкуренции задаётся админом в UI и не должен сбрасываться
         # при повторной загрузке JSON-конфига токена.
         "$setOnInsert": {"max_concurrent_sessions": DEFAULT_TOKEN_MAX_CONCURRENT}},
        upsert=True,
    )

# ── COIN-M режим токена (монетно-маржинальные inverse-контракты) ──────────────
# Флаг и потолок плеча кладём в default_config, чтобы они уезжали в session-конфиг
# и скрипт их читал. Символы (X_USD/…usd_perp) выводятся в build_config на лету.
def token_is_coin_m(token: Optional[dict]) -> bool:
    return bool(((token or {}).get("default_config") or {}).get("coin_m"))

async def set_token_coin_m(symbol_mexc: str, enabled: bool,
                           max_leverage: int = 0) -> None:
    upd = {"default_config.coin_m": bool(enabled)}
    if enabled and max_leverage:
        upd["default_config.coin_m_max_leverage"] = int(max_leverage)
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc}, {"$set": upd},
    )

async def get_token_max_concurrent(symbol_mexc: str) -> int:
    return token_concurrency_cap(await get_token(symbol_mexc))

async def set_token_max_concurrent(symbol_mexc: str, n: int) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"max_concurrent_sessions": max(0, int(n))}},
    )

# ── Авто/ручной режим лимита одновременных сессий («серверов») ────────────────
# manual (дефолт ВЕЗДЕ): лимит = max_concurrent_sessions, задаётся админом руками.
# auto: фоновый луп периодически считает средний $/час по токену (из той же
# статистики сделок, что и отчёт) и выставляет max_concurrent_sessions по
# лестнице auto_tiers. Ниже самого нижнего порога держим 1 сессию-разведчик,
# чтобы токен мог «заработать» себе повышение и не застрял в нуле.
AUTO_TIERS_DEFAULT: list[dict] = [
    {"usd": 20.0, "servers": 10},
    {"usd": 30.0, "servers": 12},
]
AUTO_FLOOR_SERVERS = 1

def token_concurrency_mode(token: Optional[dict]) -> str:
    return "auto" if (token or {}).get("concurrency_mode") == "auto" else "manual"

def token_auto_tiers(token: Optional[dict]) -> list[dict]:
    raw = (token or {}).get("auto_tiers")
    tiers: list[dict] = []
    if isinstance(raw, list) and raw:
        for it in raw:
            try:
                tiers.append({"usd": float(it["usd"]), "servers": int(it["servers"])})
            except (KeyError, TypeError, ValueError):
                continue
    if not tiers:
        tiers = [dict(t) for t in AUTO_TIERS_DEFAULT]
    tiers.sort(key=lambda t: t["usd"])
    return tiers

def auto_cap_for_profit(tiers: list[dict], usd_per_hour: float) -> int:
    """Сколько серверов положено при заданном $/час по лестнице. Берём самый
    высокий порог, который пробит; ниже нижнего порога — пол (1 сессия)."""
    chosen = AUTO_FLOOR_SERVERS
    for tier in sorted(tiers, key=lambda t: t["usd"]):
        if usd_per_hour >= tier["usd"]:
            chosen = int(tier["servers"])
    return max(0, chosen)

async def set_token_concurrency_mode(symbol_mexc: str, mode: str) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"concurrency_mode": "auto" if mode == "auto" else "manual"}},
    )

def token_auto_fallback_cap(token: Optional[dict]) -> int:
    """Константа, на которую авто-режим откатывается, когда по токену нет статы
    за час (нет нормальных сессий). Это ручной лимит, который стоял в момент
    включения авто. Если не зафиксирован — дефолт."""
    raw = (token or {}).get("auto_fallback_cap")
    if raw is None:
        return DEFAULT_TOKEN_MAX_CONCURRENT
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_TOKEN_MAX_CONCURRENT

async def set_token_auto_fallback_cap(symbol_mexc: str, n: int) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"auto_fallback_cap": max(0, int(n))}},
    )

# Динамический максимум объёма: если включён, position_max_usd в конфиге сессии
# перебивается на dyn_max_solo_usd, когда по токену прямо сейчас крутится ровно
# один сервер, и на dyn_max_base_usd — во всех остальных случаях. Если флаг
# выключен — берётся значение из default_config токена как обычно.
def token_dynamic_max_enabled(token: Optional[dict]) -> bool:
    return bool((token or {}).get("dyn_max_enabled"))

def token_dynamic_max_base(token: Optional[dict]) -> Optional[float]:
    raw = (token or {}).get("dyn_max_base_usd")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None

def token_dynamic_max_solo(token: Optional[dict]) -> Optional[float]:
    raw = (token or {}).get("dyn_max_solo_usd")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None

async def set_token_dynamic_max_enabled(symbol_mexc: str, enabled: bool) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"dyn_max_enabled": bool(enabled)}},
    )

async def set_token_dynamic_max_base(symbol_mexc: str, usd: float) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"dyn_max_base_usd": max(0.0, float(usd))}},
    )

async def set_token_dynamic_max_solo(symbol_mexc: str, usd: float) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"dyn_max_solo_usd": max(0.0, float(usd))}},
    )


async def set_token_auto_tiers(symbol_mexc: str, tiers: list[dict]) -> None:
    clean = []
    for it in tiers:
        try:
            clean.append({"usd": float(it["usd"]), "servers": max(0, int(it["servers"]))})
        except (KeyError, TypeError, ValueError):
            continue
    clean.sort(key=lambda t: t["usd"])
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {"auto_tiers": clean}},
    )

async def list_tokens(enabled_only: bool = True) -> list[dict]:
    q = {"enabled": True} if enabled_only else {}
    return [t async for t in dbmod.get_db().tokens.find(q)]

async def get_token(symbol_mexc: str) -> Optional[dict]:
    return await dbmod.get_db().tokens.find_one({"symbol_mexc": symbol_mexc})

async def delete_token(symbol_mexc: str) -> None:
    await dbmod.get_db().tokens.delete_one({"symbol_mexc": symbol_mexc})

async def set_token_enabled(symbol_mexc: str, enabled: bool) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc}, {"$set": {"enabled": bool(enabled)}}
    )

async def update_token_config(symbol_mexc: str, config: dict) -> None:
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc}, {"$set": {"default_config": config}}
    )

TOKEN_TRADING_EDITABLE = {
    "cooldown_after_fail_sec": int,
    "cooldown_after_fail_max_sec": float,
    "cooldown_after_stop_sec": int,
    "cooldown_after_stop_max_sec": float,
    "position_min_usd": float,
    "position_max_usd": float,
    # Жёсткий потолок паузы между сделками (сек, 0 = без ограничения).
    "max_delay_sec": int,
    # Окно спреда MEXC для входа, в ТИКАХ. Вход разрешён, когда
    # mexc_min_spread_ticks <= спред_в_тиках <= mexc_max_spread_ticks.
    # Для монеты с tick_size=0.01: min=1/max=5 → спред 0.01..0.05.
    "mexc_min_spread_ticks": int,
    "mexc_max_spread_ticks": int,
}

async def update_token_trading_field(symbol_mexc: str, field: str, value: Any) -> None:
    if field not in TOKEN_TRADING_EDITABLE:
        raise ValueError(f"field {field!r} is not editable")
    await dbmod.get_db().tokens.update_one(
        {"symbol_mexc": symbol_mexc},
        {"$set": {f"default_config.trading.{field}": value}},
    )

async def add_server(host: str, port: int, user: str, password: str) -> None:
    await dbmod.get_db().servers.update_one(
        {"host": host, "port": port, "user": user},
        {"$set": {
            "host": host, "port": port, "user": user, "password": password,
            "enabled": True, "status": "idle",
        }},
        upsert=True,
    )

async def list_servers(enabled_only: bool = True) -> list[dict]:
    q = {"enabled": True} if enabled_only else {}
    return [s async for s in dbmod.get_db().servers.find(q)]

async def get_server(host: str) -> Optional[dict]:
    return await dbmod.get_db().servers.find_one({"host": host})

async def delete_server(host: str) -> None:
    await dbmod.get_db().servers.delete_one({"host": host})

async def update_server(host: str, **fields: Any) -> None:
    await dbmod.get_db().servers.update_one({"host": host}, {"$set": fields})

async def create_session(doc: dict) -> dict:
    doc["created_at"] = time.time()
    doc["status"] = "queued"
    doc.setdefault("server_host", "")
    doc.setdefault("pnl_accumulated", 0.0)
    doc.setdefault("last_pnl_total", 0.0)
    doc.setdefault("last_trades_script", 0)
    doc.setdefault("trade_count_total", 0)
    doc.setdefault("trade_count_carryover", 0)
    doc.setdefault("trade_events_recent", [])
    doc.setdefault("restart_count", 0)
    result = await dbmod.get_db().sessions.insert_one(doc)
    doc["_id"] = result.inserted_id
    return doc

async def get_session(session_id: Any) -> Optional[dict]:
    return await dbmod.get_db().sessions.find_one({"_id": session_id})

async def list_sessions_by_status(*statuses: str) -> list[dict]:
    return [s async for s in dbmod.get_db().sessions.find({"status": {"$in": list(statuses)}})]

async def list_user_active_sessions(user_id: int) -> list[dict]:
    return [s async for s in dbmod.get_db().sessions.find(
        {"user_id": user_id, "status": {"$in": list(ACTIVE_SESSION_STATUSES)}}
    )]

async def session_queue_position(session: dict) -> tuple[int, int]:
    """Место альта-сессии в общей очереди (FIFO по created_at) и размер очереди.
    Возвращает (pos, total): pos = сколько queued/claiming-сессий стоят не позже
    этой (включая её) → её порядковый номер; total = всего в очереди. Это та же
    сортировка, что у claim_next_queued_session (created_at ↑); пер-токенные
    лимиты могут чуть сдвигать факт, поэтому значение приблизительное."""
    db = dbmod.get_db()
    base = {"kind": {"$ne": "btc"}, "status": {"$in": ["queued", "claiming"]}}
    created = float(session.get("created_at") or 0)
    total = await db.sessions.count_documents(base)
    ahead = await db.sessions.count_documents({**base, "created_at": {"$lte": created}})
    return max(1, ahead), max(total, ahead)

async def list_account_active_sessions(user_id: int, account_idx: int) -> list[dict]:
    return [s async for s in dbmod.get_db().sessions.find(
        {"user_id": user_id, "account_idx": account_idx,
         "status": {"$in": list(ACTIVE_SESSION_STATUSES)}}
    )]

async def has_active_session_for_token(user_id: int, account_idx: int, symbol: str) -> bool:
    n = await dbmod.get_db().sessions.count_documents({
        "user_id": user_id,
        "account_idx": account_idx,
        "symbol_mexc": symbol,
        "status": {"$in": list(ACTIVE_SESSION_STATUSES)},
    })
    return n > 0

async def count_active_sessions(user_id: int) -> int:
    return await dbmod.get_db().sessions.count_documents(
        {"user_id": user_id, "status": {"$in": list(ACTIVE_SESSION_STATUSES)}}
    )

async def update_session(session_id: Any, **fields: Any) -> None:
    await dbmod.get_db().sessions.update_one({"_id": session_id}, {"$set": fields})

FINALIZE_LOCK_STALE_SEC = 300  # если finalize упал не завершившись —
# за это время лок можно перехватить, иначе сессия «зависает» в trading

async def try_lock_session_for_finalize(session_id: Any) -> bool:
    """Лок с самозалечиванием: перехватываем, если finalizing либо не стоит,
    либо стоит дольше FINALIZE_LOCK_STALE_SEC (предыдущая финализация упала
    между claim_session_finalize и dao.finish_session — сессия осталась в
    status='trading' навсегда, кнопки стопа возвращали «уже завершается»)."""
    now = time.time()
    stale_before = now - FINALIZE_LOCK_STALE_SEC
    doc = await dbmod.get_db().sessions.find_one_and_update(
        {"_id": session_id, "status": "trading",
         "$or": [
             {"finalizing": {"$ne": True}},
             {"finalizing_at": {"$lt": stale_before}},
             {"finalizing_at": {"$exists": False}, "finalizing": True},
         ]},
        {"$set": {"finalizing": True, "finalizing_at": now}},
    )
    return doc is not None

async def claim_session_finalize(session_id: Any) -> bool:
    """Атомарно «застолбить» финализацию сессии — единственная защита от двойного
    расчёта. Возвращает True ровно ОДИН раз за всю жизнь сессии (первый вызов);
    при повторных (двойной стоп, гонка админ-стопа с планировщиком, статус не
    'trading' и потому старый лок не сработал) возвращает False.

    Нужно, потому что finish_session() при повторном входе повторно делал возврат
    залога adjust_deposit(free_delta=+refund, frozen_delta=-freeze): deposit_frozen
    уходил в минус, а deposit_free задваивал возврат. Старый try_lock_session_for_finalize
    закрывал только статус 'trading', поэтому терминирование из sleeping/queued/
    awaiting_approval и часть путей планировщика оставались без защиты."""
    doc = await dbmod.get_db().sessions.find_one_and_update(
        {"_id": session_id, "finalized": {"$ne": True}},
        {"$set": {"finalized": True, "finalized_at": time.time()}},
    )
    return doc is not None

async def finish_session(session_id: Any, status: str, final_balance: float,
                         reason: str = "") -> Optional[dict]:
    fields = {
        "status": status,
        "current_balance": final_balance,
        "finished_at": time.time(),
    }
    # Причину финализации сохраняем в документ сессии: по ней (вместе со
    # stop_requested_by_user_id) сводка по токенам отличает «нормальный» стоп
    # (юзер/админ) от авто-стопа по ошибке. Раньше reason жил только в
    # уведомлении и нигде не персистился.
    if reason:
        fields["finish_reason"] = reason
    doc = await dbmod.get_db().sessions.find_one_and_update(
        {"_id": session_id},
        {"$set": fields},
    )
    return doc

_ARCHIVE_STATUSES = ("finished", "stopped", "risk", "blocked")

def _archive_query(kind: Optional[str] = None) -> dict:
    q: dict = {"status": {"$in": list(_ARCHIVE_STATUSES)}}
    if kind == "btc":
        q["kind"] = "btc"
    elif kind == "alt":
        q["kind"] = {"$ne": "btc"}
    return q

async def list_archived_sessions(kind: Optional[str] = None,
                                  limit: int = 8, skip: int = 0) -> list[dict]:
    cur = (dbmod.get_db().sessions.find(_archive_query(kind))
           .sort("finished_at", -1).skip(int(skip)).limit(int(limit)))
    return [s async for s in cur]

async def count_archived_sessions(kind: Optional[str] = None) -> int:
    return await dbmod.get_db().sessions.count_documents(_archive_query(kind))

async def list_finished_recent(since_ts: float) -> list[dict]:
    return [s async for s in dbmod.get_db().sessions.find(
        {"status": "finished", "finished_at": {"$gte": since_ts}}
    )]

async def list_sessions_recent_window(since_ts: float) -> list[dict]:
    query = {
        "$or": [
            {"created_at": {"$gte": since_ts}},
            {"finished_at": {"$gte": since_ts}},
            {"last_log_at": {"$gte": since_ts}},
        ]
    }
    return [s async for s in dbmod.get_db().sessions.find(query)]

async def list_sessions_since(since_ts: float) -> list[dict]:
    """Сессии, активные/созданные/завершённые в окне. При since_ts <= 0 —
    все сессии (для отчёта «за всё время»). Используется в админ-отчёте.
    Тестовые сессии (is_test) исключаем — у них своя статистика и они не
    относятся к заработку пользователей."""
    not_test = {"is_test": {"$ne": True}}
    if since_ts <= 0:
        cur = dbmod.get_db().sessions.find(not_test)
    else:
        cur = dbmod.get_db().sessions.find({
            **not_test,
            "$or": [
                {"created_at": {"$gte": since_ts}},
                {"finished_at": {"$gte": since_ts}},
                {"last_log_at": {"$gte": since_ts}},
            ]
        })
    return [s async for s in cur]

# ── Тестовая торговля ─────────────────────────────────────────────────────
# Тест-аккаунты живут в той же коллекции accounts под служебным user_id, чтобы
# весь scheduler/config-пайплайн (get_account, build_config, старт/стоп/финиш)
# работал без изменений. Сессии помечаются is_test и идут с freeze_amount=0,
# поэтому депозитная/реферальная логика их не касается.
TEST_USER_ID = -1


async def ensure_test_user() -> None:
    """Служебный документ пользователя под TEST_USER_ID. Нужен, потому что
    _start_session и notify-пути планировщика читают get_user(session.user_id):
    без него get_user(-1)=None и тест-сессия не стартует (вечно бунсится в
    очереди). notifications=False — чтобы notify-хелперы выходили рано."""
    await dbmod.get_db().users.update_one(
        {"user_id": TEST_USER_ID},
        {"$setOnInsert": {
            "user_id": TEST_USER_ID,
            "username": "test_trading",
            "full_name": "Тестовая торговля",
            "lang": "ru",
            "status": "approved",
            "notifications": False,
            "deposit_free": 0.0,
            "deposit_frozen": 0.0,
            "free_stops_used": 0,
            "free_stops_granted": 0,
            "created_at": time.time(),
        }},
        upsert=True,
    )


async def list_test_accounts() -> list[dict]:
    return [a async for a in dbmod.get_db().accounts.find(
        {"user_id": TEST_USER_ID, "is_test": True}).sort("idx", 1)]


async def get_test_account(idx: int) -> Optional[dict]:
    return await dbmod.get_db().accounts.find_one(
        {"user_id": TEST_USER_ID, "idx": int(idx), "is_test": True})


async def create_test_account(*, name: str, web_cookie: str,
                              symbol_mexc: str = "", leverage: int = 0,
                              taker_fee: float = 0.0) -> dict:
    await ensure_test_user()
    db = dbmod.get_db()
    last = await db.accounts.find_one(
        {"user_id": TEST_USER_ID}, sort=[("idx", -1)])
    idx = (int(last["idx"]) + 1) if last and last.get("idx") is not None else 0
    doc = {
        "user_id": TEST_USER_ID,
        "idx": idx,
        "is_test": True,
        "name": name,
        "web_cookie": web_cookie,
        "symbol_mexc": symbol_mexc,
        "leverage": int(leverage or 0),
        "taker_fee": float(taker_fee or 0.0),
        "status": "free",
        "balance": 0.0,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    await db.accounts.insert_one(doc)
    return doc


async def update_test_account(idx: int, **fields: Any) -> None:
    fields["updated_at"] = time.time()
    await dbmod.get_db().accounts.update_one(
        {"user_id": TEST_USER_ID, "idx": int(idx), "is_test": True},
        {"$set": fields})


async def delete_test_account(idx: int) -> None:
    await dbmod.get_db().accounts.delete_one(
        {"user_id": TEST_USER_ID, "idx": int(idx), "is_test": True})


async def list_test_sessions(*, active_only: bool = False) -> list[dict]:
    q: dict[str, Any] = {"is_test": True}
    if active_only:
        q["status"] = {"$in": list(ACTIVE_SESSION_STATUSES)}
    return [s async for s in dbmod.get_db().sessions.find(q)]


async def test_account_active_session(idx: int) -> Optional[dict]:
    return await dbmod.get_db().sessions.find_one({
        "is_test": True, "account_idx": int(idx),
        "status": {"$in": list(ACTIVE_SESSION_STATUSES)},
    })


async def latest_test_session(idx: int) -> Optional[dict]:
    """Самая свежая тест-сессия аккаунта (любого статуса) — для просмотра логов
    уже остановленной сессии, пока сервер ещё хранит файл лога."""
    return await dbmod.get_db().sessions.find_one(
        {"is_test": True, "account_idx": int(idx)},
        sort=[("created_at", -1)],
    )


async def test_active_seconds(window_sec: int) -> dict[str, float]:
    """Сколько РЕАЛЬНО торговал каждый тест-аккаунт за окно — для расчёта $/час.
    Время считаем по сессиям (first_started_at..finished_at/now) за вычетом
    плановых простоев (paused_total_sec), обрезая на границу окна. Ключ —
    account_name (он же стабильный test_account в БД сделок). 0 = всё время."""
    now = time.time()
    floor = (now - window_sec) if window_sec > 0 else 0.0
    out: dict[str, float] = {}
    async for s in dbmod.get_db().sessions.find({"is_test": True}):
        name = s.get("account_name")
        if not name:
            continue
        start = float(s.get("first_started_at") or s.get("started_at") or 0)
        if start <= 0:
            continue
        end = float(s.get("finished_at") or now)
        if end <= floor:
            continue
        eff_start = max(start, floor)
        dur = end - eff_start - float(s.get("paused_total_sec") or 0)
        if dur > 0:
            out[name] = out.get(name, 0.0) + dur
    return out


async def token_load() -> dict[str, int]:
    """Сколько alt-сессий РЕАЛЬНО ждут в очереди по каждому токену.
    Считаем только status='queued' (kind!=btc): 'claiming' — это уже захваченная
    сервером сессия, она секунды как стартует и в очереди фактически не стоит;
    раньше её учёт раздувал показанную пользователю очередь («слишком много»)."""
    pipeline = [
        {"$match": {"status": "queued", "kind": {"$ne": "btc"}}},
        {"$group": {"_id": "$symbol_mexc", "n": {"$sum": 1}}},
    ]
    out = {}
    async for row in dbmod.get_db().sessions.aggregate(pipeline):
        out[row["_id"]] = row["n"]
    return out

async def token_session_counts() -> dict[str, dict[str, int]]:
    """Для каждого alt-токена: сколько сессий в очереди (queued) и сколько
    сейчас торгуют (trading). Для админ-статистики в списке «Токены».
    'claiming' не считаем очередью — она вот-вот станет trading (см. token_load)."""
    pipeline = [
        {"$match": {"kind": {"$ne": "btc"},
                    "status": {"$in": ["queued", "claiming", "trading"]}}},
        {"$group": {"_id": "$symbol_mexc",
                    "queued": {"$sum": {"$cond": [
                        {"$eq": ["$status", "queued"]}, 1, 0]}},
                    "trading": {"$sum": {"$cond": [
                        {"$eq": ["$status", "trading"]}, 1, 0]}}}},
    ]
    out: dict[str, dict[str, int]] = {}
    async for row in dbmod.get_db().sessions.aggregate(pipeline):
        out[row["_id"]] = {"queued": int(row.get("queued") or 0),
                           "trading": int(row.get("trading") or 0)}
    return out

async def _cumulative_pnl_by_token() -> dict[str, Any]:
    """Накопленный realized-PNL (pnl_accumulated + last_pnl_total) по всем сессиям,
    сгруппированный по токену, + общий итог. База для оконного «реального» профита:
    профит за окно = G(сейчас) − G(начало окна)."""
    pipeline = [
        {"$group": {"_id": "$symbol_mexc", "g": {"$sum": {"$add": [
            {"$ifNull": ["$pnl_accumulated", 0]},
            {"$ifNull": ["$last_pnl_total", 0]},
        ]}}}},
    ]
    by_token: dict[str, float] = {}
    total = 0.0
    async for row in dbmod.get_db().sessions.aggregate(pipeline):
        sym = row.get("_id") or "—"
        g = float(row.get("g") or 0.0)
        by_token[sym] = g
        total += g
    return {"by_token": by_token, "total": total}

_PROFIT_SNAPSHOT_RETENTION_SEC = 8 * 86400

async def record_profit_snapshot() -> None:
    """Снимок накопленного PNL по токенам — для расчёта реального профита за окно."""
    snap = await _cumulative_pnl_by_token()
    now = time.time()
    await dbmod.get_db().profit_snapshots.insert_one(
        {"ts": now, "total": snap["total"], "by_token": snap["by_token"]}
    )
    await dbmod.get_db().profit_snapshots.delete_many(
        {"ts": {"$lt": now - _PROFIT_SNAPSHOT_RETENTION_SEC}}
    )

async def get_profit_window(window_sec: float) -> Optional[dict]:
    """Реальный профит за последние window_sec: разница накопленного PNL сейчас и
    в снапшоте на начало окна. Возвращает None, если снапшотов ещё нет.
    exact=False — истории меньше окна (берём самый ранний снапшот), coverage_sec
    показывает фактически покрытый интервал."""
    now = time.time()
    cur = await _cumulative_pnl_by_token()
    base = await dbmod.get_db().profit_snapshots.find_one(
        {"ts": {"$lte": now - window_sec}}, sort=[("ts", -1)]
    )
    exact = True
    if not base:
        base = await dbmod.get_db().profit_snapshots.find_one({}, sort=[("ts", 1)])
        exact = False
    if not base:
        return None
    base_by = base.get("by_token") or {}
    by_token = {sym: g - float(base_by.get(sym, 0.0))
                for sym, g in cur["by_token"].items()}
    return {
        "by_token": by_token,
        "total": cur["total"] - float(base.get("total") or 0.0),
        "coverage_sec": max(0.0, now - float(base.get("ts") or now)),
        "exact": exact,
    }

async def pick_next_queued_session() -> Optional[dict]:
    return await dbmod.get_db().sessions.find_one(
        {"status": "queued", "kind": {"$ne": "btc"}},
        sort=[("created_at", 1)],
    )

def _session_is_normal(s: dict) -> bool:
    """«Нормальная» сессия для сводки по токенам: цель достигнута (finished),
    ещё торгует (trading) или остановлена человеком — юзером или админом. Авто-
    стопы по ошибке (token expired, POS-FREQ, leverage, throttle, kill-switch,
    script dead, balance…) и статусы risk/blocked НЕ считаем."""
    status = s.get("status")
    if status in ("trading", "finished"):
        return True
    if status == "stopped":
        if s.get("stop_requested_by_user_id"):
            return True
        reason = (s.get("finish_reason") or "").lower()
        return "stopped by user" in reason or "stopped by admin" in reason
    return False


async def avg_normal_session_pnl_last_hour(window_sec: float = 3600.0) -> dict[str, dict]:
    """Сводка по токенам за последний час. Берём СДЕЛКИ за последний час (из
    локальной истории), оставляем только те, что принадлежат «нормальным» сессиям
    (см. _session_is_normal — статус берём из Mongo), суммируем их PnL по токену и
    делим на число таких нормальных сессий — «средняя за час». Сделки сессий,
    завершившихся по ошибке (risk/blocked, авто-стопы), не считаем. Возвращает
    {symbol: {avg, pnl, sessions}}."""
    from ..services import trades as trades_svc
    from bson import ObjectId

    rows = await trades_svc.session_trade_pnl_last_hour(window_sec)
    if not rows:
        return {}

    # Какие сессии «нормальные» — выясняем разом по Mongo. session_id в истории —
    # это строковый _id сессии бота.
    sid_strs = {r[0] for r in rows if r[0]}
    oids = []
    for s in sid_strs:
        try:
            oids.append(ObjectId(s))
        except Exception:
            continue
    normal_ids: set[str] = set()
    if oids:
        async for doc in dbmod.get_db().sessions.find(
            {"_id": {"$in": oids}}, {"status": 1, "stop_requested_by_user_id": 1,
                                     "finish_reason": 1, "is_test": 1}):
            if doc.get("is_test"):
                continue
            if _session_is_normal(doc):
                normal_ids.add(str(doc["_id"]))

    agg: dict[str, dict] = {}
    for sid, sym, pnl_sum in rows:
        if sid not in normal_ids:
            continue
        sym = sym or "?"
        d = agg.setdefault(sym, {"pnl": 0.0, "sessions": set()})
        d["pnl"] += float(pnl_sum)
        d["sessions"].add(sid)

    out: dict[str, dict] = {}
    for sym, d in agg.items():
        n = len(d["sessions"])
        out[sym] = {"pnl": d["pnl"], "sessions": n,
                    "avg": (d["pnl"] / n) if n else 0.0}
    return out


async def refresh_token_hour_summary(window_sec: float = 3600.0) -> dict[str, dict]:
    """Пересчитывает сводку по токенам за час и кладёт снапшот в settings —
    чтобы экран статистики и авто-лимит показывали стабильное значение,
    обновляемое раз в 5 минут, а не «плавающее» на каждое открытие."""
    by_token = await avg_normal_session_pnl_last_hour(window_sec)
    await set_setting("token_hour_summary",
                      {"ts": time.time(), "by_token": by_token})
    return by_token


async def get_token_hour_summary() -> dict[str, dict]:
    """Последний снапшот сводки по токенам за час ({symbol: {avg, pnl,
    sessions}}). Пустой dict, если снапшот ещё не считался."""
    doc = await get_setting("token_hour_summary", {}) or {}
    return doc.get("by_token") or {}


async def active_token_counts(stale_before: float) -> dict[str, int]:
    """Сколько сессий каждого alt-токена сейчас занимают слот: trading +
    свежий claiming (протухший claiming не считаем — он будет переназначен)."""
    pipeline = [
        {"$match": {"kind": {"$ne": "btc"}, "$or": [
            {"status": "trading"},
            {"status": "claiming", "claimed_at": {"$gte": stale_before}},
        ]}},
        {"$group": {"_id": "$symbol_mexc", "n": {"$sum": 1}}},
    ]
    out: dict[str, int] = {}
    async for row in dbmod.get_db().sessions.aggregate(pipeline):
        out[row["_id"]] = row["n"]
    return out

async def claim_next_queued_session(host: str, stale_claim_sec: float = 60.0) -> Optional[dict]:
    from pymongo import ReturnDocument
    now = time.time()
    stale_before = now - stale_claim_sec

    # Токены, у которых лимит одновременных сессий уже исчерпан, пропускаем —
    # их queued-сессии остаются ждать в очереди, берём следующую подходящую.
    counts = await active_token_counts(stale_before)
    all_tokens = await list_tokens(enabled_only=False)
    caps = {t.get("symbol_mexc"): token_concurrency_cap(t) for t in all_tokens}
    # cap == 0 → прокрут остановлен: токен серверам не отдаём, сессии ждут.
    blocked: list[str] = [sym for sym, cap in caps.items() if cap == 0]
    if counts:
        for sym, n in counts.items():
            cap = caps.get(sym, DEFAULT_TOKEN_MAX_CONCURRENT)
            if cap > 0 and n >= cap:
                blocked.append(sym)

    conds: list[dict] = [
        {"kind": {"$ne": "btc"}},
        {"$or": [
            {"status": "queued"},
            {"status": "claiming", "claimed_at": {"$lt": stale_before}},
        ]},
    ]
    if blocked:
        conds.append({"symbol_mexc": {"$nin": blocked}})

    return await dbmod.get_db().sessions.find_one_and_update(
        {"$and": conds},
        {"$set": {"status": "claiming", "server_host": host, "claimed_at": now}},
        sort=[("created_at", 1)],
        return_document=ReturnDocument.AFTER,
    )

async def release_claimed_session(session_id: Any) -> None:
    await dbmod.get_db().sessions.update_one(
        {"_id": session_id, "status": "claiming"},
        {"$set": {"status": "queued", "server_host": ""}, "$unset": {"claimed_at": ""}},
    )

async def hosts_with_active_session() -> set[str]:
    out: set[str] = set()
    async for s in dbmod.get_db().sessions.find(
        {"status": {"$in": ["trading", "claiming"]}}, {"server_host": 1}
    ):
        host = s.get("server_host") or ""
        if host:
            out.add(host)
    return out

async def claim_next_queued_btc_session(host: str, stale_claim_sec: float = 60.0) -> Optional[dict]:
    from pymongo import ReturnDocument
    stale_before = time.time() - stale_claim_sec
    return await dbmod.get_db().sessions.find_one_and_update(
        {"kind": "btc", "$or": [
            {"status": "queued", "admin_started": True},
            {"status": "claiming", "admin_started": True,
             "claimed_at": {"$lt": stale_before}},
        ]},
        {"$set": {"status": "claiming", "server_host": host, "claimed_at": time.time()}},
        sort=[("created_at", 1)],
        return_document=ReturnDocument.AFTER,
    )

async def admin_start_btc_session(session_id: Any) -> bool:
    res = await dbmod.get_db().sessions.update_one(
        {"_id": session_id, "kind": "btc", "status": "queued"},
        {"$set": {"admin_started": True}},
    )
    return res.modified_count > 0

async def bitok_hosts_with_active_session() -> set[str]:
    out: set[str] = set()
    async for s in dbmod.get_db().sessions.find(
        {"kind": "btc", "status": {"$in": ["trading", "claiming"]}},
        {"server_host": 1},
    ):
        host = s.get("server_host") or ""
        if host:
            out.add(host)
    return out

async def has_active_btc_session_for_account(user_id: int, account_idx: int) -> bool:
    n = await dbmod.get_db().sessions.count_documents({
        "user_id": user_id,
        "account_idx": account_idx,
        "kind": "btc",
        "status": {"$in": list(ACTIVE_SESSION_STATUSES)},
    })
    return n > 0

async def btc_queue_size() -> int:
    return await dbmod.get_db().sessions.count_documents(
        {"kind": "btc", "status": {"$in": ["queued", "claiming"]}}
    )

async def list_sleeping_btc_due(now_ts: float) -> list[dict]:
    cur = dbmod.get_db().sessions.find(
        {"kind": "btc", "status": "sleeping",
         "wake_at": {"$lte": now_ts}},
    )
    return [s async for s in cur]

async def wake_sleeping_btc_session(session_id: Any) -> None:
    await dbmod.get_db().sessions.update_one(
        {"_id": session_id, "status": "sleeping"},
        {"$set": {
            "status": "queued",
            "admin_started": True,
            "probing_done": False,
            "probe_trades": [],
            "probe_started_at": 0.0,
            "battle_batch_index": 0,
            "battle_batch_start_trade_idx": 0,
            "server_host": "",
            "pid": 0,
            "remote_log": "",
            "claimed_at": 0.0,
            "wake_at": 0.0,
        }},
    )

async def create_deposit(user_id: int, amount_requested: float, amount_exact: float,
                         wallet: str, expires_at: float) -> dict:
    doc = {
        "user_id": user_id,
        "amount_requested": amount_requested,
        "amount_exact": amount_exact,
        "wallet": wallet,
        "status": "pending",
        "created_at": time.time(),
        "expires_at": expires_at,
        "tx_hash": "",
    }
    res = await dbmod.get_db().deposits.insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc

async def set_deposit_sheet_row(deposit_id: Any, sheet_row: int) -> None:
    await dbmod.get_db().deposits.update_one(
        {"_id": deposit_id}, {"$set": {"sheet_row": int(sheet_row)}}
    )

async def list_pending_deposits() -> list[dict]:
    return [d async for d in dbmod.get_db().deposits.find({"status": "pending"})]

async def get_user_pending_deposit(user_id: int) -> Optional[dict]:
    return await dbmod.get_db().deposits.find_one(
        {"user_id": user_id, "status": "pending"},
        sort=[("created_at", -1)],
    )

async def mark_deposit_paid(deposit_id: Any, tx_hash: str) -> None:
    await dbmod.get_db().deposits.update_one(
        {"_id": deposit_id}, {"$set": {"status": "paid", "tx_hash": tx_hash}}
    )

async def mark_deposit_expired(deposit_id: Any) -> None:
    await dbmod.get_db().deposits.update_one(
        {"_id": deposit_id}, {"$set": {"status": "expired"}}
    )

async def get_setting(key: str, default: Any = None) -> Any:
    doc = await dbmod.get_db().settings.find_one({"key": key})
    return doc["value"] if doc else default

async def set_setting(key: str, value: Any) -> None:
    await dbmod.get_db().settings.update_one(
        {"key": key}, {"$set": {"key": key, "value": value}}, upsert=True
    )

async def get_wallet() -> str:
    return await get_setting("wallet", "") or ""

async def set_wallet(addr: str) -> None:
    await set_setting("wallet", addr)

async def get_stats_multiplier() -> float:
    return float(await get_setting("stats_multiplier", 1.0) or 1.0)

async def set_stats_multiplier(m: float) -> None:
    await set_setting("stats_multiplier", m)

async def get_stop_price() -> float:
    value = await get_setting("stop_price", None)
    return 30.0 if value is None else float(value)

async def set_stop_price(value: float) -> None:
    await set_setting("stop_price", float(value))

async def get_max_balance_target_delta() -> float:
    from ..config import settings
    return float(await get_setting("max_balance_target_delta",
                                    settings.max_balance_target_delta)
                 or settings.max_balance_target_delta)

async def set_max_balance_target_delta(value: float) -> None:
    await set_setting("max_balance_target_delta", float(value))

async def get_max_trades_target() -> int:
    from ..config import settings
    return int(await get_setting("max_trades_target", settings.max_trades_target)
               or settings.max_trades_target)

async def set_max_trades_target(value: int) -> None:
    await set_setting("max_trades_target", int(value))

async def get_token_help_url() -> str:
    """Ссылка для кнопки «Что выбрать» в флоу выбора токена. Пусто = кнопки нет."""
    return str(await get_setting("token_help_url", "") or "")

async def set_token_help_url(url: str) -> None:
    await set_setting("token_help_url", str(url or "").strip())

async def get_session_max_run_min() -> int:
    """Глобальный лимит времени прокрута сессии, минуты. 0 = без лимита."""
    return max(0, int(await get_setting("session_max_run_min", 0) or 0))

async def set_session_max_run_min(value: int) -> None:
    await set_setting("session_max_run_min", max(0, int(value)))

async def get_server_reboot_interval_min() -> int:
    """Интервал планового ребута сервера, минуты. 0 = выключено (дефолт 180 = 3ч)."""
    return max(0, int(await get_setting("server_reboot_interval_min", 180) or 0))

async def set_server_reboot_interval_min(value: int) -> None:
    await set_setting("server_reboot_interval_min", max(0, int(value)))

async def get_trades_retention_min() -> int:
    """Сколько минут храним строки в SQLite-истории сделок. Старше — удаляем
    фоновой чисткой. 0 = не удалять. Дефолт 1440 (24 часа)."""
    return max(0, int(await get_setting("trades_retention_min", 1440) or 0))

async def set_trades_retention_min(value: int) -> None:
    await set_setting("trades_retention_min", max(0, int(value)))

async def get_freeze_per_trade_usd() -> float:
    from ..config import settings
    return float(await get_setting("freeze_per_trade_usd",
                                    settings.freeze_per_trade_usd)
                 or settings.freeze_per_trade_usd)

async def set_freeze_per_trade_usd(value: float) -> None:
    await set_setting("freeze_per_trade_usd", float(value))

async def get_btc_min_leverage() -> int:
    raw = await get_setting("btc_min_leverage", 1)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1

async def set_btc_min_leverage(value: int) -> None:
    await set_setting("btc_min_leverage", max(1, int(value)))

async def get_btc_window_trades() -> int:
    raw = await get_setting("btc_window_trades", 5)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 5

async def set_btc_window_trades(value: int) -> None:
    await set_setting("btc_window_trades", max(1, int(value)))

async def get_btc_window_min_pct() -> float:
    raw = await get_setting("btc_window_min_pct", 25.0)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 25.0

async def set_btc_window_min_pct(value: float) -> None:
    await set_setting("btc_window_min_pct", float(value))

async def get_btc_mode() -> str:
    raw = await get_setting("btc_mode", "imbalance")
    return "interval" if str(raw) == "interval" else "imbalance"

async def set_btc_mode(value: str) -> None:
    await set_setting("btc_mode",
                      "interval" if str(value) == "interval" else "imbalance")

async def get_btc_trade_interval_sec() -> int:
    raw = await get_setting("btc_trade_interval_sec", 300)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 300

async def set_btc_trade_interval_sec(value: int) -> None:
    await set_setting("btc_trade_interval_sec", max(0, int(value)))

async def get_btc_trade_interval_jitter_sec() -> int:
    raw = await get_setting("btc_trade_interval_jitter_sec", 50)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 50

async def set_btc_trade_interval_jitter_sec(value: int) -> None:
    await set_setting("btc_trade_interval_jitter_sec", max(0, int(value)))

async def get_btc_imbalance_ratio() -> float:
    raw = await get_setting("btc_imbalance_ratio", 4.0)
    try:
        return max(1.0, float(raw))
    except (TypeError, ValueError):
        return 4.0

async def set_btc_imbalance_ratio(value: float) -> None:
    await set_setting("btc_imbalance_ratio", max(1.0, float(value)))

async def get_btc_sustained_ratio() -> float:
    raw = await get_setting("btc_sustained_ratio", 2.0)
    try:
        return max(1.0, float(raw))
    except (TypeError, ValueError):
        return 2.0

async def set_btc_sustained_ratio(value: float) -> None:
    await set_setting("btc_sustained_ratio", max(1.0, float(value)))

async def get_btc_sustained_sec() -> int:
    raw = await get_setting("btc_sustained_sec", 15)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 15

async def set_btc_sustained_sec(value: int) -> None:
    await set_setting("btc_sustained_sec", max(0, int(value)))

async def get_btc_sustained_jitter_sec() -> int:
    raw = await get_setting("btc_sustained_jitter_sec", 5)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 5

async def set_btc_sustained_jitter_sec(value: int) -> None:
    await set_setting("btc_sustained_jitter_sec", max(0, int(value)))

async def get_btc_min_strong_side_usd() -> float:
    raw = await get_setting("btc_min_strong_side_usd", 500000.0)
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 500000.0

async def set_btc_min_strong_side_usd(value: float) -> None:
    await set_setting("btc_min_strong_side_usd", max(0.0, float(value)))

async def get_btc_rest_min_sec() -> int:
    raw = await get_setting("btc_rest_min_sec", 10)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 10

async def set_btc_rest_min_sec(value: int) -> None:
    await set_setting("btc_rest_min_sec", max(0, int(value)))

async def get_btc_rest_max_sec() -> int:
    raw = await get_setting("btc_rest_max_sec", 60)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 60

async def set_btc_rest_max_sec(value: int) -> None:
    await set_setting("btc_rest_max_sec", max(1, int(value)))

async def get_btc_test_order_delay_sec() -> int:
    """Задержка (сек) после каждого тестового/префлайт ордера в BTC-флоу —
    чтобы пробные ордера не шли подряд и не ловили риск-контроль биржи."""
    raw = await get_setting("btc_test_order_delay_sec", 3)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 3

async def set_btc_test_order_delay_sec(value: int) -> None:
    await set_setting("btc_test_order_delay_sec", max(0, int(value)))

async def get_btc_sleep_initial_sec() -> int:
    raw = await get_setting("btc_sleep_initial_sec", 60)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 60

async def set_btc_sleep_initial_sec(value: int) -> None:
    await set_setting("btc_sleep_initial_sec", max(1, int(value)))

async def get_btc_sleep_step_up_sec() -> int:
    raw = await get_setting("btc_sleep_step_up_sec", 40)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 40

async def set_btc_sleep_step_up_sec(value: int) -> None:
    await set_setting("btc_sleep_step_up_sec", max(0, int(value)))

async def get_btc_sleep_step_down_sec() -> int:
    raw = await get_setting("btc_sleep_step_down_sec", 40)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 40

async def set_btc_sleep_step_down_sec(value: int) -> None:
    await set_setting("btc_sleep_step_down_sec", max(0, int(value)))

async def get_btc_sleep_success_streak() -> int:
    raw = await get_setting("btc_sleep_success_streak", 5)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 5

async def set_btc_sleep_success_streak(value: int) -> None:
    await set_setting("btc_sleep_success_streak", max(1, int(value)))

async def get_btc_sleep_min_sec() -> int:
    raw = await get_setting("btc_sleep_min_sec", 20)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 20

async def set_btc_sleep_min_sec(value: int) -> None:
    await set_setting("btc_sleep_min_sec", max(1, int(value)))

async def get_btc_collateral_pct() -> float:
    raw = await get_setting("btc_collateral_pct", 40.0)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 40.0

async def set_btc_collateral_pct(value: float) -> None:
    await set_setting("btc_collateral_pct", float(value))

RATE_LIMIT_COOLDOWN_DEFAULT_SEC = 120

async def get_rate_limit_cooldown_sec() -> int:
    return int(await get_setting("rate_limit_cooldown_sec",
                                 RATE_LIMIT_COOLDOWN_DEFAULT_SEC)
               or RATE_LIMIT_COOLDOWN_DEFAULT_SEC)

async def set_rate_limit_cooldown_sec(value: int) -> None:
    await set_setting("rate_limit_cooldown_sec", int(value))

POS_FREQ_DELAY_MIN_DEFAULT_SEC = 60
POS_FREQ_DELAY_MAX_DEFAULT_SEC = 100

async def get_pos_freq_delay_min_sec() -> int:
    return int(await get_setting("pos_freq_delay_min_sec",
                                 POS_FREQ_DELAY_MIN_DEFAULT_SEC)
               or POS_FREQ_DELAY_MIN_DEFAULT_SEC)

async def set_pos_freq_delay_min_sec(value: int) -> None:
    await set_setting("pos_freq_delay_min_sec", int(value))

async def get_pos_freq_delay_max_sec() -> int:
    return int(await get_setting("pos_freq_delay_max_sec",
                                 POS_FREQ_DELAY_MAX_DEFAULT_SEC)
               or POS_FREQ_DELAY_MAX_DEFAULT_SEC)

async def set_pos_freq_delay_max_sec(value: int) -> None:
    await set_setting("pos_freq_delay_max_sec", int(value))

RATE_LIMIT_GRACE_DEFAULT_SEC = 300

async def get_rate_limit_grace_sec() -> int:
    return int(await get_setting("rate_limit_grace_sec",
                                 RATE_LIMIT_GRACE_DEFAULT_SEC)
               or RATE_LIMIT_GRACE_DEFAULT_SEC)

async def set_rate_limit_grace_sec(value: int) -> None:
    await set_setting("rate_limit_grace_sec", int(value))

WARMUP_URL_DEFAULT = (
    "https://www.youtube.com/watch?v=nW3LikcBL68"
    "&list=RDnW3LikcBL68&start_radio=1"
)

async def get_warmup_url() -> str:
    return str(await get_setting("warmup_url", WARMUP_URL_DEFAULT)
               or WARMUP_URL_DEFAULT)

async def set_warmup_url(value: str) -> None:
    await set_setting("warmup_url", str(value))

FREE_STOPS_DEFAULT = 3

async def get_open_registration() -> bool:
    return bool(await get_setting("open_registration", False))

async def set_open_registration(enabled: bool) -> None:
    await set_setting("open_registration", bool(enabled))

import secrets
import string

_CODE_ALPHABET = string.ascii_letters + string.digits
ADMIN_CODE_MAX_USES = 50
USER_REF_DEFAULT_MAX = 50
REF_PERCENT_DEFAULT = 10.0
REF_MIN_WITHDRAW_DEFAULT = 50.0
MAIN_MIN_WITHDRAW_DEFAULT = 10.0

def generate_code(n: int = 16) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(n))

async def create_admin_code(max_uses: int = ADMIN_CODE_MAX_USES) -> dict:
    for _ in range(8):
        code = generate_code(16)
        if not await dbmod.get_db().invite_codes.find_one({"code": code}):
            break
    doc = {
        "code": code,
        "kind": "admin",
        "owner_user_id": None,
        "uses": 0,
        "max_uses": int(max_uses),
        "disabled": False,
        "created_at": time.time(),
    }
    await dbmod.get_db().invite_codes.insert_one(doc)
    return doc

async def list_admin_codes() -> list[dict]:
    return [c async for c in dbmod.get_db().invite_codes.find({"kind": "admin"}).sort("created_at", -1)]

async def disable_invite_code(code: str) -> None:
    await dbmod.get_db().invite_codes.update_one(
        {"code": code}, {"$set": {"disabled": True}}
    )

async def get_invite_code(code: str) -> Optional[dict]:
    return await dbmod.get_db().invite_codes.find_one({"code": code})

async def increment_code_uses(code: str) -> None:
    await dbmod.get_db().invite_codes.update_one(
        {"code": code}, {"$inc": {"uses": 1}}
    )

async def get_or_create_user_ref_code(user_id: int) -> dict:
    existing = await dbmod.get_db().invite_codes.find_one(
        {"kind": "ref", "owner_user_id": user_id, "disabled": {"$ne": True}}
    )
    if existing:
        return existing
    user = await get_user(user_id)
    max_uses = int((user or {}).get("ref_max_invites") or USER_REF_DEFAULT_MAX)
    for _ in range(8):
        code = generate_code(16)
        if not await dbmod.get_db().invite_codes.find_one({"code": code}):
            break
    doc = {
        "code": code,
        "kind": "ref",
        "owner_user_id": user_id,
        "uses": 0,
        "max_uses": max_uses,
        "disabled": False,
        "created_at": time.time(),
    }
    await dbmod.get_db().invite_codes.insert_one(doc)
    return doc

async def reset_user_ref_code(user_id: int) -> dict:
    await dbmod.get_db().invite_codes.update_many(
        {"kind": "ref", "owner_user_id": user_id, "disabled": {"$ne": True}},
        {"$set": {"disabled": True}},
    )
    return await get_or_create_user_ref_code(user_id)

async def set_user_ref_max_invites(user_id: int, max_invites: int) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id}, {"$set": {"ref_max_invites": int(max_invites)}}
    )
    
    await dbmod.get_db().invite_codes.update_many(
        {"kind": "ref", "owner_user_id": user_id, "disabled": {"$ne": True}},
        {"$set": {"max_uses": int(max_invites)}},
    )

async def bump_ref_max_invites_to_at_least(min_value: int = USER_REF_DEFAULT_MAX) -> dict:
    """Всем юзерам, у кого ref_max_invites < min_value (или поле отсутствует),
    ставим ref_max_invites = min_value и синхронизируем max_uses их активных
    реф-кодов. Идемпотентно: повторный запуск ничего лишнего не трогает.
    Возвращает {'users': N, 'codes': M} — сколько документов обновлено."""
    db = dbmod.get_db()
    q = {"$or": [
        {"ref_max_invites": {"$lt": int(min_value)}},
        {"ref_max_invites": {"$exists": False}},
    ]}
    owner_ids = [u["user_id"] async for u in db.users.find(q, {"user_id": 1})]
    res_u = await db.users.update_many(q, {"$set": {"ref_max_invites": int(min_value)}})
    res_c = await db.invite_codes.update_many(
        {"kind": "ref", "owner_user_id": {"$in": owner_ids},
         "disabled": {"$ne": True}, "max_uses": {"$lt": int(min_value)}},
        {"$set": {"max_uses": int(min_value)}},
    )
    return {"users": int(res_u.modified_count or 0),
            "codes": int(res_c.modified_count or 0)}

async def list_token_trading_sessions(symbol_mexc: str) -> list[dict]:
    """Торгующие/захватываемые alt-сессии токена, новейшие — первыми
    (по started_at). Нужно, чтобы при снижении лимита/паузе в очередь уходили
    ПОСЛЕДНИЕ запущенные сессии."""
    cur = dbmod.get_db().sessions.find(
        {"symbol_mexc": symbol_mexc, "kind": {"$ne": "btc"},
         "status": {"$in": ["trading", "claiming"]}},
    )
    out = [s async for s in cur]
    out.sort(key=lambda s: float(s.get("first_started_at")
                                 or s.get("started_at")
                                 or s.get("created_at") or 0),
             reverse=True)
    return out

async def list_token_active_sessions(symbol_mexc: str) -> list[dict]:
    """Все живые alt-сессии токена (queued/claiming/trading/sleeping/awaiting)."""
    return [s async for s in dbmod.get_db().sessions.find(
        {"symbol_mexc": symbol_mexc, "kind": {"$ne": "btc"},
         "status": {"$in": list(ACTIVE_SESSION_STATUSES)}}
    )]

async def create_bonus_code(bonus_amount: float, max_uses: int = 1) -> dict:
    for _ in range(8):
        code = generate_code(16)
        if not await dbmod.get_db().invite_codes.find_one({"code": code}):
            break
    doc = {
        "code": code,
        "kind": "bonus",
        "owner_user_id": None,
        "uses": 0,
        "max_uses": int(max_uses),
        "bonus_amount": float(bonus_amount),
        "disabled": False,
        "created_at": time.time(),
    }
    await dbmod.get_db().invite_codes.insert_one(doc)
    return doc

async def list_bonus_codes() -> list[dict]:
    return [c async for c in dbmod.get_db().invite_codes.find({"kind": "bonus"}).sort("created_at", -1)]

async def create_coupon_code(bonus_amount: float, max_uses: int = 1) -> dict:
    for _ in range(8):
        code = generate_code(16)
        if not await dbmod.get_db().invite_codes.find_one({"code": code}):
            break
    doc = {
        "code": code,
        "kind": "coupon",
        "owner_user_id": None,
        "uses": 0,
        "max_uses": int(max_uses),
        "bonus_amount": float(bonus_amount),
        "disabled": False,
        "created_at": time.time(),
    }
    await dbmod.get_db().invite_codes.insert_one(doc)
    return doc

async def list_coupon_codes() -> list[dict]:
    return [c async for c in dbmod.get_db().invite_codes.find({"kind": "coupon"}).sort("created_at", -1)]

async def redeem_coupon(code: str, user_id: int) -> tuple[bool, str, Optional[dict]]:
    doc = await dbmod.get_db().invite_codes.find_one({"code": code})
    if not doc:
        return False, "not_found", None
    if doc.get("kind") != "coupon":
        return False, "wrong_kind", doc
    if doc.get("disabled"):
        return False, "disabled", doc
    if int(doc.get("uses") or 0) >= int(doc.get("max_uses") or 0):
        return False, "exhausted", doc
    already = await dbmod.get_db().coupon_redemptions.find_one(
        {"code": code, "user_id": int(user_id)}
    )
    if already:
        return False, "already_used", doc
    res = await dbmod.get_db().invite_codes.find_one_and_update(
        {"code": code,
         "kind": "coupon",
         "disabled": {"$ne": True},
         "$expr": {"$lt": ["$uses", "$max_uses"]}},
        {"$inc": {"uses": 1}},
    )
    if not res:
        return False, "exhausted", doc
    await dbmod.get_db().coupon_redemptions.insert_one({
        "code": code,
        "user_id": int(user_id),
        "amount": float(doc.get("bonus_amount") or 0),
        "created_at": time.time(),
    })
    return True, "ok", res

async def consume_invite_code(code: str, new_user_id: int) -> tuple[bool, str, Optional[dict]]:
    doc = await dbmod.get_db().invite_codes.find_one({"code": code})
    if not doc:
        return False, "not_found", None
    if doc.get("disabled"):
        return False, "disabled", doc
    if int(doc.get("uses") or 0) >= int(doc.get("max_uses") or 0):
        return False, "exhausted", doc
    if doc.get("kind") == "ref" and doc.get("owner_user_id") == new_user_id:
        return False, "self", doc
    res = await dbmod.get_db().invite_codes.find_one_and_update(
        {"code": code,
         "disabled": {"$ne": True},
         "$expr": {"$lt": ["$uses", "$max_uses"]}},
        {"$inc": {"uses": 1}},
    )
    if not res:
        return False, "exhausted", doc
    return True, "ok", res

async def credit_referrer(user_id: int, amount: float) -> None:
    if amount <= 0:
        return
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$inc": {
            "ref_earned_total": float(amount),
            "ref_available": float(amount),
        }},
    )

async def record_referral_earning(referrer_user_id: int, source_user_id: int,
                                   amount: float, session_id: Any) -> None:
    await dbmod.get_db().ref_earnings.insert_one({
        "referrer_user_id": referrer_user_id,
        "source_user_id": source_user_id,
        "amount": float(amount),
        "session_id": session_id,
        "created_at": time.time(),
    })

async def list_user_invitees_stats(referrer_user_id: int) -> list[dict]:
    pipeline = [
        {"$match": {"referrer_user_id": referrer_user_id}},
        {"$group": {
            "_id": "$source_user_id",
            "amount": {"$sum": "$amount"},
            "n": {"$sum": 1},
        }},
        {"$sort": {"amount": -1}},
    ]
    out = []
    async for row in dbmod.get_db().ref_earnings.aggregate(pipeline):
        out.append({"source_user_id": row["_id"],
                    "amount": float(row["amount"]),
                    "n": int(row["n"])})
    return out

async def create_ref_payout(user_id: int, amount: float, wallet: str) -> dict:
    doc = {
        "user_id": user_id,
        "amount": float(amount),
        "wallet": wallet,
        "status": "pending",
        "created_at": time.time(),
        "log_chat_id": 0,
        "log_message_id": 0,
        "decided_at": 0,
        "decided_by": 0,
    }
    res = await dbmod.get_db().ref_payouts.insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc

async def set_ref_payout_log_msg(payout_id: Any, chat_id: int, message_id: int) -> None:
    await dbmod.get_db().ref_payouts.update_one(
        {"_id": payout_id},
        {"$set": {"log_chat_id": int(chat_id), "log_message_id": int(message_id)}},
    )

async def get_ref_payout(payout_id: Any) -> Optional[dict]:
    return await dbmod.get_db().ref_payouts.find_one({"_id": payout_id})

async def list_pending_ref_payouts_for_user(user_id: int) -> list[dict]:
    return [p async for p in dbmod.get_db().ref_payouts.find(
        {"user_id": user_id, "status": "pending"}
    )]

async def mark_ref_payout(payout_id: Any, status: str, decided_by: int) -> Optional[dict]:
    from pymongo import ReturnDocument
    return await dbmod.get_db().ref_payouts.find_one_and_update(
        {"_id": payout_id, "status": "pending"},
        {"$set": {"status": status, "decided_by": int(decided_by),
                  "decided_at": time.time()}},
        return_document=ReturnDocument.AFTER,
    )

async def apply_ref_payout_paid(user_id: int, amount: float) -> None:
    await dbmod.get_db().users.update_one(
        {"user_id": user_id},
        {"$inc": {"ref_available": -float(amount),
                  "ref_withdrawn": float(amount)}},
    )

async def get_ref_min_withdraw() -> float:
    return float(await get_setting("ref_min_withdraw", REF_MIN_WITHDRAW_DEFAULT)
                 or REF_MIN_WITHDRAW_DEFAULT)

async def set_ref_min_withdraw(v: float) -> None:
    await set_setting("ref_min_withdraw", float(v))

async def get_main_min_withdraw() -> float:
    return float(await get_setting("main_min_withdraw", MAIN_MIN_WITHDRAW_DEFAULT)
                 or MAIN_MIN_WITHDRAW_DEFAULT)

async def set_main_min_withdraw(v: float) -> None:
    await set_setting("main_min_withdraw", float(v))

async def get_withdraw_from_account_enabled() -> bool:
    v = await get_setting("withdraw_from_account_enabled", False)
    return bool(v)

async def set_withdraw_from_account_enabled(v: bool) -> None:
    await set_setting("withdraw_from_account_enabled", bool(v))

async def create_main_payout(user_id: int, amount: float, wallet: str) -> dict:
    doc = {
        "user_id": user_id,
        "amount": float(amount),
        "wallet": wallet,
        "status": "pending",
        "created_at": time.time(),
        "log_chat_id": 0,
        "log_message_id": 0,
        "decided_at": 0,
        "decided_by": 0,
    }
    res = await dbmod.get_db().main_payouts.insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc

async def total_main_withdrawn(user_id: int) -> float:
    """Сумма всех выплаченных (status=paid) выводов основного баланса юзера."""
    pipeline = [
        {"$match": {"user_id": int(user_id), "status": "paid"}},
        {"$group": {"_id": None, "sum": {"$sum": "$amount"}}},
    ]
    async for row in dbmod.get_db().main_payouts.aggregate(pipeline):
        return float(row.get("sum") or 0)
    return 0.0

async def set_main_payout_log_msg(payout_id: Any, chat_id: int, message_id: int) -> None:
    await dbmod.get_db().main_payouts.update_one(
        {"_id": payout_id},
        {"$set": {"log_chat_id": int(chat_id), "log_message_id": int(message_id)}},
    )

async def list_pending_main_payouts_for_user(user_id: int) -> list[dict]:
    return [p async for p in dbmod.get_db().main_payouts.find(
        {"user_id": user_id, "status": "pending"}
    )]

async def mark_main_payout(payout_id: Any, status: str, decided_by: int) -> Optional[dict]:
    from pymongo import ReturnDocument
    return await dbmod.get_db().main_payouts.find_one_and_update(
        {"_id": payout_id, "status": "pending"},
        {"$set": {"status": status, "decided_by": int(decided_by),
                  "decided_at": time.time()}},
        return_document=ReturnDocument.AFTER,
    )

async def get_bitok_state() -> dict:
    doc = await dbmod.get_db().bitok_state.find_one({"_id": "main"})
    return doc or {"_id": "main", "status": "stopped"}

async def set_bitok_state(**fields: Any) -> None:
    fields["updated_at"] = time.time()
    await dbmod.get_db().bitok_state.update_one(
        {"_id": "main"}, {"$set": fields}, upsert=True,
    )

async def clear_bitok_state() -> None:
    await dbmod.get_db().bitok_state.update_one(
        {"_id": "main"},
        {"$set": {"status": "stopped", "updated_at": time.time()},
         "$unset": {"server_host": "", "pid": "", "log_path": "",
                    "started_at": ""}},
        upsert=True,
    )

async def get_bitok_config_meta() -> Optional[dict]:
    return await dbmod.get_db().bitok_meta.find_one({"_id": "config"})

async def set_bitok_config_meta(config: dict) -> None:
    await dbmod.get_db().bitok_meta.update_one(
        {"_id": "config"},
        {"$set": {"_id": "config", "config": config,
                  "updated_at": time.time()}},
        upsert=True,
    )

async def delete_bitok_config_meta() -> None:
    await dbmod.get_db().bitok_meta.delete_one({"_id": "config"})

async def get_bitok_files_meta() -> dict:
    doc = await dbmod.get_db().bitok_meta.find_one({"_id": "files"})
    return doc or {"_id": "files"}

async def set_bitok_file_meta(filename: str, uploaded_at: float, size: int) -> None:
    await dbmod.get_db().bitok_meta.update_one(
        {"_id": "files"},
        {"$set": {filename: {"uploaded_at": uploaded_at, "size": size}}},
        upsert=True,
    )

async def add_bitok_server(host: str, port: int, user: str, password: str) -> None:
    await dbmod.get_db().bitok_servers.update_one(
        {"host": host},
        {"$set": {
            "host": host, "port": port, "user": user, "password": password,
            "status": "idle", "venv_ready": False,
        }},
        upsert=True,
    )

async def list_bitok_servers() -> list[dict]:
    return [s async for s in dbmod.get_db().bitok_servers.find({})]

async def get_bitok_server(host: str) -> Optional[dict]:
    return await dbmod.get_db().bitok_servers.find_one({"host": host})

async def delete_bitok_server(host: str) -> None:
    await dbmod.get_db().bitok_servers.delete_one({"host": host})

async def update_bitok_server(host: str, **fields: Any) -> None:
    await dbmod.get_db().bitok_servers.update_one(
        {"host": host}, {"$set": fields}
    )
