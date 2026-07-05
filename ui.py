   
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardMarkup

from .db import dao
from .services import images as imgsvc

async def render(bot: Bot, user_id: int, text: str,
                 kb: Optional[InlineKeyboardMarkup] = None) -> None:
    user = await dao.get_user(user_id)
    last_msg_id = (user or {}).get("ui_msg_id")

    if last_msg_id:
        try:
            await bot.edit_message_text(
                chat_id=user_id, message_id=last_msg_id, text=text,
                reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True,
            )
            return
        except TelegramBadRequest as exc:

            if "message is not modified" in str(exc).lower():
                return

            try:
                await bot.delete_message(user_id, last_msg_id)
            except Exception:
                pass

    msg = await bot.send_message(user_id, text, reply_markup=kb,
                                 parse_mode="HTML", disable_web_page_preview=True)
    from . import db as dbmod
    await dbmod.get_db().users.update_one(
        {"user_id": user_id}, {"$set": {"ui_msg_id": msg.message_id}}
    )

async def render_with_photo(bot: Bot, user_id: int, image_key: str,
                             caption: str,
                             kb: Optional[InlineKeyboardMarkup] = None) -> None:
    cached_id = imgsvc.get_cached_file_id(image_key)
    path = imgsvc.get_path(image_key)

    if not cached_id and not path:
        
        await render(bot, user_id, caption, kb)
        return

    user = await dao.get_user(user_id)
    last_msg_id = (user or {}).get("ui_msg_id")
    if last_msg_id:
        try:
            await bot.delete_message(user_id, last_msg_id)
        except Exception:
            pass

    photo = cached_id if cached_id else FSInputFile(path)
    try:
        msg = await bot.send_photo(
            user_id, photo, caption=caption, reply_markup=kb,
            parse_mode="HTML",
        )

        if not cached_id and msg.photo:
            imgsvc.cache_file_id(image_key, msg.photo[-1].file_id)
    except Exception:

        if cached_id:
            imgsvc.cache_file_id(image_key, "")
        msg = await bot.send_message(
            user_id, caption, reply_markup=kb,
            parse_mode="HTML", disable_web_page_preview=True,
        )

    from . import db as dbmod
    await dbmod.get_db().users.update_one(
        {"user_id": user_id}, {"$set": {"ui_msg_id": msg.message_id}}
    )
