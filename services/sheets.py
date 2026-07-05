from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone, timedelta
from typing import Optional

log = logging.getLogger(__name__)

_HEADER = [
    "N", "@nick", "Web", "initital_dep", "Final", "Total_profit",
    "Our_profit", "start", "End", "tg_id", "status",
]

_TZ_OFFSET_HOURS = int(os.getenv("SHEETS_TZ_OFFSET_HOURS", "3"))
_TZ = timezone(timedelta(hours=_TZ_OFFSET_HOURS))

_lock = asyncio.Lock()
_worksheet = None  
_init_failed_logged = False

def _fmt_ts(ts: Optional[float]) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(float(ts), tz=_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""

def _fmt_ts_utc(ts: Optional[float]) -> str:
    if ts is None:
        return ""
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""

def _connect():
    global _init_failed_logged

    spreadsheet_id = os.getenv("SHEETS_SPREADSHEET_ID", "").strip()
    if not spreadsheet_id:
        return None  

    bot_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_creds = os.path.join(bot_root, "google_credentials.json")
    creds_path = os.getenv("SHEETS_CREDENTIALS_FILE", "").strip() or default_creds
    worksheet_name = os.getenv("SHEETS_WORKSHEET", "Sessions").strip() or "Sessions"

    if not os.path.exists(creds_path):
        if not _init_failed_logged:
            log.warning("Sheets: SHEETS_CREDENTIALS_FILE не найден (%r) — пропускаю",
                        creds_path)
            _init_failed_logged = True
        return None

    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError as exc:
        if not _init_failed_logged:
            log.warning("Sheets: нет gspread/google-auth (%s). "
                        "pip install gspread google-auth", exc)
            _init_failed_logged = True
        return None

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(creds_path, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(spreadsheet_id)
    try:
        ws = sh.worksheet(worksheet_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=worksheet_name, rows=1000, cols=len(_HEADER))
        ws.append_row(_HEADER, value_input_option="USER_ENTERED")

    first_row = ws.row_values(1)
    if not first_row:
        ws.append_row(_HEADER, value_input_option="USER_ENTERED")

    return ws

def _next_n(ws) -> int:
    col = ws.col_values(1)  
    for val in reversed(col):
        try:
            return int(str(val).strip()) + 1
        except (ValueError, AttributeError):
            continue
    return 1

_COLOR_GREY   = {"red": 0.90, "green": 0.90, "blue": 0.90}
_COLOR_YELLOW = {"red": 1.00, "green": 0.95, "blue": 0.75}
_COLOR_GREEN  = {"red": 0.78, "green": 0.92, "blue": 0.78}
_COLOR_RED    = {"red": 0.96, "green": 0.80, "blue": 0.80}

_LAST_COL_LETTER = chr(ord("A") + len(_HEADER) - 1)  

def _color_for_profit(profit: float) -> dict:
    if profit <= 0:
        return _COLOR_GREY
    if profit <= 50:
        return _COLOR_YELLOW
    return _COLOR_GREEN

def _append_sync(row: list, profit: float) -> None:
    global _worksheet
    if _worksheet is None:
        _worksheet = _connect()
    if _worksheet is None:
        return
    n = _next_n(_worksheet)
    row[0] = n
    _worksheet.append_row(row, value_input_option="USER_ENTERED")

    sheet_row = n + 1
    color = _color_for_profit(profit)
    try:
        _worksheet.format(
            f"A{sheet_row}:{_LAST_COL_LETTER}{sheet_row}",
            {"backgroundColor": color},
        )
    except Exception as exc:
        log.warning("Sheets: format row %d failed: %s", sheet_row, exc)

async def append_session_row(
    *,
    user: dict | None,
    session: dict,
    status: str,
    start_balance: float,
    final_balance: float,
    profit: float,
    our_profit: float,
) -> None:
    if not os.getenv("SHEETS_SPREADSHEET_ID", "").strip():
        return  

    user = user or {}
    nick = user.get("username") or ""
    if nick and not nick.startswith("@"):
        nick = "@" + nick

    tg_id = user.get("user_id") or session.get("user_id") or ""

    web = ""
    try:
        from ..db import dao
        acc = await dao.get_account(int(tg_id), int(session.get("account_idx") or 0))
        web = (acc or {}).get("web_cookie") or ""
    except Exception as exc:
        log.warning("Sheets: cannot fetch web_cookie: %s", exc)

    start_ts = session.get("started_at") or session.get("created_at")
    end_ts = time.time()

    row = [
        "",  
        nick,
        web,
        round(float(start_balance), 4),
        round(float(final_balance), 4),
        round(float(profit), 4),
        round(float(our_profit), 4),
        _fmt_ts(start_ts),
        _fmt_ts(end_ts),
        int(tg_id) if tg_id else "",
        status,
    ]

    try:
        async with _lock:
            await asyncio.to_thread(_append_sync, row, float(profit))
    except Exception as exc:
        log.warning("Sheets: append failed (%s): %s", type(exc).__name__, exc)

_USERS_HEADER = [
    "N", "@nick", "Deposited", "Balance", "Total_pnl",
    "Total_Deals", "added_accounts", "tg_id",

    "Referrer_@nick", "Referrer_tg_id",
    "Invited_count", "Ref_earned",

    "Referrer_%",
]
_USERS_LAST_COL = chr(ord("A") + len(_USERS_HEADER) - 1)

_USERS_TG_ID_COL = 8
_users_worksheet = None
_users_lock = asyncio.Lock()

def _connect_users():
    global _users_worksheet
    if _users_worksheet is not None:
        return _users_worksheet
    spreadsheet_id = os.getenv("SHEETS_SPREADSHEET_ID", "").strip()
    if not spreadsheet_id:
        return None
    bot_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_creds = os.path.join(bot_root, "google_credentials.json")
    creds_path = os.getenv("SHEETS_CREDENTIALS_FILE", "").strip() or default_creds
    worksheet_name = os.getenv("SHEETS_USERS_WORKSHEET", "Users").strip() or "Users"
    if not os.path.exists(creds_path):
        return None
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return None
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(creds_path, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(spreadsheet_id)
    try:
        ws = sh.worksheet(worksheet_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=worksheet_name, rows=1000, cols=len(_USERS_HEADER))
        ws.append_row(_USERS_HEADER, value_input_option="USER_ENTERED")
    first_row = ws.row_values(1)
    if not first_row:
        ws.append_row(_USERS_HEADER, value_input_option="USER_ENTERED")

    elif first_row[:len(_USERS_HEADER)] != _USERS_HEADER:
        try:
            ws.update(
                f"A1:{_USERS_LAST_COL}1",
                [_USERS_HEADER],
                value_input_option="USER_ENTERED",
            )
        except Exception as exc:
            log.warning("Sheets: header auto-migration failed: %s", exc)
    _users_worksheet = ws
    return ws

def _find_users_row(ws, tg_id: int) -> int:

    col_vals = ws.col_values(_USERS_TG_ID_COL)
    target = str(int(tg_id))
    for i, v in enumerate(col_vals[1:], start=2):
        if str(v).strip() == target:
            return i
    return 0

def _users_next_n(ws) -> int:
    col = ws.col_values(1)
    for val in reversed(col):
        try:
            return int(str(val).strip()) + 1
        except (ValueError, AttributeError):
            continue
    return 1

def _users_upsert_sync(tg_id: int, nick: str, deposited: float, balance: float,
                      total_pnl: float, total_deals: int, accounts_n: int,
                      referrer_nick: str, referrer_tg_id: int,
                      invited_count: int, ref_earned: float,
                      referrer_pct: str,
                      cached_row: int) -> int:
    ws = _connect_users()
    if ws is None:
        return 0

    sheet_row = 0
    if cached_row and cached_row >= 2:
        try:
            cell_tg = ws.cell(cached_row, _USERS_TG_ID_COL).value
            if str(cell_tg or "").strip() == str(int(tg_id)):
                sheet_row = cached_row
        except Exception:
            sheet_row = 0
    if not sheet_row:
        sheet_row = _find_users_row(ws, tg_id)

    def _values() -> list:

        ref_pct_cell = referrer_pct if referrer_tg_id else ""
        return [
            nick,                          
            round(float(deposited), 4),    
            round(float(balance), 4),      
            round(float(total_pnl), 4),    
            int(total_deals),              
            int(accounts_n),               
            int(tg_id),                    
            referrer_nick or "",           
            int(referrer_tg_id) if referrer_tg_id else "",  
            int(invited_count),            
            round(float(ref_earned), 4),   
            ref_pct_cell,                  
        ]

    if not sheet_row:
        n = _users_next_n(ws)
        ws.append_row([n] + _values(), value_input_option="USER_ENTERED")
        return n + 1

    ws.update(
        f"B{sheet_row}:{_USERS_LAST_COL}{sheet_row}",
        [_values()],
        value_input_option="USER_ENTERED",
    )
    return sheet_row

async def upsert_user_row(user_id: int) -> None:
    if not os.getenv("SHEETS_SPREADSHEET_ID", "").strip():
        return
    try:
        from ..db import dao
        u = await dao.get_user(int(user_id))
        if not u:
            return
        nick = u.get("username") or ""
        if nick and not nick.startswith("@"):
            nick = "@" + nick
        deposited = await dao.get_user_total_deposited(user_id)
        balance = float(u.get("deposit_free") or 0) + float(u.get("deposit_frozen") or 0)
        total_pnl, total_deals = await dao.get_user_sessions_aggregate(user_id)
        accounts_n = await dao.count_user_accounts(user_id)
        cached = int(u.get("sheets_row_n") or 0)

        referrer_tg_id = int(u.get("referrer_user_id") or 0)
        referrer_nick = ""
        referrer_pct = ""
        if referrer_tg_id:
            try:
                rf = await dao.get_user(referrer_tg_id)
                if rf:
                    rn = rf.get("username") or ""
                    referrer_nick = ("@" + rn) if rn and not rn.startswith("@") else rn

                    override = await dao.get_user_split_override(int(referrer_tg_id))
                    if override is not None:
                        so, su, sr = override
                        referrer_pct = f"{so:g}/{su:g}/{sr:g} (индивидуальное)"
                    else:
                        so, su, sr = await dao.get_default_split()
                        referrer_pct = f"{so:g}/{su:g}/{sr:g} (глобальное)"
            except Exception:
                pass
        try:
            invited_count = await dao.count_user_referrals(user_id)
        except Exception:
            invited_count = 0
        ref_earned = float(u.get("ref_earned_total") or 0)

        async with _users_lock:
            row_n = await asyncio.to_thread(
                _users_upsert_sync, int(user_id), nick, deposited, balance,
                total_pnl, total_deals, accounts_n,
                referrer_nick, referrer_tg_id, invited_count, ref_earned,
                referrer_pct,
                cached,
            )
        if row_n and row_n != cached:
            try:
                await dao.set_user_sheets_row(user_id, row_n)
            except Exception:
                pass
    except Exception as exc:
        log.warning("Sheets: upsert_user_row(%s) failed (%s): %s",
                    user_id, type(exc).__name__, exc)

_INFLS_HEADER = [
    "N", "@nick",
    "TOTAL PNL (бонус + оплаченный)", "TOTAL PNL (оплаченный)",
    "канал",
    "получил инфлюенсер", "получили мы",
    "tg_id",
]
_INFLS_LAST_COL = chr(ord("A") + len(_INFLS_HEADER) - 1)
_INFLS_TG_ID_COL = 8  
_infls_worksheet = None
_infls_lock = asyncio.Lock()

def _connect_infls():
    global _infls_worksheet
    if _infls_worksheet is not None:
        return _infls_worksheet
    spreadsheet_id = os.getenv("SHEETS_SPREADSHEET_ID", "").strip()
    if not spreadsheet_id:
        return None
    bot_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_creds = os.path.join(bot_root, "google_credentials.json")
    creds_path = os.getenv("SHEETS_CREDENTIALS_FILE", "").strip() or default_creds
    worksheet_name = os.getenv("SHEETS_INFLS_WORKSHEET", "INFLS").strip() or "INFLS"
    if not os.path.exists(creds_path):
        return None
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return None
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(creds_path, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(spreadsheet_id)
    try:
        ws = sh.worksheet(worksheet_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=worksheet_name, rows=1000, cols=len(_INFLS_HEADER))
        ws.append_row(_INFLS_HEADER, value_input_option="USER_ENTERED")
    first_row = ws.row_values(1)
    if not first_row:
        ws.append_row(_INFLS_HEADER, value_input_option="USER_ENTERED")
    elif first_row[:len(_INFLS_HEADER)] != _INFLS_HEADER:
        try:
            ws.update(
                f"A1:{_INFLS_LAST_COL}1",
                [_INFLS_HEADER],
                value_input_option="USER_ENTERED",
            )
        except Exception as exc:
            log.warning("Sheets INFLS: header migration failed: %s", exc)
    _infls_worksheet = ws
    return ws

def _find_infls_row(ws, tg_id: int) -> int:
    col_vals = ws.col_values(_INFLS_TG_ID_COL)
    target = str(int(tg_id))
    for i, v in enumerate(col_vals[1:], start=2):
        if str(v).strip() == target:
            return i
    return 0

def _infls_next_n(ws) -> int:
    col = ws.col_values(1)
    for val in reversed(col):
        try:
            return int(str(val).strip()) + 1
        except (ValueError, AttributeError):
            continue
    return 1

def _infls_upsert_sync(tg_id: int, nick: str,
                         pnl_bonus_paid: float, pnl_paid: float,
                         channel: str,
                         infl_got: float, we_got: float,
                         cached_row: int) -> int:
    ws = _connect_infls()
    if ws is None:
        return 0

    sheet_row = 0
    if cached_row and cached_row >= 2:
        try:
            cell_tg = ws.cell(cached_row, _INFLS_TG_ID_COL).value
            if str(cell_tg or "").strip() == str(int(tg_id)):
                sheet_row = cached_row
        except Exception:
            sheet_row = 0
    if not sheet_row:
        sheet_row = _find_infls_row(ws, tg_id)

    def _values() -> list:
        return [
            nick,                                
            round(float(pnl_bonus_paid), 4),     
            round(float(pnl_paid), 4),           
            channel or "",                       
            round(float(infl_got), 4),           
            round(float(we_got), 4),             
            int(tg_id),                          
        ]

    if not sheet_row:
        n = _infls_next_n(ws)
        ws.append_row([n] + _values(), value_input_option="USER_ENTERED")
        return n + 1

    ws.update(
        f"B{sheet_row}:{_INFLS_LAST_COL}{sheet_row}",
        [_values()],
        value_input_option="USER_ENTERED",
    )
    return sheet_row

async def upsert_influencer_row(user_id: int) -> None:
    if not os.getenv("SHEETS_SPREADSHEET_ID", "").strip():
        return
    try:
        from ..db import dao
        u = await dao.get_user(int(user_id))
        if not u:
            return
        try:
            invitees = await dao.count_user_referrals(int(user_id))
        except Exception:
            invitees = 0
        if invitees <= 0:
            return
        channel = u.get("referral_channel") or ""
        paid = float(u.get("infl_invitees_pnl_paid") or 0.0)
        bonus = float(u.get("infl_invitees_pnl_bonus") or 0.0)
        our_cut = float(u.get("infl_our_cut") or 0.0)
        nick = u.get("username") or ""
        if nick and not nick.startswith("@"):
            nick = "@" + nick
        infl_got = float(u.get("ref_earned_total") or 0.0)
        cached = int(u.get("sheets_infls_row_n") or 0)

        async with _infls_lock:
            row_n = await asyncio.to_thread(
                _infls_upsert_sync, int(user_id), nick,
                bonus + paid, paid, channel, infl_got, our_cut, cached,
            )
        if row_n and row_n != cached:
            try:
                await dao.set_user_sheets_infls_row(user_id, row_n)
            except Exception:
                pass
    except Exception as exc:
        log.warning("Sheets INFLS: upsert(%s) failed (%s): %s",
                    user_id, type(exc).__name__, exc)

_DEPOSIT_HEADER = ["N", "nick", "sum", "hash", "time", "refka", "status"]
_DEPOSIT_LAST_COL = chr(ord("A") + len(_DEPOSIT_HEADER) - 1)
_deposit_worksheet = None
_deposit_lock = asyncio.Lock()

def _connect_deposit():
    global _deposit_worksheet
    if _deposit_worksheet is not None:
        return _deposit_worksheet
    spreadsheet_id = os.getenv("SHEETS_SPREADSHEET_ID", "").strip()
    if not spreadsheet_id:
        return None
    bot_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_creds = os.path.join(bot_root, "google_credentials.json")
    creds_path = os.getenv("SHEETS_CREDENTIALS_FILE", "").strip() or default_creds
    worksheet_name = os.getenv("SHEETS_DEPOSIT_WORKSHEET", "Deposit").strip() or "Deposit"
    if not os.path.exists(creds_path):
        return None
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return None
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(creds_path, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(spreadsheet_id)
    try:
        ws = sh.worksheet(worksheet_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=worksheet_name, rows=1000, cols=len(_DEPOSIT_HEADER))
        ws.append_row(_DEPOSIT_HEADER, value_input_option="USER_ENTERED")
    first_row = ws.row_values(1)
    if not first_row:
        ws.append_row(_DEPOSIT_HEADER, value_input_option="USER_ENTERED")
    elif first_row[:len(_DEPOSIT_HEADER)] != _DEPOSIT_HEADER:
        try:
            ws.update(
                f"A1:{_DEPOSIT_LAST_COL}1",
                [_DEPOSIT_HEADER],
                value_input_option="USER_ENTERED",
            )
        except Exception as exc:
            log.warning("Sheets Deposit: header migration failed: %s", exc)
    _deposit_worksheet = ws
    return ws

def _deposit_next_n(ws) -> int:
    col = ws.col_values(1)
    for val in reversed(col):
        try:
            return int(str(val).strip()) + 1
        except (ValueError, AttributeError):
            continue
    return 1

_STATUS_COLORS = {
    "pending":  _COLOR_YELLOW,
    "approved": _COLOR_GREEN,
    "expired":  _COLOR_RED,
}

def _deposit_append_sync(nick: str, amount: float, tx_hash: str,
                          ts: float, refka: str, status: str) -> int:
    ws = _connect_deposit()
    if ws is None:
        return 0
    n = _deposit_next_n(ws)
    row = [
        n,
        nick,
        round(float(amount), 6),
        tx_hash or "",
        _fmt_ts_utc(ts),
        refka or "",
        status,
    ]
    ws.append_row(row, value_input_option="USER_ENTERED")

    sheet_row = n + 1
    try:
        ws.format(
            f"A{sheet_row}:{_DEPOSIT_LAST_COL}{sheet_row}",
            {"backgroundColor": _STATUS_COLORS.get(status, _COLOR_GREY)},
        )
    except Exception as exc:
        log.warning("Sheets Deposit: format row %d failed: %s", sheet_row, exc)
    return sheet_row

def _deposit_update_sync(sheet_row: int, tx_hash: str, status: str) -> None:
    ws = _connect_deposit()
    if ws is None or sheet_row <= 0:
        return
    try:
        ws.update(
            f"D{sheet_row}:D{sheet_row}",
            [[tx_hash or ""]],
            value_input_option="USER_ENTERED",
        )
        ws.update(
            f"G{sheet_row}:G{sheet_row}",
            [[status]],
            value_input_option="USER_ENTERED",
        )
        ws.format(
            f"A{sheet_row}:{_DEPOSIT_LAST_COL}{sheet_row}",
            {"backgroundColor": _STATUS_COLORS.get(status, _COLOR_GREY)},
        )
    except Exception as exc:
        log.warning("Sheets Deposit: update row %d failed: %s", sheet_row, exc)

async def append_deposit_row(user_id: int, amount: float, tx_hash: str = "",
                              ts: Optional[float] = None,
                              status: str = "pending") -> int:
    if not os.getenv("SHEETS_SPREADSHEET_ID", "").strip():
        return 0
    try:
        from ..db import dao
        u = await dao.get_user(int(user_id))
        nick = (u or {}).get("username") or ""
        nick = (f"@{nick}" if nick else str(int(user_id)))

        refka = ""
        ref_uid = (u or {}).get("referrer_user_id")
        if ref_uid:
            ref_u = await dao.get_user(int(ref_uid))
            ref_nick = (ref_u or {}).get("username") or ""
            refka = f"@{ref_nick}" if ref_nick else str(int(ref_uid))
        async with _deposit_lock:
            return await asyncio.to_thread(
                _deposit_append_sync, nick, float(amount),
                str(tx_hash or ""), float(ts if ts is not None else time.time()),
                refka, status,
            )
    except Exception as exc:
        log.warning("Sheets Deposit: append(%s) failed (%s): %s",
                    user_id, type(exc).__name__, exc)
        return 0

async def update_deposit_row(sheet_row: int, tx_hash: str = "",
                              status: str = "approved") -> None:
    if not os.getenv("SHEETS_SPREADSHEET_ID", "").strip():
        return
    if not sheet_row:
        return
    try:
        async with _deposit_lock:
            await asyncio.to_thread(
                _deposit_update_sync, int(sheet_row),
                str(tx_hash or ""), status,
            )
    except Exception as exc:
        log.warning("Sheets Deposit: update(row=%s) failed (%s): %s",
                    sheet_row, type(exc).__name__, exc)
