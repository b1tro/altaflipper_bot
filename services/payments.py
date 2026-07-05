   
import asyncio
import logging
import random
import time
from decimal import Decimal

import httpx

from aiogram import Bot

from ..config import settings
from ..db import dao
from ..i18n import t

log = logging.getLogger(__name__)

USDT_BSC_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_AMOUNT_EPS = Decimal("0.0001")
# Окно «отката» при сканировании держим небольшим: сканируем непрерывно каждые
# несколько секунд, поэтому overlap нужен лишь как страховка от лага/реорга ноды,
# а НЕ для покрытия всего окна оплаты. Большое окно публичные ноды режут
# ("limit exceeded") → код сваливался в медленный пер-блочный fallback.
_INITIAL_LOOKBACK_BLOCKS = 300
_MAX_OVERLAP_BLOCKS = 1500
# Меньше блоков за один запрос = меньше «слепое пятно», если публичная нода
# вернёт странную ошибку на весь диапазон (тогда потеря = 200 блоков ≈ 10 мин,
# а не 800 блоков ≈ 40 мин, до подхвата overlap-ом).
_MAX_BLOCK_RANGE_PER_CALL = 200
_MIN_BLOCK_RANGE_PER_CALL = 1
_RECEIPTS_BATCH_SIZE = 10
# Пер-блочный fallback (receipts) — последний резерв и латентная бомба: жёстко
# ограничиваем диапазон, иначе один тик может молотить минутами.
_MAX_FALLBACK_BLOCKS = 64
# Транзиентные сбои (rate limit/таймаут): повторяем диапазон на других нодах с
# короткой паузой; после исчерпания — мягко прерываем тик (курсор не теряем).
_MAX_TRANSIENT_RETRIES = 6
_TRANSIENT_BACKOFF_SEC = 0.4
_PENDING_BLOCK_BUFFER = 60
_APPROX_SEC_PER_BLOCK = 3.0
_LAST_BLOCK_KEY = "deposit_last_processed_block"

def _rpc_urls() -> list[str]:
    raw = settings.bsc_rpc_url or ""
    urls = [u.strip() for u in raw.replace(";", ",").split(",") if u.strip()]
    return urls or ["https://bsc-rpc.publicnode.com"]

_RPC_URLS = _rpc_urls()
_rpc_idx = 0  # round-robin: «липнем» к рабочей ноде, переключаемся при сбое

def _advance_rpc() -> None:
    """Сдвигаем «липкую» ноду на следующую. Нужно при limit exceeded: некоторые
    ноды (dataseed.bnbchain.org) режут eth_getLogs даже на 1 блоке — на такой
    ноде сужение диапазона бесполезно, спасает только переход на другую."""
    global _rpc_idx
    if _RPC_URLS:
        _rpc_idx = (_rpc_idx + 1) % len(_RPC_URLS)

_wake_event: asyncio.Event | None = None

def kick() -> None:
    ev = _wake_event
    if ev is not None:
        try:
            ev.set()
        except Exception:
            pass

def random_tail() -> int:
    return random.randint(1000, 9999)

def make_exact_amount(requested: float, tail: int) -> float:
    base = int(round(requested * 100))         
    base_str = f"{base / 100:.2f}"
    return float(f"{base_str}{tail:04d}".replace("..", "."))                   

def compose_exact(requested: float) -> float:
                                                                                      
    cents = int(round(requested * 100))
    head = Decimal(cents) / Decimal(100)          
    tail = random.randint(1000, 9999)
    combined = head + Decimal(tail) / Decimal(1_000_000)
    return float(combined.quantize(Decimal("0.000001")))

def _addr_to_topic(addr: str) -> str:
                                                            
    a = addr.lower()
    if a.startswith("0x"):
        a = a[2:]
    return "0x" + a.rjust(64, "0")

def _is_auth_or_transport_error(status: int, resp: dict) -> bool:
    """Ошибки, при которых нужно переключиться на другую ноду (403/401/429/5xx,
    «unauthorized / api key / forbidden»). 'limit exceeded' сюда НЕ относится —
    это валидный ответ, на который вызывающий сужает диапазон."""
    if status == 429 or status == 403 or status == 401 or status >= 500:
        return True
    err = resp.get("error") or {}
    msg = str(err.get("message", "")).lower()
    return ("unauthor" in msg or "api key" in msg or "forbidden" in msg
            or "access denied" in msg or "rate" in msg and "limit" in msg and "exceeded" not in msg)

