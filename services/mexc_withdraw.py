from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import requests

from . import mexc

DEFAULT_DOMAIN = "mexc.com"

USDT_VCOIN_ID = "af42c6414b9a436c8869ce30fd51660f"
USDT_COIN_ID = "128f589271cb4951b03e71e6323eb7be"
BEP20_CHAIN = "BNB Smart Chain(BEP20)"

WITHDRAW_FEE_USDT_BEP20 = 0.01

def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()

def _headers(cookie: str, body_json: str = "") -> dict[str, str]:
    nonce = str(int(time.time() * 1000))
    first = _md5(cookie + nonce)[7:]
    sign = _md5(nonce + body_json + first)
    return {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "content-type": "application/json",
        "language": "en-US",
        "origin": f"https://www.{DEFAULT_DOMAIN}",
        "referer": f"https://www.{DEFAULT_DOMAIN}/",
        "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/148.0.0.0 Safari/537.36"),
        "authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
        "x-mxc-nonce": nonce,
        "x-mxc-sign": sign,
    }

def _asset_post_sync(cookie: str, path: str, body: dict,
                     query: str = "", timeout: int = 15) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    body_json = json.dumps(body, separators=(",", ":"))
    url = base + path + (f"?{query}" if query else "")
    r = requests.post(url, headers=_headers(cookie, body_json),
                      data=body_json, timeout=timeout)
    try:
        data = r.json()
    except Exception:
        data = {"success": False, "raw": r.text}
    data["_http_status"] = r.status_code
    return data

def _futures_get_balance_sync(cookie: str, timeout: int = 7) -> float:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = base + "/api/platform/futures/api/v1/private/account/assets"
    body_json = ""
    r = requests.get(url, headers=_headers(cookie, body_json), timeout=timeout)
    try:
        resp = r.json()
    except Exception:
        return -1.0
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

async def get_futures_usdt(cookie: str) -> float:
    return await asyncio.to_thread(_futures_get_balance_sync, cookie)

def _spot_get_balance_sync(cookie: str, timeout: int = 7) -> float:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = (base + "/api/gateway/spot/finance/asset/currency/balances"
                  f"?coinId={USDT_COIN_ID}")
    headers = {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "language": "en-US",
        "referer": f"https://www.{DEFAULT_DOMAIN}/",
        "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/148.0.0.0 Safari/537.36"),
        "authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
    }
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        resp = r.json()
    except Exception:
        return -1.0
    if resp.get("code") not in (0, 200):
        return -1.0
    data = resp.get("data") or []
    if isinstance(data, list):
        for it in data:
            if it.get("currency") == "USDT":
                try:
                    return float(it.get("available", 0))
                except Exception:
                    return -1.0
    return -1.0

async def get_spot_usdt(cookie: str) -> float:
    return await asyncio.to_thread(_spot_get_balance_sync, cookie)

async def get_balances(cookie: str) -> tuple[float, float]:
    spot, fut = await asyncio.gather(
        get_spot_usdt(cookie), get_futures_usdt(cookie),
    )
    return spot, fut

def _address_book_sync(cookie: str, timeout: int = 7) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = base + "/api/platform/address_mark/list?page=1&pageSize=100"
    headers = {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "language": "en-US",
        "referer": f"https://www.{DEFAULT_DOMAIN}/user/withdraw-address",
        "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/148.0.0.0 Safari/537.36"),
        "authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
    }
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        data = r.json()
    except Exception as exc:
        return {"_exception": repr(exc)}
    data["_http_status"] = r.status_code
    return data

async def get_address_book(cookie: str) -> dict:
    return await asyncio.to_thread(_address_book_sync, cookie)

def filter_usdt_bep20_addresses(book_resp: dict) -> list[dict]:
    out: list[dict] = []
    if not isinstance(book_resp, dict):
        return out
    data = book_resp.get("data") or {}
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, list):
        return out
    chain_low = _BEP20_HINTS
    for item in result:
        if not isinstance(item, dict):
            continue
        
        coin = item.get("coinId")
        if isinstance(coin, str) and coin and coin != USDT_COIN_ID:
            continue
        
        candidates: list[str] = []
        for k in ("chainName", "walletType"):
            v = item.get(k)
            if isinstance(v, str) and v:
                candidates.append(v.lower())
        cn = item.get("chainNames")
        if isinstance(cn, list):
            for v in cn:
                if isinstance(v, str) and v:
                    candidates.append(v.lower())
        if candidates and not any(h in c for c in candidates for h in chain_low):
            continue
        
        if not isinstance(item.get("address"), str) or not item["address"]:
            continue
        out.append(item)
    return out

_BEP20_HINTS = ("bsc", "bep20", "bep-20", "bnb smart chain",
                "binance smart chain", "binance-smart-chain")

