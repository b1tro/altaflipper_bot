import asyncio
import logging
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from .config import settings
from .db import ensure_indexes, dao
from .handlers import admin as admin_handlers
from .handlers import bitok as bitok_handlers
from .handlers import trading as trading_handlers
from .handlers import user as user_handlers
from .handlers import withdraw_account as wfa_handlers
from .services.payments import payments_loop
from .services.scheduler import (scheduler_loop, daily_digest_loop,
                                 profit_snapshot_loop, auto_concurrency_loop,
                                 dynamic_max_loop,
                                 test_alert_loop,
                                 _servers_state, _new_state)
from .services.scheduler_btc import scheduler_btc_loop
from .services.trades import trades_cleanup_loop

async def _rehydrate_servers_state() -> None:

    db_sessions = await dao.list_sessions_by_status("ready", "sleeping")
    for s in db_sessions:
        if (s.get("kind") or "alt") == "btc":
            continue
        await dao.update_session(s["_id"], status="queued",
                                  server_host="", remote_config="",
                                  remote_log="", pid=0)

    btc_claiming = [s for s in await dao.list_sessions_by_status("claiming")
                    if s.get("kind") == "btc"]
    for s in btc_claiming:
        await dao.update_session(s["_id"], status="queued",
                                  server_host="", pid=0, remote_log="")

    trading = await dao.list_sessions_by_status("trading")
    for s in trading:

        if s.get("kind") == "btc":
            continue
        host = s.get("server_host") or ""
        if not host:
            
            await dao.update_session(s["_id"], status="queued")
            continue
        st = _new_state()
        st["session_id"] = s["_id"]
        st["log_path"] = s.get("remote_log", "")
        st["remote_config"] = s.get("remote_config", "")
        st["pid"] = int(s.get("pid") or 0)
        st["last_log_seen"] = float(s.get("last_log_at") or time.time())
        _servers_state[host] = st

async def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN not set in .env")

    await ensure_indexes()
    await _rehydrate_servers_state()

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(user_handlers.router)
    dp.include_router(wfa_handlers.router)
    dp.include_router(trading_handlers.router)
    dp.include_router(bitok_handlers.router)
    dp.include_router(admin_handlers.router)

    sched_task = asyncio.create_task(scheduler_loop(bot))
    sched_btc_task = asyncio.create_task(scheduler_btc_loop(bot))
    pay_task = asyncio.create_task(payments_loop(bot))
    digest_task = asyncio.create_task(daily_digest_loop(bot))
    snapshot_task = asyncio.create_task(profit_snapshot_loop(bot))
    trades_cleanup_task = asyncio.create_task(trades_cleanup_loop())
    auto_conc_task = asyncio.create_task(auto_concurrency_loop(bot))
    dyn_max_task = asyncio.create_task(dynamic_max_loop())
    test_alert_task = asyncio.create_task(test_alert_loop(bot))

    try:
        await dp.start_polling(bot)
    finally:
        sched_task.cancel()
        sched_btc_task.cancel()
        pay_task.cancel()
        digest_task.cancel()
        snapshot_task.cancel()
        trades_cleanup_task.cancel()
        auto_conc_task.cancel()
        dyn_max_task.cancel()
        test_alert_task.cancel()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