async def _rpc_call(client: httpx.AsyncClient, method: str, params: list) -> dict:
    """Вызов с фейловером по списку RPC. «Прилипаем» к последней рабочей ноде
    (round-robin старт), при транспортной/auth-ошибке пробуем следующую."""
    global _rpc_idx
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    n = len(_RPC_URLS)
    last_err: Exception | None = None
    for i in range(n):
        idx = (_rpc_idx + i) % n
        url = _RPC_URLS[idx]
        try:
            r = await client.post(url, json=payload, timeout=12)
            try:
                resp = r.json()
            except Exception:
                resp = {}
            if r.status_code >= 400 or _is_auth_or_transport_error(r.status_code, resp):
                last_err = Exception(f"{url}: HTTP {r.status_code} {str(resp.get('error') or '')[:80]}")
                continue
            _rpc_idx = idx  # эта нода жива — держимся за неё
            return resp
        except Exception as exc:
            last_err = exc
            continue
    raise last_err or Exception("all BSC RPC endpoints failed")

async def _eth_block_number(client: httpx.AsyncClient) -> int:
    resp = await _rpc_call(client, "eth_blockNumber", [])
    return int(resp["result"], 16)

def _is_limit_exceeded_error(resp: dict) -> bool:
    err = resp.get("error") or {}
    msg = str(err.get("message", "")).lower()
    return err.get("code") == -32005 or "limit exceeded" in msg

def _is_transient_error(error: dict | None) -> bool:
    """Транзиентные сбои ноды (rate limit / таймаут / транспорт): тот же диапазон
    надо ПОВТОРИТЬ на другой ноде, а НЕ пропускать блоки. drpc отдаёт
    {'code': 15, 'message': 'Too many request'}; таймаут мы маркируем transport."""
    err = error or {}
    if err.get("transport"):
        return True
    msg = str(err.get("message", "")).lower()
    code = err.get("code")
    return (code == 15 or code == 429 or code == -32005
            or "too many request" in msg or "rate" in msg and "limit" in msg
            or "timeout" in msg or "timed out" in msg)

async def _eth_get_logs(client: httpx.AsyncClient, wallet: str,
                       from_block: int, to_block: int) -> tuple[bool, list[dict], dict | None]:
    params = [{
        "address": USDT_BSC_CONTRACT,
        "fromBlock": hex(from_block),
        "toBlock": hex(to_block),
        "topics": [
            TRANSFER_TOPIC,
            None,
            _addr_to_topic(wallet),
        ],
    }]
    try:
        resp = await _rpc_call(client, "eth_getLogs", params)
    except Exception as exc:
        # Все ноды отвалились по транспорту/таймауту — не роняем весь скан,
        # отдаём как транзиентную ошибку, чтобы цикл повторил диапазон.
        log.warning("eth_getLogs transport fail %s-%s: %s", from_block, to_block, exc)
        return False, [], {"transport": True, "message": str(exc)}
    if "error" in resp:
        log.warning("eth_getLogs error: %s", resp["error"])
        return False, [], resp["error"]
    return True, resp.get("result") or [], None

async def _eth_get_block_receipts(client: httpx.AsyncClient, block: int) -> tuple[bool, list[dict], dict | None]:
    resp = await _rpc_call(client, "eth_getBlockReceipts", [hex(block)])
    if "error" in resp:
        log.warning("eth_getBlockReceipts error: %s", resp["error"])
        return False, [], resp["error"]
    return True, resp.get("result") or [], None

def _log_amount_usdt(log_entry: dict) -> Decimal:
                                                                       
    try:
        raw = int(log_entry.get("data", "0x0"), 16)
        return Decimal(raw) / (Decimal(10) ** 18)
    except Exception:
        return Decimal(0)

def _extract_transfers_from_logs(logs: list[dict]) -> list[dict]:
    out = []
    for lg in logs:
        amt = _log_amount_usdt(lg)
        if amt <= 0:
            continue
        out.append({
            "amount": amt,
            "hash": lg.get("transactionHash", ""),
            "block": int(lg.get("blockNumber", "0x0"), 16),
        })
    return out

