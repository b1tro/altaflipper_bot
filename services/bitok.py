import asyncio
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Optional

import asyncssh

def _resolve_bitok_dir() -> Path:
    env = os.getenv("BITOK_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    candidates = [
        Path.cwd() / "bitok",
        Path(__file__).resolve().parent.parent.parent / "bitok",
        Path(__file__).resolve().parent.parent / "bitok",
    ]
    for c in candidates:
        if c.exists() and c.is_dir():
            return c
    return candidates[0]

BITOK_DIR = _resolve_bitok_dir()
SCRIPT_NAME = "bitokflipper.py"
REQ_NAME = "requirements.txt"
CONFIG_NAME = "config.json"

REMOTE_WORKDIR = "/root/bitok"
REMOTE_VENV = f"{REMOTE_WORKDIR}/.venv"
REMOTE_PYTHON = f"{REMOTE_VENV}/bin/python"
REMOTE_PIP = f"{REMOTE_VENV}/bin/pip"
REMOTE_LOG_DIR = f"{REMOTE_WORKDIR}/logs"
REMOTE_ENTRY_LOGS = f"{REMOTE_WORKDIR}/entry.logs"

def _ensure_dir() -> None:
    BITOK_DIR.mkdir(parents=True, exist_ok=True)

def local_script_path() -> Path:
    return BITOK_DIR / SCRIPT_NAME

def local_req_path() -> Path:
    return BITOK_DIR / REQ_NAME

def local_config_path() -> Path:
    return BITOK_DIR / CONFIG_NAME

def has_script() -> bool:
    return local_script_path().exists()

def has_req() -> bool:
    return local_req_path().exists()

def has_config() -> bool:
    return local_config_path().exists()

def save_script(data: bytes) -> int:
    _ensure_dir()
    p = local_script_path()
    p.write_bytes(data)
    return p.stat().st_size

def save_requirements(data: bytes) -> int:
    _ensure_dir()
    p = local_req_path()
    p.write_bytes(data)
    return p.stat().st_size

def save_config(data: bytes) -> dict:
    _ensure_dir()
    parsed = json.loads(data.decode("utf-8"))
    local_config_path().write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return parsed

def read_config() -> Optional[dict]:
    if not has_config():
        return None
    try:
        return json.loads(local_config_path().read_text(encoding="utf-8"))
    except Exception:
        return None

def write_config(cfg: dict) -> None:
    _ensure_dir()
    local_config_path().write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

def delete_config() -> None:
    p = local_config_path()
    if p.exists():
        p.unlink()

async def _connect(srv: dict) -> asyncssh.SSHClientConnection:
    return await asyncssh.connect(
        srv["host"],
        port=int(srv["port"]),
        username=srv["user"],
        password=srv["password"],
        known_hosts=None,
        connect_timeout=15,
    )

async def ping(srv: dict, timeout: int = 5) -> bool:
    try:
        conn = await asyncio.wait_for(_connect(srv), timeout=timeout)
        try:
            r = await conn.run("echo ok", check=False)
        finally:
            conn.close()
        return (r.stdout or "").strip() == "ok"
    except Exception:
        return False