def is_address_in_book(book_resp: dict, target_address: str,
                       currency: str = "USDT",
                       coin_id: str = USDT_COIN_ID,
                       chain_hints: tuple[str, ...] = _BEP20_HINTS) -> bool:
    if not isinstance(book_resp, dict):
        return True
    data = book_resp.get("data") or {}
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, list):
        return True

    target_low = (target_address or "").strip().lower()
    if not target_low:
        return False
    cur_low = (currency or "").strip().lower()
    chain_low = tuple(h.lower() for h in chain_hints)

    for item in result:
        if not isinstance(item, dict):
            continue

        addr_val = item.get("address")
        if not isinstance(addr_val, str) or addr_val.lower() != target_low:
            continue

        item_coin = item.get("coinId")
        if isinstance(item_coin, str) and item_coin:
            if item_coin != coin_id:
                continue
        else:
            item_cur = item.get("currency")
            if cur_low and isinstance(item_cur, str)                    and item_cur.lower() != cur_low:
                continue

        chain_candidates: list[str] = []
        for k in ("chainName", "walletType"):
            v = item.get(k)
            if isinstance(v, str) and v:
                chain_candidates.append(v.lower())
        cn = item.get("chainNames")
        if isinstance(cn, list):
            for v in cn:
                if isinstance(v, str) and v:
                    chain_candidates.append(v.lower())
        if chain_candidates:
            matched = any(h in c for c in chain_candidates for h in chain_low)
            if not matched:
                continue

        return True

    return False

async def transfer_swap_to_spot(cookie: str, mtoken: str, mhash: str,
                                amount: float) -> dict:
    body = {
        "from": "SWAP",
        "to": "MAIN",
        "currency": "USDT",
        "coinId": USDT_COIN_ID,
        "amount": f"{amount:.8f}".rstrip("0").rstrip(".") or "0",
        "mtoken": mtoken or "",
        "ts": int(time.time() * 1000),
        "mhash": mhash or "",
    }
    query = f"mh={mhash}" if mhash else ""
    return await asyncio.to_thread(_asset_post_sync, cookie,
                                   "/api/platform/asset/transfer", body, query)

def _is_truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v == 1
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes")
    return False

def _withdraw_config_sync(cookie: str, timeout: int = 10) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = base + "/api/platform/asset/api/withdraw/query/config/v3"
    r = requests.get(url, headers=_headers(cookie), timeout=timeout)
    try:
        data = r.json()
    except Exception:
        data = {"success": False, "raw": r.text}
    data["_http_status"] = r.status_code
    return data

async def get_withdraw_config(cookie: str) -> dict:
    return await asyncio.to_thread(_withdraw_config_sync, cookie)

async def quick_withdraw_enabled(cookie: str) -> tuple[bool, dict]:
    try:
        resp = await get_withdraw_config(cookie)
    except Exception as exc:
        return False, {"_exception": repr(exc)}
    if not isinstance(resp, dict):
        return False, {"_raw": repr(resp)}
    data = resp.get("data")
    if isinstance(data, dict) and _is_truthy(data.get("quickWithdrawEnabled")):
        return True, resp
    return False, resp

TERMINAL_OK_STATES = {"SUCCESS"}
TERMINAL_FAIL_STATES = {"REJECTED", "CANCEL", "CANCELLED", "FAIL", "FAILED"}

def _withdraw_detail_sync(cookie: str, withdraw_id: str, timeout: int = 7) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    url = base + f"/api/platform/withdraw/v2/detail/{withdraw_id}"
    headers = {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "language": "en-US",
        "referer": f"https://www.{DEFAULT_DOMAIN}/assets/record?key=withdraw",
        "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/148.0.0.0 Safari/537.36"),
        "authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
    }
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        data = r.json()
    except Exception as exc:
        return {"_exception": repr(exc)}
    data["_http_status"] = r.status_code
    return data

async def get_withdraw_detail(cookie: str, withdraw_id: str) -> dict:
    return await asyncio.to_thread(_withdraw_detail_sync, cookie, withdraw_id)

def _withdraw_list_sync(cookie: str, page_size: int = 10, timeout: int = 7) -> dict:
    base = f"https://www.{DEFAULT_DOMAIN}"
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - 7 * 24 * 3600 * 1000  
    url = (base + "/api/platform/withdraw/v2"
                  f"?endTime={now_ms}&page=1&pageSize={page_size}"
                  f"&startTime={start_ms}")
    headers = {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "language": "en-US",
        "referer": f"https://www.{DEFAULT_DOMAIN}/assets/record?key=withdraw",
        "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/148.0.0.0 Safari/537.36"),
        "authorization": cookie,
        "ucenter-token": cookie,
        "Cookie": f"uc_token={cookie}; u_id={cookie}",
    }
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        data = r.json()
    except Exception as exc:
        return {"_exception": repr(exc)}
    data["_http_status"] = r.status_code
    return data