def _extract_transfers_from_receipts(receipts: list[dict], wallet: str) -> list[dict]:
    wallet_topic = _addr_to_topic(wallet).lower()
    contract = USDT_BSC_CONTRACT.lower()
    topic0 = TRANSFER_TOPIC.lower()
    out = []
    for rec in receipts:
        for lg in rec.get("logs") or []:
            if (lg.get("address") or "").lower() != contract:
                continue
            topics = lg.get("topics") or []
            if len(topics) < 3:
                continue
            if (topics[0] or "").lower() != topic0:
                continue
            if (topics[2] or "").lower() != wallet_topic:
                continue
            amt = _log_amount_usdt(lg)
            if amt <= 0:
                continue
            out.append({
                "amount": amt,
                "hash": lg.get("transactionHash", ""),
                "block": int(lg.get("blockNumber", "0x0"), 16),
            })
    return out

async def _fetch_recent_transfers_via_receipts(client: httpx.AsyncClient, wallet: str,
                                               from_block: int, to_block: int) -> list[dict]:
    out: list[dict] = []
    block = from_block
    while block <= to_block:
        batch_end = min(to_block, block + _RECEIPTS_BATCH_SIZE - 1)
        results = await asyncio.gather(
            *(_eth_get_block_receipts(client, b) for b in range(block, batch_end + 1))
        )
        for offset, (ok, receipts, _error) in enumerate(results):
            current_block = block + offset
            if not ok:
                log.warning("BSC receipts fallback aborted at block %s", current_block)
                return out
            out.extend(_extract_transfers_from_receipts(receipts, wallet))
            await dao.set_setting(_LAST_BLOCK_KEY, current_block)
        block = batch_end + 1
    return out

def _pending_overlap_blocks(pending: list[dict]) -> int:
    if not pending:
        return _INITIAL_LOOKBACK_BLOCKS
    now = time.time()
    oldest_created_at = min(float(d.get("created_at") or now) for d in pending)
    age_sec = max(0.0, now - oldest_created_at)
    dynamic = int(age_sec / _APPROX_SEC_PER_BLOCK) + _PENDING_BLOCK_BUFFER
    return min(_MAX_OVERLAP_BLOCKS, max(_INITIAL_LOOKBACK_BLOCKS, dynamic))