async def provision(srv: dict, pip_timeout: int = 600) -> tuple[bool, str]:
    if not (has_script() and has_req()):
        return False, "В кэше бота нет bitokflipper.py или requirements.txt — залейте их."
    try:
        async with await _connect(srv) as conn:
            await conn.run(
                f"mkdir -p {shlex.quote(REMOTE_WORKDIR)} {shlex.quote(REMOTE_LOG_DIR)}",
                check=True,
            )
            chk = await conn.run(f"test -x {shlex.quote(REMOTE_PYTHON)}", check=False)
            if chk.exit_status != 0:
                r = await conn.run(
                    f"python3 -m venv {shlex.quote(REMOTE_VENV)} 2>&1",
                    check=False,
                )
                if r.exit_status != 0:
                    return False, f"venv: {(r.stdout or r.stderr or '')[-300:]}"
            async with conn.start_sftp_client() as sftp:
                await sftp.put(str(local_script_path()),
                               f"{REMOTE_WORKDIR}/{SCRIPT_NAME}")
                await sftp.put(str(local_req_path()),
                               f"{REMOTE_WORKDIR}/{REQ_NAME}")
            cmd = (
                f"{shlex.quote(REMOTE_PIP)} install --upgrade pip 2>&1 | tail -n 3; "
                f"{shlex.quote(REMOTE_PIP)} install -r "
                f"{shlex.quote(f'{REMOTE_WORKDIR}/{REQ_NAME}')} 2>&1"
            )
            r = await asyncio.wait_for(conn.run(cmd, check=False), timeout=pip_timeout)
            if r.exit_status != 0:
                return False, f"pip: {((r.stdout or '') + (r.stderr or ''))[-400:]}"
            chk = await conn.run(
                f"{shlex.quote(REMOTE_PYTHON)} -c "
                f"{shlex.quote('import requests, websocket')} 2>&1",
                check=False,
            )
            if chk.exit_status != 0:
                return False, f"imports: {(chk.stdout or chk.stderr or '')[-300:]}"
        return True, "Установка завершена."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

async def sync_files(srv: dict) -> tuple[bool, str]:
    if not has_script():
        return False, "Нет bitokflipper.py в кэше бота."
    try:
        async with await _connect(srv) as conn:
            await conn.run(f"mkdir -p {shlex.quote(REMOTE_WORKDIR)}", check=True)
            async with conn.start_sftp_client() as sftp:
                await sftp.put(str(local_script_path()),
                               f"{REMOTE_WORKDIR}/{SCRIPT_NAME}")
                if has_req():
                    await sftp.put(str(local_req_path()),
                                   f"{REMOTE_WORKDIR}/{REQ_NAME}")
        return True, "Файлы залиты."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

async def push_config(srv: dict) -> tuple[bool, str]:
    if not has_config():
        return False, "Конфиг не загружен в бот."
    try:
        async with await _connect(srv) as conn:
            await conn.run(f"mkdir -p {shlex.quote(REMOTE_WORKDIR)}", check=True)
            async with conn.start_sftp_client() as sftp:
                await sftp.put(str(local_config_path()),
                               f"{REMOTE_WORKDIR}/{CONFIG_NAME}")
        return True, "Конфиг залит."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

def prepare_session_config(template: dict, web_cookie: str,
                           leverage: int,
                           position_override_usd: float = 0.0,
                           rest_min_sec: int | None = None,
                           rest_max_sec: int | None = None,
                           mode: str | None = None,
                           trade_interval_sec: int | None = None,
                           imbalance_ratio: float | None = None,
                           sustained_imbalance_ratio: float | None = None,
                           sustained_imbalance_sec: int | None = None,
                           sustained_jitter_sec: int | None = None,
                           trade_interval_jitter_sec: int | None = None,
                           min_strong_side_usd: float | None = None) -> dict:
    import copy
    cfg = copy.deepcopy(template or {})
    accs = cfg.get("accounts") or []
    if not accs:
        accs = [{"name": "user", "enabled": True}]
    accs[0]["web_cookie"] = web_cookie
    accs[0]["enabled"] = True
    accs[0].setdefault("name", "user")
    accs[0].setdefault("mtoken", "")
    accs[0].setdefault("mhash", "")
    accs[0].setdefault("full_cookie_string", "")
    cfg["accounts"] = [accs[0]]
    trading = cfg.setdefault("trading", {})
    trading["leverage"] = int(leverage)

    if rest_min_sec is not None:
        trading["rest_min_sec"] = int(rest_min_sec)
    if rest_max_sec is not None:
        trading["rest_max_sec"] = int(rest_max_sec)
    # Режим входа: imbalance (по умолчанию) или interval (те же условия объёма,
    # но вход не чаще 1 раза в trade_interval_sec от закрытия).
    if mode is not None:
        trading["mode"] = "interval" if str(mode) == "interval" else "imbalance"
    if trade_interval_sec is not None:
        trading["trade_interval_sec"] = int(trade_interval_sec)
    # Параметры сигнала (общие для обоих режимов): коэф дисбаланса ×N,
    # удержание перевеса ×M ≥K сек, минимальный объём сильной стороны в $.
    if imbalance_ratio is not None:
        trading["imbalance_ratio"] = float(imbalance_ratio)
    if sustained_imbalance_ratio is not None:
        trading["sustained_imbalance_ratio"] = float(sustained_imbalance_ratio)
    if sustained_imbalance_sec is not None:
        trading["sustained_imbalance_sec"] = int(sustained_imbalance_sec)
    if sustained_jitter_sec is not None:
        trading["sustained_jitter_sec"] = int(sustained_jitter_sec)
    if trade_interval_jitter_sec is not None:
        trading["trade_interval_jitter_sec"] = int(trade_interval_jitter_sec)
    if min_strong_side_usd is not None:
        trading["min_strong_side_usd"] = float(min_strong_side_usd)
    if position_override_usd and position_override_usd > 0:

        trading["position_max_usd"] = float(position_override_usd)

        try:
            tmpl_min = float(trading.get("position_min_usd") or 0)
        except (TypeError, ValueError):
            tmpl_min = 0.0
        if tmpl_min > position_override_usd:
            trading["position_min_usd"] = float(position_override_usd)
    
    cfg.setdefault("symbol", {})
    cfg["symbol"].setdefault("binance_spot", "btcusdt")
    cfg["symbol"].setdefault("binance_futures", "btcusdt")
    cfg["symbol"]["mexc"] = "BTC_USDT"
    return cfg

