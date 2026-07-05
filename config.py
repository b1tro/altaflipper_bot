import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

load_dotenv()

def _ids(name: str) -> list[int]:
    raw = os.getenv(name, "")
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            try:
                out.append(int(part))
            except ValueError:
                pass
    return out

@dataclass
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    admin_ids: list[int] = field(default_factory=lambda: _ids("ADMIN_IDS"))
    approval_chat_id: int = int(os.getenv("APPROVAL_CHAT_ID", "0") or 0)
    trading_results_chat_id: int = int(os.getenv("TRADING_RESULTS_CHAT_ID", "0") or 0)

    check_log_chat_id: int = int(os.getenv("CHECK_LOG_CHAT_ID", "0") or 0)
    support_username: str = os.getenv("SUPPORT_USERNAME", "support")

    mongo_uri: str = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    mongo_db: str = os.getenv("MONGO_DB", "altaflipper_v2")

    bsc_rpc_url: str = os.getenv("BSC_RPC_URL", "https://bsc-rpc.publicnode.com")
    deposit_poll_interval: int = int(os.getenv("DEPOSIT_POLL_INTERVAL", "5"))

    remote_workdir: str = os.getenv("REMOTE_WORKDIR", "/root/mexc")
    remote_config_dir: str = os.getenv("REMOTE_CONFIG_DIR", "/tmp/altaflipper_configs")
    remote_log_dir: str = os.getenv("REMOTE_LOG_DIR", "/root/mexc/logs/tg_runs")
    python_bin: str = os.getenv("PYTHON_BIN", "/root/mexc/.venv/bin/python")
    script_path: str = os.getenv("SCRIPT_PATH", "altaflipper.py")

    scheduler_tick_sec: int = int(os.getenv("SCHEDULER_TICK_SEC", "2"))
    log_tail_lines: int = int(os.getenv("LOG_TAIL_LINES", "500"))
    session_payment_window_min: int = int(os.getenv("SESSION_PAYMENT_WINDOW_MIN", "30"))

    max_balance_target_delta: float = float(os.getenv("MAX_BALANCE_TARGET_DELTA", "500"))
    
    max_trades_target: int = int(os.getenv("MAX_TRADES_TARGET", "500"))
    
    freeze_per_trade_usd: float = float(os.getenv("FREEZE_PER_TRADE_USD", "0.4"))

    ref_log_chat_id: int = int(os.getenv("REF_LOG_CHAT_ID", "0") or 0)

    # Локальная SQLite-база истории сделок (бот пишет в неё из лог-маркеров
    # TRADE_REC). Дефолт — файл рядом с пакетом бота.
    trades_db_path: str = os.getenv(
        "TRADES_DB_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "trades.sqlite3"),
    )

settings = Settings()