async def _fetch_recent_transfers(wallet: str, pending: list[dict] | None = None) -> list[dict]:

    if not wallet:
        return []

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            head = await _eth_block_number(client)
            last_processed = int(await dao.get_setting(_LAST_BLOCK_KEY, 0) or 0)
            overlap_blocks = _pending_overlap_blocks(pending or [])
            overlap_start = max(0, head - overlap_blocks)
            if last_processed <= 0:
                last_processed = overlap_start
            cursor = min(last_processed + 1, overlap_start)
            if cursor > head:
                return []
            transfers: list[dict] = []

            chunk = _MAX_BLOCK_RANGE_PER_CALL
            b = cursor
            node_tries = 0       # сколько нод отказали limit exceeded на текущем (b, chunk)
            transient_tries = 0  # повторов из-за rate limit / таймаута на текущем диапазоне
            nontransient_node_tries = 0  # сколько нод вернули НЕ-транзиентную ошибку на (b, chunk)
            while b <= head:
                end = min(head, b + chunk - 1)
                ok, batch, error = await _eth_get_logs(client, wallet, b, end)
                if ok:
                    transfers.extend(_extract_transfers_from_logs(batch))
                    await dao.set_setting(_LAST_BLOCK_KEY, end)
                    b = end + 1
                    node_tries = 0
                    transient_tries = 0
                    nontransient_node_tries = 0
                    if chunk < _MAX_BLOCK_RANGE_PER_CALL:
                        chunk = min(_MAX_BLOCK_RANGE_PER_CALL, chunk * 2)
                    continue
                # Rate limit / таймаут / транспорт: НЕ пропускаем блоки и НЕ роняем
                # тик — повторяем тот же диапазон на другой ноде с короткой паузой.
                # limit exceeded (-32005) сюда не попадает — он обрабатывается
                # сужением диапазона ниже.
                if _is_transient_error(error) and not _is_limit_exceeded_error({"error": error}):
                    transient_tries += 1
                    if transient_tries > _MAX_TRANSIENT_RETRIES:
                        log.warning("BSC eth_getLogs транзиентные сбои на %s-%s, прерываю тик "
                                    "(курсор=%s, продолжу со след. тика)", b, end, b - 1)
                        break
                    _advance_rpc()
                    await asyncio.sleep(_TRANSIENT_BACKOFF_SEC)
                    continue
                if _is_limit_exceeded_error({"error": error}):
                    # Сначала перебираем другие ноды на ТОМ ЖЕ диапазоне — limit
                    # exceeded обычно нодоспецифичен (плохая нода режет всё, вплоть
                    # до 1 блока), а не следствие объёма логов. Сужаем чанк только
                    # когда диапазон отвергли ВСЕ ноды.
                    if node_tries < len(_RPC_URLS) - 1:
                        node_tries += 1
                        _advance_rpc()
                        continue
                    node_tries = 0
                    if chunk > _MIN_BLOCK_RANGE_PER_CALL:
                        new_chunk = max(_MIN_BLOCK_RANGE_PER_CALL, chunk // 2)
                        log.warning("BSC eth_getLogs limit exceeded на всех нодах %s-%s, сужаю чанк %s→%s",
                                    b, end, chunk, new_chunk)
                        chunk = new_chunk
                        continue
                # Если нода не отдаёт диапазон (history pruned, неизвестный
                # метод и т.п.) — пер-блочный fallback на узком окне; иначе
                # ОБЯЗАТЕЛЬНО продвигаем курсор вперёд, но только когда пропуск
                # уже подтверждён ВСЕМИ доступными нодами: раньше первый же
                # мусорный ответ одной ноды приводил к тихому проскакиванию
                # 800 блоков ≈ 40 мин — депозиты в них подхватывались только
                # через overlap, что давало те самые «30-минутные» задержки.
                err_msg = str((error or {}).get("message", "")).lower()
                err_code = (error or {}).get("code")
                pruned = (err_code == -32701 or "pruned" in err_msg
                          or "history" in err_msg and "not" in err_msg)
                span = end - b + 1

                # 1) pruned — реальная невозможность отдать диапазон, идём в
                # receipts-fallback / пропуск как раньше.
                # 2) Не-транзиентная ошибка без pruned — сначала перебираем
                # остальные ноды на ТОМ ЖЕ (b, end). Если все отказали
                # одинаково — тогда либо receipts-fallback (span мал), либо
                # прерываем тик (курсор не двигаем, повторим следующим тиком).
                if not pruned:
                    if nontransient_node_tries < len(_RPC_URLS) - 1:
                        nontransient_node_tries += 1
                        _advance_rpc()
                        log.warning("BSC eth_getLogs не-транзиентная ошибка %s-%s "
                                    "на %s: %s — пробую другую ноду",
                                    b, end, _RPC_URLS[_rpc_idx],
                                    err_msg[:80] or err_code)
                        continue
                    nontransient_node_tries = 0
                    if span > _MAX_FALLBACK_BLOCKS:
                        log.warning("BSC eth_getLogs не-транзиентная ошибка %s-%s "
                                    "на ВСЕХ нодах, прерываю тик (курсор=%s, повторю "
                                    "следующим тиком): %s", b, end, b - 1,
                                    err_msg[:80] or err_code)
                        break

                if not pruned and span <= _MAX_FALLBACK_BLOCKS:
                    log.warning("BSC receipts fallback at blocks %s-%s (%s бл.)", b, end, span)
                    transfers.extend(await _fetch_recent_transfers_via_receipts(client, wallet, b, end))
                else:
                    log.warning("BSC eth_getLogs пропуск %s-%s (%s бл.): %s — двигаю курсор",
                                b, end, span, err_msg[:80] or err_code)
                # Двигаем курсор и last_processed_block ТОЛЬКО когда пропуск
                # неизбежен (pruned) — иначе повторим на следующем тике.
                await dao.set_setting(_LAST_BLOCK_KEY, end)
                b = end + 1
                nontransient_node_tries = 0
    except Exception as exc:
        log.warning("BSC RPC fetch failed: %s", exc)
        return []
    return transfers

async def _credit_deposit(bot: Bot, deposit: dict) -> None:
    user_id = deposit["user_id"]
    amount = float(deposit["amount_exact"])
    await dao.adjust_deposit(user_id, free_delta=amount)
    try:
        from . import sheets
        await sheets.upsert_user_row(user_id)

        sheet_row = int(deposit.get("sheet_row") or 0)
        tx_hash = str(deposit.get("tx_hash") or "")
        if sheet_row:
            await sheets.update_deposit_row(sheet_row, tx_hash=tx_hash, status="approved")
        else:
            # Фолбэк: запись о пендинге не была создана (старые депозиты / сбой
            # Sheets при создании) — допишем строкой со статусом approved.
            await sheets.append_deposit_row(
                user_id, amount, tx_hash=tx_hash, status="approved",
            )
    except Exception:
        pass
    user = await dao.get_user(user_id)
    lang = (user or {}).get("lang", "ru")
    from .. import keyboards as kb
    from ..handlers.user import _render_main
    try:
        await bot.send_message(
            user_id,
            t(lang, "deposit_credited", amount=f"{amount:.6f}"),
            reply_markup=kb.kb_dismiss(),
        )
    except Exception:
        pass
    try:
        await _render_main(bot, user_id)
    except Exception:
        pass
    
    from ..config import settings as _settings
    if _settings.approval_chat_id:
        try:
            import html as _html
            nick = (user or {}).get("username") or ""
            user_label = f"@{nick} ({user_id})" if nick else str(user_id)

            balance_after = float((user or {}).get("deposit_free") or 0)
            await bot.send_message(
                _settings.approval_chat_id,
                t(lang, "deposit_admin_log",
                  user_label=_html.escape(user_label),
                  amount=f"{amount:.6f}",
                  tx=_html.escape(str(deposit.get("tx_hash") or "")),
                  balance_after=f"{balance_after:.2f}"),
            )
        except Exception:
            pass

async def payments_loop(bot: Bot) -> None:
    global _wake_event
    _wake_event = asyncio.Event()
    while True:
        try:
            pending = await dao.list_pending_deposits()
            now = time.time()

            still_pending = []
            for d in pending:
                if d["expires_at"] <= now:
                    await dao.mark_deposit_expired(d["_id"])
                    try:
                        from . import sheets as _sheets
                        sheet_row = int(d.get("sheet_row") or 0)
                        if sheet_row:
                            await _sheets.update_deposit_row(
                                sheet_row, tx_hash="", status="expired",
                            )
                    except Exception:
                        pass
                    try:
                        user = await dao.get_user(d["user_id"])
                        lang = (user or {}).get("lang", "ru")
                        from .. import keyboards as kb
                        await bot.send_message(d["user_id"], t(lang, "deposit_expired"),
                                               reply_markup=kb.kb_dismiss())
                    except Exception:
                        pass
                else:
                    still_pending.append(d)

            if still_pending:
                wallet = await dao.get_wallet()
                _t0 = time.time()
                txs = await _fetch_recent_transfers(wallet, still_pending)
                _dt = time.time() - _t0
                if _dt > 3.0:
                    log.warning("BSC scan занял %.1fs (pending=%d) — проверьте RPC",
                                _dt, len(still_pending))
                for tx in txs:
                    amt = tx["amount"]
                    txh = tx["hash"]
                    for d in list(still_pending):
                        target = Decimal(str(d["amount_exact"]))
                        if abs(amt - target) <= _AMOUNT_EPS:
                            await dao.mark_deposit_paid(d["_id"], txh)
                            d["tx_hash"] = txh
                            latency = time.time() - float(d.get("created_at") or now)
                            log.info("deposit detected user=%s amount=%s через %.1fs после заявки",
                                     d.get("user_id"), d.get("amount_exact"), latency)
                            await _credit_deposit(bot, d)
                            still_pending.remove(d)
                            break
        except Exception as exc:
            log.warning("payments tick failed: %s", exc)
        
        try:
            await asyncio.wait_for(_wake_event.wait(), timeout=settings.deposit_poll_interval)
        except asyncio.TimeoutError:
            pass
        _wake_event.clear()
