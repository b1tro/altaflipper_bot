import html
import json
import time
from datetime import datetime
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BufferedInputFile, CallbackQuery, Document,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

from ..config import settings
from ..db import dao
from ..services import bitok as bsvc
from ..ui import render

router = Router()

EDITABLE_FIELDS: dict[str, tuple[type, str]] = {
    "leverage": (int, "leverage"),
    "position_min_usd": (float, "position_min_usd"),
    "position_max_usd": (float, "position_max_usd"),
    "stop_loss_usd": (float, "stop_loss_usd"),
    "trail_stop_distance_usd": (float, "trail_stop_distance_usd"),
    "stop_update_interval_sec": (float, "stop_update_interval_sec"),
    "max_hold_sec": (int, "max_hold_sec"),
    "drawdown_kill_usd": (float, "drawdown_kill_usd"),
    "imbalance_ratio": (float, "imbalance_ratio"),
    "sustained_imbalance_ratio": (float, "sustained_imbalance_ratio"),
    "sustained_imbalance_sec": (float, "sustained_imbalance_sec"),
    "min_strong_side_usd": (float, "min_strong_side_usd"),
    "zero_fee_target_pct": (float, "zero_fee_target_pct"),
    "cooldown_after_fail_sec": (int, "cooldown_after_fail_sec"),
    "cooldown_after_stop_sec": (int, "cooldown_after_stop_sec"),
    "rest_min_sec": (int, "rest_min_sec"),
    "rest_max_sec": (int, "rest_max_sec"),
}

class BFSM(StatesGroup):
    wait_script_file = State()
    wait_req_file = State()
    wait_config_file = State()
    wait_field_value = State()
    wait_server_host = State()
    wait_server_port = State()
    wait_server_user = State()
    wait_server_password = State()

def _is_admin(uid: int) -> bool:
    return uid in settings.admin_ids

async def _delete_msg(msg: Message) -> None:
    try:
        await msg.delete()
    except Exception:
        pass

def _fmt_ts(ts: float) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "—"

def _kb_main(has_script: bool, has_req: bool,
             has_config: bool) -> InlineKeyboardMarkup:

    rows: list[list[InlineKeyboardButton]] = []
    rows.append([InlineKeyboardButton(text="📎 Залить bitokflipper.py",
                                       callback_data="bk_upload_script")])
    rows.append([InlineKeyboardButton(text="📎 Залить requirements.txt",
                                       callback_data="bk_upload_req")])
    rows.append([InlineKeyboardButton(text="🪙 Шаблон конфига",
                                       callback_data="bk_cfg")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад в Скрипты",
                                       callback_data="adm_scripts")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def _render_main(bot: Bot, uid: int) -> None:
    files = await dao.get_bitok_files_meta()
    cfg_meta = await dao.get_bitok_config_meta()
    cfg = (cfg_meta or {}).get("config") or bsvc.read_config()

    has_script = bsvc.has_script()
    has_req = bsvc.has_req()
    has_config = bool(cfg)

    for name, exists in ((bsvc.SCRIPT_NAME, has_script), (bsvc.REQ_NAME, has_req)):
        if exists and not files.get(name):
            try:
                p = bsvc.BITOK_DIR / name
                await dao.set_bitok_file_meta(name, p.stat().st_mtime, p.stat().st_size)
                files[name] = {"uploaded_at": p.stat().st_mtime,
                                "size": p.stat().st_size}
            except Exception:
                pass
    if has_config and not cfg_meta:
        try:
            await dao.set_bitok_config_meta(cfg)
        except Exception:
            pass

    try:
        active = await dao.bitok_hosts_with_active_session()
        queued = await dao.btc_queue_size()
    except Exception:
        active, queued = set(), 0
    lines = [
        f"🪙 <b>Bitok (шаблон + файлы)</b>",
        f"Активных BTC-сессий: <b>{len(active)}</b>  ·  в очереди: <b>{queued}</b>",
        "",
    ]

    def _file_line(name: str, exists_on_disk: bool) -> str:
        if not exists_on_disk:
            return f"• {name}: ❌ нет"
        meta = files.get(name) or {}
        ts = meta.get("uploaded_at") or 0
        size = int(meta.get("size") or 0)
        if ts:
            return f"• {name}: ✅ {_fmt_ts(ts)} ({size} байт)"
        return f"• {name}: ✅ есть ({size} байт)" if size else f"• {name}: ✅ есть"

    lines.append(f"Папка: <code>{html.escape(str(bsvc.BITOK_DIR))}</code>")
    lines.append("Файлы:")
    lines.append(_file_line(bsvc.SCRIPT_NAME, has_script))
    lines.append(_file_line(bsvc.REQ_NAME, has_req))
    if cfg:
        sym = ((cfg.get("symbol") or {}).get("mexc")) or "—"
        lev = ((cfg.get("trading") or {}).get("leverage")) or "—"
        lines.append(f"• {bsvc.CONFIG_NAME}: ✅ {html.escape(str(sym))} · lev {lev}")
    else:
        lines.append(f"• {bsvc.CONFIG_NAME}: ❌ нет")

    text = "\n".join(lines)
    kb = _kb_main(has_script, has_req, bool(cfg))
    await render(bot, uid, text, kb)

@router.callback_query(F.data == "bk_main")
async def on_bk_main(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    await _render_main(bot, cb.from_user.id)
    await cb.answer()

def _kb_back_bk() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⬅️ Назад", callback_data="bk_main"),
    ]])

