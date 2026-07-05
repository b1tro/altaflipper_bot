   
import asyncio
import hashlib
import json
import math
import re
import time
from typing import Any

import requests

DEFAULT_DOMAIN = "mexc.co"

_AUTH_ERROR_CODES = (401, 403, 10072, 10073, 700001)
_AUTH_ERROR_MARKERS = (
    "not logged in",
    "login has expired",
    "please log in",
    "please login",
    "unauthor",          
    "token expired",
    "token invalid",
    "session expired",
)

def is_auth_error(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("code") in _AUTH_ERROR_CODES:
        return True
    msg = (resp.get("message") or resp.get("msg") or "").lower()
    return any(marker in msg for marker in _AUTH_ERROR_MARKERS)

def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()

def _headers(cookie: str, body_json: str = "") -> dict[str, str]:
    nonce = str(int(time.time() * 1000))
    first = _md5(cookie + nonce)[7:]
    return {
        "Accept": "*/*",
        "Authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
        "Origin": f"https://www.{DEFAULT_DOMAIN}",
        "Referer": f"https://www.{DEFAULT_DOMAIN}/",
        "User-Agent": "Mozilla/5.0",
        "Content-Type": "application/json",
        "x-mxc-nonce": nonce,
        "x-mxc-sign": _md5(nonce + body_json + first),
    }

def _signed_get_sync(cookie: str, path: str, query: str = "", timeout: int = 7) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = base + "/api/platform/futures" + path + (f"?{query}" if query else "")
    r = requests.get(url, headers=_headers(cookie), timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {"success": False, "raw": r.text}

def _signed_post_sync(cookie: str, path: str, body: dict, timeout: int = 7) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = base + "/api/platform/futures" + path
    body_json = json.dumps(body, separators=(",", ":"))
    r = requests.post(url, headers=_headers(cookie, body_json), data=body_json, timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {"success": False, "raw": r.text}

def _futures_get_sync(cookie: str, path: str, timeout: int = 7) -> dict:
    url = "https://futures.mexc.com" + path

    headers = {
        "accept": "*/*",
        "authorization": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
        "origin": "https://www.mexc.com",
        "referer": "https://www.mexc.com/",
        "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/148.0.0.0 Safari/537.36"),
        "language": "en-US",
    }
    r = requests.get(url, headers=headers, timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {"success": False, "raw": r.text}

async def get_tiered_fee_rate(cookie: str, symbol: str) -> dict:
    def _do() -> dict:

        resp = _signed_get_sync(
            cookie,
            "/api/v1/private/account/tiered_fee_rate/v2",
            f"symbol={symbol}",
        )
        if not resp.get("success"):
            try:
                resp2 = _futures_get_sync(
                    cookie,
                    f"/api/v1/private/account/tiered_fee_rate/v2?symbol={symbol}",
                )
                if resp2.get("success"):
                    resp = resp2
            except Exception:
                pass
        if not resp.get("success"):
            return {"ok": False, "real_taker": -1.0, "real_maker": -1.0,
                    "deal_amount": 0.0, "max_deal_amount": 0.0,
                    "remaining": 0.0, "end_ts": 0,
                    "fee_rate_type": "", "fee_rate_mode": "", "raw": resp}
        data = resp.get("data") or {}
        try:
            real_taker = float(data.get("realTakerFee") if data.get("realTakerFee") is not None else -1)
            real_maker = float(data.get("realMakerFee") if data.get("realMakerFee") is not None else -1)
        except Exception:
            real_taker = real_maker = -1.0
        deal = float(data.get("tieredDealAmount") or 0)

        tiers = data.get("tieredFeeRates") or []
        max_deal = 0.0
        for tier in tiers:
            if not isinstance(tier, dict):
                continue
            rt = tier.get("realTakerFee")
            if rt == 0 and tier.get("maxTieredDealAmount") is not None:
                try:
                    max_deal = float(tier["maxTieredDealAmount"])
                    break
                except (TypeError, ValueError):
                    pass
        if max_deal == 0.0 and tiers:
            try:
                max_deal = float((tiers[0] or {}).get("maxTieredDealAmount") or 0)
            except (TypeError, ValueError):
                max_deal = 0.0
        remaining = max(0.0, max_deal - deal) if max_deal > 0 else 0.0
        try:
            end_ts = int(data.get("tempFeeRateEffectiveEndTime") or 0)
        except (TypeError, ValueError):
            end_ts = 0
        return {
            "ok": True,
            "real_taker": real_taker,
            "real_maker": real_maker,
            "deal_amount": deal,
            "max_deal_amount": max_deal,
            "remaining": remaining,
            "end_ts": end_ts,
            "fee_rate_type": str(data.get("feeRateType") or ""),
            "fee_rate_mode": str(data.get("feeRateMode") or ""),
            "raw": data,
        }
    return await asyncio.to_thread(_do)

async def is_zero_fee_active(cookie: str) -> dict:
    def _do() -> dict:
        resp = _futures_get_sync(
            cookie,
            "/api/v1/private/account/contract/zero_fee_rate_save",
        )
        if not resp.get("success"):
            return {"ok": False, "active": None, "taker": -1.0, "maker": -1.0,
                    "raw": resp}
        data = resp.get("data") or {}
        active = bool(data.get("tradeZeroFee"))
        try:
            taker = float(data.get("binanceTakerFeeRate") if data.get("binanceTakerFeeRate") is not None else -1)
            maker = float(data.get("binanceMakerFeeRate") if data.get("binanceMakerFeeRate") is not None else -1)
        except Exception:
            taker = maker = -1.0
        return {"ok": True, "active": active, "taker": taker, "maker": maker,
                "raw": data}
    return await asyncio.to_thread(_do)

async def get_zero_fee_save(cookie: str) -> tuple[float, float]:
                                                                            
    def _do() -> tuple[float, float]:
        resp = _futures_get_sync(cookie, "/api/v1/private/account/contract/zero_fee_rate_save")
        if not resp.get("success"):
            return -1.0, -1.0
        data = resp.get("data") or {}
        try:
            return float(data.get("zeroAmount") or 0), float(data.get("zeroSaveTotalFeeBinance") or 0)
        except Exception:
            return -1.0, -1.0
    return await asyncio.to_thread(_do)

async def has_open_positions(cookie: str) -> bool:
                                                                      
    def _do() -> bool:
        resp = _signed_get_sync(cookie, "/api/v1/private/position/open_positions")
        if not resp.get("success"):
            return False                                                                          
        data = resp.get("data")
        if isinstance(data, list):
            return len(data) > 0
        return False
    return await asyncio.to_thread(_do)

async def get_balance(cookie: str) -> float:
                                                      
    def _do() -> float:
        resp = _signed_get_sync(cookie, "/api/v1/private/account/assets")
        if not resp.get("success"):
            return -1.0
        data = resp.get("data")
        if isinstance(data, list):
            for it in data:
                if it.get("currency") == "USDT":
                    try:
                        return float(it.get("availableBalance", 0))
                    except Exception:
                        return -1.0
        if isinstance(data, dict):
            try:
                return float(data.get("availableBalance", 0))
            except Exception:
                return -1.0
        return -1.0
    return await asyncio.to_thread(_do)

def _account_uid_sync(cookie: str, timeout: int = 7) -> str:
    # MEXC user-center identity endpoint. The WEB token rotates on every
    # re-login, but digitalId/memberId are stable per account — so dedup must
    # key on this, not on the cookie string. POST, only ucenter-token needed.
    url = f"https://www.{DEFAULT_DOMAIN}/ucenter/api/user_info"
    headers = {
        "Accept": "*/*",
        "Authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
        "Origin": f"https://www.{DEFAULT_DOMAIN}",
        "Referer": f"https://www.{DEFAULT_DOMAIN}/",
        "User-Agent": "Mozilla/5.0",
    }
    try:
        r = requests.post(url, headers=headers, timeout=timeout)
        resp = r.json()
    except Exception:
        return ""
    if is_auth_error(resp):
        return ""
    data = resp.get("data") if isinstance(resp, dict) else None
    if not isinstance(data, dict):
        return ""
    uid = data.get("digitalId") or data.get("memberId") or ""
    return str(uid) if uid else ""

async def get_account_uid(cookie: str) -> str:
    """Return the stable MEXC account id (digitalId), or "" if unavailable."""
    return await asyncio.to_thread(_account_uid_sync, cookie)

async def get_leverage_limit(cookie: str, symbol: str) -> int:
                                                                              
    def _do() -> int:
        resp = _signed_get_sync(cookie, "/api/v1/contract/detail", f"symbol={symbol}")
        if not resp.get("success"):
            return 0
        data = resp.get("data") or {}
        try:
            return int(data.get("maxLeverage") or 0)
        except Exception:
            return 0
    return await asyncio.to_thread(_do)

def coin_m_symbols(symbol_mexc: str, symbol_binance: str) -> tuple[str, str, str]:
    """Из линейных символов выводим монетные (inverse). База берётся из MEXC-символа.
    Возвращает (base, mexc_coin_m, binance_coin_m): XRP_USDT/xrpusdt → XRP, XRP_USD, xrpusd_perp."""
    base = (symbol_mexc or "").split("_")[0].upper()
    mexc_cm = f"{base}_USD"
    binance_cm = f"{base.lower()}usd_perp"
    return base, mexc_cm, binance_cm


def _coin_m_mexc_detail(mexc_coin_m: str) -> dict:
    """Публичный contract/detail монетного контракта (без авторизации, mexc.co
    доступен отовсюду). Пусто — контракта нет."""
    try:
        url = f"https://contract.{DEFAULT_DOMAIN}/api/v1/contract/detail?symbol={mexc_coin_m}"
        r = requests.get(url, timeout=7).json()
        return r.get("data") or {} if r.get("success") else {}
    except Exception:
        return {}


def _binance_coin_m_exists(binance_coin_m: str) -> bool | None:
    """Есть ли COIN-M контракт на Binance (dapi). None — не смогли проверить
    (гео-блок/сеть), тогда вызывающий показывает мягкое предупреждение, а не блок."""
    sym = binance_coin_m.replace("_perp", "_PERP").upper()
    try:
        url = f"https://dapi.binance.com/dapi/v1/ticker/bookTicker?symbol={sym}"
        r = requests.get(url, timeout=7)
        if r.status_code == 451:  # гео-блок с локации бота
            return None
        data = r.json()
        if isinstance(data, list):
            return any((d.get("symbol") == sym) for d in data)
        if isinstance(data, dict) and data.get("symbol") == sym:
            return True
        return False
    except Exception:
        return None


async def coin_m_validate(symbol_mexc: str, symbol_binance: str,
                          leverage: int) -> dict:
    """Проверяет, можно ли включить COIN-M для токена. Возвращает:
      mexc_ok, binance_ok (True/False/None=не проверили), max_leverage,
      settle_coin, contract_size, mexc_coin_m, binance_coin_m, lev_clamped."""
    base, mexc_cm, bin_cm = coin_m_symbols(symbol_mexc, symbol_binance)

    def _do() -> dict:
        detail = _coin_m_mexc_detail(mexc_cm)
        mexc_ok = bool(detail)
        max_lev = int(detail.get("maxLeverage") or 0) if detail else 0
        settle = str(detail.get("settleCoin") or "") if detail else ""
        csize = float(detail.get("contractSize") or 0) if detail else 0.0
        bin_ok = _binance_coin_m_exists(bin_cm) if mexc_ok else None
        lev_clamped = max_lev if (max_lev and leverage > max_lev) else leverage
        return {
            "base": base,
            "mexc_coin_m": mexc_cm,
            "binance_coin_m": bin_cm,
            "mexc_ok": mexc_ok,
            "binance_ok": bin_ok,
            "max_leverage": max_lev,
            "settle_coin": settle,
            "contract_size": csize,
            "lev_clamped": lev_clamped,
        }

    return await asyncio.to_thread(_do)


async def get_fees(cookie: str, symbol: str) -> tuple[float, float]:
                                                           
    def _do() -> tuple[float, float]:
        resp = _signed_get_sync(cookie, "/api/v1/private/account/asset", f"symbol={symbol}")
        if not resp.get("success"):
                                       
            resp = _signed_get_sync(cookie, "/api/v1/contract/detail", f"symbol={symbol}")
            data = resp.get("data") or {}
            try:
                return float(data.get("takerFeeRate") or -1), float(data.get("makerFeeRate") or -1)
            except Exception:
                return -1.0, -1.0
        data = resp.get("data") or {}
        try:
            return float(data.get("takerFeeRate") or -1), float(data.get("makerFeeRate") or -1)
        except Exception:
            return -1.0, -1.0
    return await asyncio.to_thread(_do)

async def preflight(cookie: str, symbol: str, leverage: int) -> dict:
    if symbol == "BTC_USDT":
        tfr = await get_tiered_fee_rate(cookie, symbol)
        if tfr.get("ok"):
            rt = float(tfr.get("real_taker") or 0)
            rm = float(tfr.get("real_maker") or 0)
            if rt > 0 or rm > 0:
                return {"ok": False, "reason": "fee",
                        "message": f"real taker={rt} maker={rm}",
                        "fee_info": tfr}

        result = await probe_min_order(cookie, symbol, leverage,
                                         skip_public_fee_check=True)
        if tfr.get("ok"):
            result["fee_info"] = tfr
        return result

    taker, maker = await get_fees(cookie, symbol)

    if (taker is not None and taker > 0) or (maker is not None and maker > 0):
        return {"ok": False, "reason": "fee",
                "message": f"taker={taker} maker={maker}"}
    return await probe_min_order(cookie, symbol, leverage)

async def probe_min_order(cookie: str, symbol: str, leverage: int,
                            skip_public_fee_check: bool = False) -> dict:
    def _as_float(*values: Any) -> float:
        for value in values:
            try:
                num = float(value)
            except (TypeError, ValueError):
                continue
            if num > 0:
                return num
        return 0.0

    def _detect_price_scale(detail: dict, ticker: dict) -> int:
        for key in ("priceScale",):
            try:
                scale = int(detail.get(key))
            except (TypeError, ValueError):
                scale = 0
            if scale > 0:
                return min(scale, 10)
        for source in (
            ticker.get("fairPrice"),
            ticker.get("lastPrice"),
            ticker.get("bid1"),
            ticker.get("ask1"),
            detail.get("fairPrice"),
            detail.get("displayPrice"),
            detail.get("indexPrice"),
        ):
            if isinstance(source, str) and "." in source:
                frac = source.rstrip("0").split(".", 1)[1]
                if frac:
                    return min(len(frac), 10)
        return 8

    def _format_price(price: float, scale: int) -> str:
        text = f"{price:.{max(0, scale)}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    def _do() -> dict:
        resp_fee = _signed_get_sync(cookie, "/api/v1/contract/detail", f"symbol={symbol}")
        data = resp_fee.get("data") or {}
        try:
            taker = float(data.get("takerFeeRate") or 0)
            maker = float(data.get("makerFeeRate") or 0)
        except Exception:
            taker = maker = 0.0

        if not skip_public_fee_check and (taker > 0 or maker > 0):
            return {"ok": False, "reason": "fee", "raw": data}

        ticker_resp = _signed_get_sync(cookie, "/api/v1/contract/ticker", f"symbol={symbol}")
        ticker = ticker_resp.get("data") or {}
        contract_size = _as_float(data.get("contractSize"), 1.0)
        mark_price = _as_float(
            ticker.get("fairPrice"),
            ticker.get("lastPrice"),
            ticker.get("bid1"),
            ticker.get("ask1"),
            data.get("fairPrice"),
            data.get("displayPrice"),
            data.get("indexPrice"),
        )
        price_scale = _detect_price_scale(data, ticker)
        limit_price = mark_price * 0.99 if mark_price > 0 else 0.0
        if limit_price <= 0:
            limit_price = mark_price
        price_text = _format_price(limit_price, price_scale)
        try:
            limit_price = float(price_text)
        except (TypeError, ValueError):
            limit_price = mark_price
            price_text = _format_price(limit_price, price_scale)

        usd_per_contract = contract_size * limit_price if contract_size > 0 and limit_price > 0 else 0.0
        probe_vol = max(1, math.ceil(10.0 / usd_per_contract)) if usd_per_contract > 0 else 1

        body = {
            "symbol": symbol,
            "side": 1,
            "openType": 1,
            "type": 1,
            "vol": probe_vol,
            "leverage": leverage,
            "price": price_text,
            "positionMode": 1,
            "marketCeiling": False,
        }
        resp = _signed_post_sync(cookie, "/api/v1/private/order/submit", body)

        if not resp.get("success"):
            raw_msg = resp.get("message") or ""
            msg = raw_msg.lower()

            if is_auth_error(resp):
                return {"ok": False, "reason": "token_expired",
                        "message": raw_msg, "raw": resp}
            if ("risk control" in msg
                    or "risk confirmation" in msg
                    or "no longer allowed to open futures positions" in msg
                    or "platform's risk review" in msg
                    or "platforms risk review" in msg):
                return {"ok": False, "reason": "risk", "message": raw_msg, "raw": resp}
            if "leverage multiplier must be within" in msg:
                # The message carries the allowed range. Two known formats:
                #   "within 1-200"                          → max is last
                #   "within the upper limit 50 ... lower limit 1" → max is first
                # So never rely on position: take the explicit "upper limit N"
                # if present, otherwise the largest number in the range.
                nums = [int(n) for n in re.findall(r"\d+", msg)]
                m_up = re.search(r"upper limit\s*(\d+)", msg)
                if m_up:
                    limit = int(m_up.group(1))
                else:
                    limit = max(nums) if nums else 0
                return {"ok": False, "reason": "leverage", "message": raw_msg,
                        "limit": limit, "raw": resp}
            if ("leverage exceeds the maximum limit" in msg
                    or ("exceeds the maximum limit" in msg and "leverage" in msg)
                    or "adjust your leverage" in msg):
                m = re.search(r"limit of\s*(\d+)\s*x", msg)
                limit = int(m.group(1)) if m else 0
                return {"ok": False, "reason": "leverage_region",
                        "message": raw_msg, "limit": limit, "raw": resp}
            if "requests are too frequent" in msg:

                return {"ok": False, "reason": "rate_limit", "message": raw_msg, "raw": resp}
            if "position-opening frequency" in msg or "temporarily limited" in msg:
                # Лимит частоты открытия позиций — это НЕ проблема токена/аккаунта,
                # он сам отпускает через время. Вызывающий код подождёт и повторит.
                return {"ok": False, "reason": "pos_freq", "message": raw_msg, "raw": resp}
            if "balance insufficient" in msg:

                required = round(probe_vol * usd_per_contract / max(1, int(leverage)), 2)
                return {"ok": False, "reason": "no_balance",
                        "required": required, "message": raw_msg, "raw": resp}
            if "price" in msg or "volume" in msg or "vol" in msg:
                return {"ok": True, "reason": "ok", "raw": resp}
            return {"ok": False, "reason": "token", "message": raw_msg, "raw": resp}

        data = resp.get("data")
        if isinstance(data, dict):
            order_id = data.get("orderId")
        else:
            order_id = data
        if order_id:
            _signed_post_sync(cookie, "/api/v1/private/order/cancel", [order_id])
        return {"ok": True, "reason": "ok", "raw": resp}
    return await asyncio.to_thread(_do)