async def push_session_config(srv: dict, cfg: dict) -> tuple[bool, str]:
    try:
        payload = json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8")
        async with await _connect(srv) as conn:
            await conn.run(f"mkdir -p {shlex.quote(REMOTE_WORKDIR)}", check=True)
            async with conn.start_sftp_client() as sftp:
                async with sftp.open(f"{REMOTE_WORKDIR}/{CONFIG_NAME}", "wb") as f:
                    await f.write(payload)
        return True, "Конфиг залит."
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

async def clear_entry_logs(srv: dict) -> None:
    try:
        async with await _connect(srv) as conn:
            await conn.run(f": > {shlex.quote(REMOTE_ENTRY_LOGS)}", check=False)
    except Exception:
        pass

async def start(srv: dict) -> tuple[int, str]:
    log_path = f"{REMOTE_LOG_DIR}/run_{int(time.time())}.log"
    pid_file = f"{log_path}.pid"
    startup = (
        f"cd {shlex.quote(REMOTE_WORKDIR)} && "
        f"exec {shlex.quote(REMOTE_PYTHON)} {shlex.quote(SCRIPT_NAME)} "
        f"{shlex.quote(f'{REMOTE_WORKDIR}/{CONFIG_NAME}')}"
    )
    cmd = (
        f"mkdir -p {shlex.quote(REMOTE_LOG_DIR)} && "
        f": > {shlex.quote(log_path)} && "
        f"( nohup sh -lc {shlex.quote(startup)} "
        f">> {shlex.quote(log_path)} 2>&1 < /dev/null & "
        f"echo $! > {shlex.quote(pid_file)} ) </dev/null >/dev/null 2>&1 && "
        f"sleep 0.3 && cat {shlex.quote(pid_file)}"
    )
    async with await _connect(srv) as conn:
        result = await conn.run(cmd, check=True, timeout=20)
    try:
        pid = int((result.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        pid = 0
    return pid, log_path

async def is_running(srv: dict, pid: int) -> bool:
    if not pid:
        return False
    try:
        async with await _connect(srv) as conn:
            r = await conn.run(f"kill -0 {int(pid)} >/dev/null 2>&1; echo $?",
                                check=True)
        return (r.stdout or "").strip().endswith("0")
    except Exception:
        return False

async def stop(srv: dict, pid: int = 0) -> None:
    cmds = []
    if pid:
        cmds.append(
            f"kill -TERM {int(pid)} >/dev/null 2>&1; "
            f"sleep 1; "
            f"kill -KILL {int(pid)} >/dev/null 2>&1; true"
        )
    cmds.append(
        f"pkill -TERM -f {shlex.quote(SCRIPT_NAME)} >/dev/null 2>&1; "
        f"sleep 1; "
        f"pkill -KILL -f {shlex.quote(SCRIPT_NAME)} >/dev/null 2>&1; true"
    )
    async with await _connect(srv) as conn:
        for cmd in cmds:
            await conn.run(cmd, check=False)

async def tail_log(srv: dict, log_path: str, lines: int = 200,
                   max_chars: int = 6000) -> str:
    if not log_path:
        return ""
    cmd = f"tail -n {int(lines)} {shlex.quote(log_path)} 2>&1 || true"
    async with await _connect(srv) as conn:
        r = await conn.run(cmd, check=False)
    text = (r.stdout or "").strip()
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text

async def latest_log_path(srv: dict) -> str:
    cmd = (
        f"ls -1t {shlex.quote(REMOTE_LOG_DIR)}/*.log 2>/dev/null | head -n 1 || true"
    )
    try:
        async with await _connect(srv) as conn:
            r = await conn.run(cmd, check=False)
        out = (r.stdout or "").strip().splitlines()
        return out[0] if out else ""
    except Exception:
        return ""

async def fetch_entry_logs(srv: dict, max_chars: int = 200_000) -> str:
    cmd = (
        f"if [ -f {shlex.quote(REMOTE_ENTRY_LOGS)} ]; then "
        f"tail -c {int(max_chars)} {shlex.quote(REMOTE_ENTRY_LOGS)}; fi"
    )
    try:
        async with await _connect(srv) as conn:
            r = await conn.run(cmd, check=False)
        return r.stdout or ""
    except Exception:
        return ""

_PNL_RE = re.compile(
    r"PNL side=(?P<side>LONG|SHORT)\s+realized=(?P<realized>[-+\d.]+)\s+"
    r"total=(?P<total>[-+\d.]+)\s+trades=(?P<trades>\d+)\s+balance=(?P<balance>[^\s]+)"
)
_ENTRY_RE = re.compile(r"\bENTRY side=(?P<side>LONG|SHORT)")

_ENTRY_NOTIONAL_RE = re.compile(r"\bENTRY .*?notional=(?P<notional>[\d.]+)")
_EXIT_RE = re.compile(r"\bEXIT side=(?P<side>LONG|SHORT)\s+reason=(?P<reason>\S+)")
_KILL_RE = re.compile(r"\bKILL_SWITCH reason=(?P<reason>\S+)")

_KILL_SRC_RE = re.compile(r"\bKILL_SWITCH .*?src=(?P<src>\S+)")
_KILL_RAW_RE = re.compile(r"\bKILL_SWITCH .*?raw=(?P<raw>.+)$")
_REJECT_RE = re.compile(r"\bENTRY_REJECT")
_TIMEOUT_RE = re.compile(r"\bTIMEOUT side=")
_EXCH_STOP_RE = re.compile(r"\bEXCHANGE_STOP side=")
_SESSION_START_RE = re.compile(r"\bSESSION_START ts=(?P<ts>[\d.]+)")
_SESSION_END_RE = re.compile(r"\bSESSION_END ts=(?P<ts>[\d.]+)")
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")

def parse_entry_logs(text: str, since_ts: Optional[float] = None) -> dict:
    last_pnl_total = 0.0
    last_pnl_realized = 0.0
    last_trades = 0
    last_balance: Optional[float] = None
    realized_per_trade: list[float] = []
    notional_per_entry: list[float] = []
    n_entries = 0
    n_exits = 0
    n_rejects = 0
    n_timeouts = 0
    n_exchange_stops = 0
    kill_switch = ""
    kill_switch_src = ""
    kill_switch_raw = ""
    longs = 0
    shorts = 0
    wins = 0
    losses = 0
    sum_realized = 0.0
    started_at = since_ts or 0.0
    last_event_ts = 0.0
    session_started_explicit = False

    in_window = since_ts is None

    for line in text.splitlines():
        m_ts = _TS_RE.match(line)
        if m_ts:
            try:
                t_struct = time.strptime(m_ts.group(1), "%Y-%m-%d %H:%M:%S")
                line_ts = time.mktime(t_struct)
            except Exception:
                line_ts = 0.0
        else:
            line_ts = 0.0

        m_ss = _SESSION_START_RE.search(line)
        if m_ss:
            try:
                ts_val = float(m_ss.group("ts"))
            except Exception:
                ts_val = line_ts
            if since_ts is None or ts_val >= since_ts:
                started_at = ts_val
                session_started_explicit = True
                in_window = True
                n_entries = n_exits = n_rejects = n_timeouts = n_exchange_stops = 0
                longs = shorts = wins = losses = 0
                sum_realized = 0.0
                last_pnl_total = 0.0
                last_trades = 0
                last_balance = None
                kill_switch = ""
                realized_per_trade = []
                notional_per_entry = []
            continue

        if since_ts is not None and not in_window:
            if line_ts and line_ts >= since_ts:
                in_window = True
            else:
                continue

        if line_ts:
            last_event_ts = line_ts

        if _ENTRY_RE.search(line):
            n_entries += 1
            side = _ENTRY_RE.search(line).group("side")
            if side == "LONG":
                longs += 1
            else:
                shorts += 1
            m_not = _ENTRY_NOTIONAL_RE.search(line)
            if m_not:
                try:
                    notional_per_entry.append(float(m_not.group("notional")))
                except (TypeError, ValueError):
                    pass
            continue
        m_exit = _EXIT_RE.search(line)
        if m_exit:
            n_exits += 1
            continue
        if _REJECT_RE.search(line):
            n_rejects += 1
            continue
        if _TIMEOUT_RE.search(line):
            n_timeouts += 1
            continue
        if _EXCH_STOP_RE.search(line):
            n_exchange_stops += 1
            continue
        m_pnl = _PNL_RE.search(line)
        if m_pnl:
            try:
                last_pnl_realized = float(m_pnl.group("realized"))
                last_pnl_total = float(m_pnl.group("total"))
                last_trades = int(m_pnl.group("trades"))
                sum_realized += last_pnl_realized
                realized_per_trade.append(last_pnl_realized)
                if last_pnl_realized >= 0:
                    wins += 1
                else:
                    losses += 1
                bal_raw = m_pnl.group("balance")
                if bal_raw != "unknown":
                    try:
                        last_balance = float(bal_raw)
                    except ValueError:
                        pass
            except Exception:
                pass
            continue
        m_kill = _KILL_RE.search(line)
        if m_kill:
            kill_switch = m_kill.group("reason")
            m_src = _KILL_SRC_RE.search(line)
            if m_src:
                kill_switch_src = m_src.group("src")
            m_raw = _KILL_RAW_RE.search(line)
            if m_raw:
                kill_switch_raw = m_raw.group("raw").strip()
            continue
        if _SESSION_END_RE.search(line):
            pass

    return {
        "started_at": started_at,
        "last_event_ts": last_event_ts,
        "session_started_explicit": session_started_explicit,
        "n_entries": n_entries,
        "n_exits": n_exits,
        "n_rejects": n_rejects,
        "n_timeouts": n_timeouts,
        "n_exchange_stops": n_exchange_stops,
        "longs": longs,
        "shorts": shorts,
        "wins": wins,
        "losses": losses,
        "trades_total_log": last_trades,
        "pnl_total_log": last_pnl_total,
        "pnl_sum_realized": sum_realized,
        "last_pnl_realized": last_pnl_realized,
        "last_balance": last_balance,
        "kill_switch": kill_switch,
        "kill_switch_src": kill_switch_src,
        "kill_switch_raw": kill_switch_raw,
        "realized_per_trade": realized_per_trade,
        "notional_per_entry": notional_per_entry,
    }

def fmt_duration(seconds: float) -> str:
    if seconds <= 0:
        return "—"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}ч {m}м {sec}с"
    if m:
        return f"{m}м {sec}с"
    return f"{sec}с"