@router.callback_query(F.data == "bk_upload_script")
async def on_bk_upload_script(cb: CallbackQuery, bot: Bot,
                               state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.set_state(BFSM.wait_script_file)
    await render(bot, cb.from_user.id,
                 "📎 Пришлите файл <b>bitokflipper.py</b> документом.",
                 _kb_back_bk())
    await cb.answer()

@router.message(BFSM.wait_script_file, F.document)
async def on_bk_script_file(msg: Message, bot: Bot,
                             state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    doc: Document = msg.document
    await _delete_msg(msg)
    file = await bot.get_file(doc.file_id)
    bio = await bot.download_file(file.file_path)
    data = bio.read()
    size = bsvc.save_script(data)
    await dao.set_bitok_file_meta(bsvc.SCRIPT_NAME, time.time(), size)
    await state.clear()
    sanity = "✅" if bsvc.has_script() else "❌"
    await render(bot, msg.from_user.id,
                 f"✅ <b>{bsvc.SCRIPT_NAME}</b> сохранён ({size} байт).\n"
                 f"Путь: <code>{html.escape(str(bsvc.local_script_path()))}</code>\n"
                 f"Проверка наличия: {sanity}",
                 _kb_back_bk())

@router.callback_query(F.data == "bk_upload_req")
async def on_bk_upload_req(cb: CallbackQuery, bot: Bot,
                            state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.set_state(BFSM.wait_req_file)
    await render(bot, cb.from_user.id,
                 "📎 Пришлите файл <b>requirements.txt</b>.",
                 _kb_back_bk())
    await cb.answer()

@router.message(BFSM.wait_req_file, F.document)
async def on_bk_req_file(msg: Message, bot: Bot,
                          state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    doc: Document = msg.document
    await _delete_msg(msg)
    file = await bot.get_file(doc.file_id)
    bio = await bot.download_file(file.file_path)
    data = bio.read()
    size = bsvc.save_requirements(data)
    await dao.set_bitok_file_meta(bsvc.REQ_NAME, time.time(), size)
    await state.clear()
    sanity = "✅" if bsvc.has_req() else "❌"
    await render(bot, msg.from_user.id,
                 f"✅ <b>{bsvc.REQ_NAME}</b> сохранён ({size} байт).\n"
                 f"Путь: <code>{html.escape(str(bsvc.local_req_path()))}</code>\n"
                 f"Проверка наличия: {sanity}",
                 _kb_back_bk())

def _kb_config(cfg_loaded: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if cfg_loaded:
        rows.append([InlineKeyboardButton(text="👁 Посмотреть JSON",
                                           callback_data="bk_cfg_view")])
        rows.append([InlineKeyboardButton(text="📄 Скачать JSON",
                                           callback_data="bk_cfg_dump")])
        rows.append([InlineKeyboardButton(text="♻️ Применить к активным сессиям",
                                           callback_data="bk_cfg_apply_active")])
    rows.append([InlineKeyboardButton(text="📎 Загрузить новый",
                                       callback_data="bk_cfg_upload")])
    if cfg_loaded:
        for field in EDITABLE_FIELDS:
            rows.append([InlineKeyboardButton(text=f"✏️ {field}",
                                               callback_data=f"bk_cfg_edit:{field}")])
        rows.append([InlineKeyboardButton(text="🗑 Удалить конфиг",
                                           callback_data="bk_cfg_delete")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="bk_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "bk_cfg")
async def on_bk_cfg(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    cfg = bsvc.read_config()
    if not cfg:
        await render(bot, cb.from_user.id,
                     "🪙 Конфиг не загружен.\n\nЗалейте config.json кнопкой ниже.",
                     _kb_config(False))
        await cb.answer()
        return
    trading = cfg.get("trading") or {}
    sym = ((cfg.get("symbol") or {}).get("mexc")) or "—"
    summary = [
        f"🪙 <b>Конфиг</b>",
        f"Символ: <code>{html.escape(str(sym))}</code>",
        f"Leverage: <b>{trading.get('leverage')}</b>",
        f"position_min/max_usd: <b>{trading.get('position_min_usd')}</b> / "
        f"<b>{trading.get('position_max_usd')}</b>",
        f"stop_loss_usd: <b>{trading.get('stop_loss_usd')}</b>",
        f"trail_stop_distance_usd: <b>{trading.get('trail_stop_distance_usd')}</b>",
        f"stop_update_interval_sec: <b>{trading.get('stop_update_interval_sec')}</b>",
        f"max_hold_sec: <b>{trading.get('max_hold_sec')}</b>",
        f"drawdown_kill_usd: <b>{trading.get('drawdown_kill_usd')}</b>",
    ]
    await render(bot, cb.from_user.id, "\n".join(summary), _kb_config(True))
    await cb.answer()

@router.callback_query(F.data == "bk_cfg_view")
async def on_bk_cfg_view(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    cfg = bsvc.read_config() or {}
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    if len(text) <= 3500:
        await render(bot, cb.from_user.id,
                     f"<pre>{html.escape(text)}</pre>", _kb_config(True))
    else:
        payload = BufferedInputFile(text.encode("utf-8"), filename="config.json")
        await bot.send_document(cb.from_user.id, payload, caption="bitok config")
        await render(bot, cb.from_user.id, "📄 Конфиг отправлен файлом.",
                     _kb_config(True))
    await cb.answer()

@router.callback_query(F.data == "bk_cfg_dump")
async def on_bk_cfg_dump(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    cfg = bsvc.read_config() or {}
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    payload = BufferedInputFile(text.encode("utf-8"), filename="config.json")
    await bot.send_document(cb.from_user.id, payload, caption="bitok config")
    await cb.answer()

@router.callback_query(F.data == "bk_cfg_apply_active")
async def on_bk_cfg_apply_active(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    if not bsvc.read_config():
        await cb.answer("Конфиг не загружен", show_alert=True); return
    await cb.answer("⏳ Заливаю конфиг на активные сессии…", show_alert=False)
    await render(bot, cb.from_user.id,
                 "♻️ Применяю конфиг к активным BTC-сессиям…", _kb_config(True))
    from ..services import scheduler_btc as sbtc
    res = await sbtc.apply_config_to_active_btc_sessions()
    if res["total"] == 0:
        text = "ℹ️ Активных BTC-сессий нет — применять не к чему."
    else:
        lines = [
            "♻️ <b>Конфиг применён к активным сессиям</b>",
            "",
            f"Всего активных: <b>{res['total']}</b>",
            f"Залито: <b>{res['ok']}</b>  ·  ошибок: <b>{res['fail']}</b>",
            "",
            "Изменения подхватятся скриптом в ближайшей паузе между сделками "
            "(плечо и аккаунт каждой сессии сохраняются, меняются только общие параметры).",
        ]
        if res["errors"]:
            lines.append("")
            lines.append("⚠️ Ошибки:")
            for e in res["errors"][:10]:
                lines.append(f"  • {html.escape(str(e))}")
            if len(res["errors"]) > 10:
                lines.append(f"  …и ещё {len(res['errors']) - 10}")
        text = "\n".join(lines)
    await render(bot, cb.from_user.id, text, _kb_config(True))

@router.callback_query(F.data == "bk_cfg_upload")
async def on_bk_cfg_upload(cb: CallbackQuery, bot: Bot,
                            state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.set_state(BFSM.wait_config_file)
    await render(bot, cb.from_user.id,
                 "📎 Пришлите <b>config.json</b> документом.",
                 _kb_back_bk())
    await cb.answer()

@router.message(BFSM.wait_config_file, F.document)
async def on_bk_cfg_file(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    doc: Document = msg.document
    await _delete_msg(msg)
    file = await bot.get_file(doc.file_id)
    bio = await bot.download_file(file.file_path)
    try:
        cfg = bsvc.save_config(bio.read())
    except Exception as exc:
        await render(bot, msg.from_user.id, f"❌ Неверный JSON: {exc}",
                     _kb_back_bk())
        return
    await dao.set_bitok_config_meta(cfg)
    await state.clear()
    await render(bot, msg.from_user.id, "✅ Конфиг сохранён.", _kb_config(True))

@router.callback_query(F.data == "bk_cfg_delete")
async def on_bk_cfg_delete(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    bsvc.delete_config()
    await dao.delete_bitok_config_meta()
    await cb.answer("Удалён", show_alert=False)
    await _render_main(bot, cb.from_user.id)

@router.callback_query(F.data.startswith("bk_cfg_edit:"))
async def on_bk_cfg_edit(cb: CallbackQuery, bot: Bot,
                          state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    field = cb.data.split(":", 1)[1]
    if field not in EDITABLE_FIELDS:
        await cb.answer("unknown", show_alert=True); return
    cfg = bsvc.read_config() or {}
    cur = (cfg.get("trading") or {}).get(field)
    await state.set_state(BFSM.wait_field_value)
    await state.update_data(bk_field=field)
    await render(
        bot, cb.from_user.id,
        f"✏️ <code>trading.{field}</code>\n"
        f"Текущее: <b>{cur}</b>\n\n"
        f"Введите новое значение:",
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отмена", callback_data="bk_cfg"),
        ]]),
    )
    await cb.answer()

@router.message(BFSM.wait_field_value)
async def on_bk_field_value(msg: Message, bot: Bot,
                             state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    raw = (msg.text or "").strip().replace(",", ".")
    await _delete_msg(msg)
    data = await state.get_data()
    field = data.get("bk_field")
    if field not in EDITABLE_FIELDS:
        await state.clear()
        return
    caster, _ = EDITABLE_FIELDS[field]
    try:
        value = caster(float(raw)) if caster is int else caster(raw)
    except (TypeError, ValueError):
        await render(bot, msg.from_user.id,
                     f"❌ Неверное значение, ожидается {caster.__name__}.",
                     _kb_back_bk())
        return
    cfg = bsvc.read_config() or {}
    trading = cfg.setdefault("trading", {})
    trading[field] = value
    bsvc.write_config(cfg)
    await dao.set_bitok_config_meta(cfg)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ <code>trading.{field}</code> = <b>{value}</b>",
                 _kb_config(True))

def _kb_servers(servers: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for s in servers:
        host = s["host"]
        venv = "✅" if s.get("venv_ready") else "❌"
        rows.append([InlineKeyboardButton(text=f"🖥 {host} (venv {venv})",
                                           callback_data=f"bk_srv_view:{host}")])
    rows.append([InlineKeyboardButton(text="➕ Добавить сервер",
                                       callback_data="bk_srv_add")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад в Серверы",
                                       callback_data="adm_servers")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "bk_srvs")
async def on_bk_srvs(cb: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.clear()
    servers = await dao.list_bitok_servers()
    lines = ["🖥 <b>Серверы Bitok</b>", ""]
    if not servers:
        lines.append("— пока нет —")
    for s in servers:
        venv = "✅" if s.get("venv_ready") else "❌"
        lines.append(f"• <code>{html.escape(s['host'])}</code> "
                     f"({html.escape(s['user'])}) · venv {venv}")
    await render(bot, cb.from_user.id, "\n".join(lines), _kb_servers(servers))
    await cb.answer()

@router.callback_query(F.data.startswith("bk_srv_view:"))
async def on_bk_srv_view(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_bitok_server(host)
    if not srv:
        await cb.answer("not found", show_alert=True); return
    venv = "✅" if srv.get("venv_ready") else "❌"
    text = (
        f"🖥 <b>{html.escape(host)}</b>\n"
        f"user: <code>{html.escape(srv['user'])}</code>\n"
        f"port: <code>{srv['port']}</code>\n"
        f"venv: {venv}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔧 Установить (venv + deps)",
                              callback_data=f"bk_srv_install:{host}")],
        [InlineKeyboardButton(text="🔌 Ping",
                              callback_data=f"bk_srv_ping:{host}")],
        [InlineKeyboardButton(text="🗑 Удалить",
                              callback_data=f"bk_srv_del:{host}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="bk_srvs")],
    ])
    await render(bot, cb.from_user.id, text, kb)
    await cb.answer()

@router.callback_query(F.data.startswith("bk_srv_ping:"))
async def on_bk_srv_ping(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_bitok_server(host)
    if not srv:
        await cb.answer("not found", show_alert=True); return
    ok = await bsvc.ping(srv)
    await cb.answer("✅ online" if ok else "❌ offline", show_alert=True)

@router.callback_query(F.data.startswith("bk_srv_install:"))
async def on_bk_srv_install(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    srv = await dao.get_bitok_server(host)
    if not srv:
        await cb.answer("not found", show_alert=True); return
    await cb.answer("⏳ ставлю окружение, подождите 1–3 мин…", show_alert=True)
    await render(bot, cb.from_user.id,
                 f"⏳ Устанавливаю окружение на <code>{html.escape(host)}</code>…",
                 _kb_back_bk())
    ok, detail = await bsvc.provision(srv)
    if ok:
        await dao.update_bitok_server(host, venv_ready=True, status="ready")
        await render(bot, cb.from_user.id,
                     f"✅ <b>{html.escape(host)}</b> — установка ОК.\n"
                     f"{html.escape(detail)}",
                     _kb_back_bk())
    else:
        await dao.update_bitok_server(host, venv_ready=False, status="fail")
        await render(bot, cb.from_user.id,
                     f"❌ Установка не удалась на <code>{html.escape(host)}</code>\n\n"
                     f"<pre>{html.escape(detail)[:1500]}</pre>",
                     _kb_back_bk())

@router.callback_query(F.data.startswith("bk_srv_del:"))
async def on_bk_srv_del(cb: CallbackQuery, bot: Bot) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    host = cb.data.split(":", 1)[1]
    await dao.delete_bitok_server(host)
    await cb.answer("Удалён", show_alert=False)
    await on_bk_srvs(cb, bot, None)  

@router.callback_query(F.data == "bk_srv_add")
async def on_bk_srv_add(cb: CallbackQuery, bot: Bot,
                         state: FSMContext) -> None:
    if not _is_admin(cb.from_user.id):
        await cb.answer("forbidden", show_alert=True); return
    await state.set_state(BFSM.wait_server_host)
    await render(bot, cb.from_user.id,
                 "🖥 Введите <b>host</b> сервера (например <code>1.2.3.4</code>):",
                 _kb_back_bk())
    await cb.answer()

@router.message(BFSM.wait_server_host)
async def on_bk_srv_host(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    host = (msg.text or "").strip()
    await _delete_msg(msg)
    if not host:
        await render(bot, msg.from_user.id, "❌ Пусто.", _kb_back_bk()); return
    await state.update_data(bk_host=host)
    await state.set_state(BFSM.wait_server_port)
    await render(bot, msg.from_user.id,
                 f"host: <code>{html.escape(host)}</code>\n\n"
                 "Введите <b>port</b> (по умолчанию 22):",
                 _kb_back_bk())

@router.message(BFSM.wait_server_port)
async def on_bk_srv_port(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    raw = (msg.text or "").strip() or "22"
    await _delete_msg(msg)
    try:
        port = int(raw)
    except ValueError:
        await render(bot, msg.from_user.id, "❌ port должен быть числом.",
                     _kb_back_bk()); return
    await state.update_data(bk_port=port)
    await state.set_state(BFSM.wait_server_user)
    await render(bot, msg.from_user.id,
                 "Введите <b>user</b> (например <code>root</code>):",
                 _kb_back_bk())

@router.message(BFSM.wait_server_user)
async def on_bk_srv_user(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    user = (msg.text or "").strip()
    await _delete_msg(msg)
    if not user:
        await render(bot, msg.from_user.id, "❌ Пусто.", _kb_back_bk()); return
    await state.update_data(bk_user=user)
    await state.set_state(BFSM.wait_server_password)
    await render(bot, msg.from_user.id,
                 "Введите <b>password</b> (сообщение будет сразу удалено):",
                 _kb_back_bk())

@router.message(BFSM.wait_server_password)
async def on_bk_srv_pw(msg: Message, bot: Bot, state: FSMContext) -> None:
    if not _is_admin(msg.from_user.id):
        return
    pw = (msg.text or "").strip()
    await _delete_msg(msg)
    data = await state.get_data()
    host = data.get("bk_host")
    port = int(data.get("bk_port") or 22)
    user = data.get("bk_user")
    if not (host and user and pw):
        await render(bot, msg.from_user.id, "❌ Данные неполные.", _kb_back_bk())
        await state.clear()
        return
    await dao.add_bitok_server(host, port, user, pw)
    await state.clear()
    await render(bot, msg.from_user.id,
                 f"✅ Сервер <code>{html.escape(host)}</code> добавлен.\n"
                 "Откройте его в списке и нажмите «🔧 Установить».",
                 _kb_back_bk())