async def list_recent_withdraws(cookie: str, page_size: int = 10) -> dict:
    return await asyncio.to_thread(_withdraw_list_sync, cookie, page_size)

def extract_withdraw_id(save_resp: dict) -> str | None:
    if not isinstance(save_resp, dict):
        return None
    data = save_resp.get("data")
    if isinstance(data, dict):
        for k in ("requestId", "withdrawId", "id"):
            v = data.get(k)
            if isinstance(v, str) and v:
                return v
    return None

async def withdraw_usdt_bep20(cookie: str, address: str, amount: float) -> dict:
    body = {
        "amount": f"{amount:.8f}".rstrip("0").rstrip(".") or "0",
        "address": address,
        "chain": BEP20_CHAIN,
        "vcoinId": USDT_VCOIN_ID,
        "currency": "USDT",
        "isQuickWithdraw": True,
        "drawImageRequest": {
            "backGroundColor": {"colorR": 22, "colorG": 24, "colorB": 29},
            "fontColor": {"colorR": 242, "colorG": 244, "colorB": 246},
            "fontFamily": "-apple-system, Segoe UI, Roboto, Helvetica Neue, "
                           "Helvetica, sans-serif, BlinkMacSystemFont",
            "fontSize": 32,
            "lineHeight": 32,
            "fontWeight": 500,
            "width": 616,
            "alignRight": True,
        },
    }
    return await asyncio.to_thread(
        _asset_post_sync, cookie,
        "/api/platform/asset/api/withdraw/save_withdraw/v4", body,
    )

def _submit_withdraw_sync(cookie: str, mtoken: str, mhash: str,
                          request_id: str, address_text: str = "",
                          timeout: int = 15) -> dict:
    from urllib.parse import urlencode

    base = f"https://www.{DEFAULT_DOMAIN}"
    form: dict[str, str] = {
        "isQuickWithdraw": "true",
        "mhash": mhash or "",
        "mtoken": mtoken or "",
    }
    if request_id:
        form["requestId"] = request_id
    if address_text:
        form["addressText"] = address_text
    body_str = urlencode(form)

    query = f"mh={mhash}" if mhash else ""
    url = (base + "/api/platform/asset/api/withdraw/submit_withdraw/v3"
                  + (f"?{query}" if query else ""))

    headers = _headers(cookie, body_str)
    headers["content-type"] = "application/x-www-form-urlencoded"
    headers["mtoken"] = mtoken or ""

    headers["referer"] = f"https://www.{DEFAULT_DOMAIN}/assets/withdraw/USDT"

    try:
        r = requests.post(url, headers=headers, data=body_str, timeout=timeout)
        data = r.json()
    except Exception as exc:
        return {"_exception": repr(exc)}
    if not isinstance(data, dict):
        data = {"_raw": str(data)}
    data["_http_status"] = r.status_code
    return data

async def submit_withdraw(cookie: str, mtoken: str, mhash: str,
                          request_id: str, address_text: str = "") -> dict:
    return await asyncio.to_thread(
        _submit_withdraw_sync, cookie, mtoken, mhash, request_id, address_text,
    )

def extract_address_text(save_resp: dict) -> str:
    if not isinstance(save_resp, dict):
        return ""
    data = save_resp.get("data")
    if isinstance(data, dict):
        v = data.get("addressText")
        if isinstance(v, str):
            return v
    return ""

def map_error(resp: dict, stage: str) -> str:
    if not isinstance(resp, dict):
        return "wfa_err_unknown"
    code = resp.get("code")
    msg = (resp.get("msg") or resp.get("message") or "").lower()

    if mexc.is_auth_error(resp):
        return "wfa_err_token_expired"

    if code in (700003,) or "insufficient" in msg or "balance" in msg:
        return "wfa_err_insufficient"
    if code in (730001,) or "minimum" in msg or " min " in f" {msg} ":
        return "wfa_err_min_amount"
    if code in (700006,) or "address" in msg or "whitelist" in msg:
        return "wfa_err_address"
    if code in (16108,) or "verify" in msg or "2fa" in msg or "google" in msg            or "email" in msg or "sms" in msg:
        return "wfa_err_verify"
    if "risk" in msg or "frozen" in msg or "freeze" in msg or "suspend" in msg:
        return "wfa_err_frozen"
    if "limit" in msg or "daily" in msg or "quota" in msg:
        return "wfa_err_limit"
    if "chain" in msg or "network" in msg:
        return "wfa_err_chain"
    return "wfa_err_unknown"

def is_ok(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("success") is True:
        return True
    code = resp.get("code")
    if code in (0, 200, "0", "200"):
        return True
    return False
