
import asyncio
import hashlib
import html
import logging
import os
import re
import secrets
import sqlite3
import string

from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# ======================================
# MANSORY HOLIDOLLA
# ======================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "9121774505:AAGjWOeHtIatMGKvdk2XCMcok8WkCtHlTv4").strip()

ADMIN_ID = 8733257796

CHANNEL_ID = -1005889986636
CHANNEL_URL = "https://t.me/MansoryHolidolla_br"

PORT = int(os.getenv("PORT", "3000"))

DB_FILE = Path(__file__).with_name("bot.sqlite3")

KEY_PATTERN = re.compile(
    r"^MANSORY-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$"
)

DEVICE_PATTERN = re.compile(
    r"^[0-9a-fA-F]{16}$"
)

# Ограничение сброса привязки:
# 0 = без ограничения
# 30 = один сброс каждые 30 дней

RESET_COOLDOWN_DAYS = 0

TITLE = "<b>MANSORY HOLIDOLLA</b>"

dp = Dispatcher()


# ======================================
# DATABASE
# ======================================

def db_connect():
    con = sqlite3.connect(
        DB_FILE,
        timeout=30
    )

    con.execute("PRAGMA busy_timeout=30000")

    con.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            access_key TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP
        )
    """)

    columns = {
        row[1]
        for row in con.execute(
            "PRAGMA table_info(users)"
        )
    }

    migrations = {
        "device_hash": "TEXT",
        "device_model": "TEXT",
        "tg_username": "TEXT",
        "tg_name": "TEXT",
        "last_seen": "TEXT",
        "last_reset": "TEXT",
        "reset_count": "INTEGER DEFAULT 0",
    }

    for name, column_type in migrations.items():
        if name not in columns:
            con.execute(
                f"ALTER TABLE users "
                f"ADD COLUMN {name} {column_type}"
            )

    con.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            name TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    con.commit()

    return con


def get_setting(name):
    with db_connect() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE name=?",
            (name,)
        ).fetchone()

    return row[0] if row else None


def set_setting(name, value):
    with db_connect() as con:
        con.execute("""
            INSERT INTO settings (name, value)
            VALUES (?, ?)
            ON CONFLICT(name)
            DO UPDATE SET value=excluded.value
        """, (name, value))

        con.commit()


# ======================================
# KEYS
# ======================================

def generate_key():
    alphabet = (
        string.ascii_uppercase +
        string.digits
    )

    blocks = []

    for _ in range(3):
        block = "".join(
            secrets.choice(alphabet)
            for _ in range(4)
        )

        blocks.append(block)

    return "MANSORY-" + "-".join(blocks)


def issue_key(user_id):
    with db_connect() as con:
        row = con.execute(
            "SELECT access_key FROM users "
            "WHERE user_id=?",
            (user_id,)
        ).fetchone()

        if row and KEY_PATTERN.fullmatch(row[0]):
            return row[0]

        for _ in range(30):
            key = generate_key()

            try:
                con.execute("""
                    INSERT INTO users (
                        user_id,
                        access_key
                    )
                    VALUES (?, ?)
                    ON CONFLICT(user_id)
                    DO UPDATE SET
                        access_key=excluded.access_key,
                        device_hash=NULL,
                        device_model=NULL,
                        last_seen=NULL
                """, (user_id, key))

                con.commit()

                return key

            except sqlite3.IntegrityError:
                continue

    raise RuntimeError(
        "Не удалось создать ключ"
    )


# ======================================
# TEXT DESIGN
# ======================================

def page(title, text):
    return (
        f"{TITLE}\n\n"
        f"<b>{title}</b>\n\n"
        f"{text}"
    )


def main_text():
    return (
        "<b>MANSORY HOLIDOLLA</b>\n\n"
        "Подписка подтверждена.\n\n"
        "Выберите нужный раздел."
    )


# ======================================
# BUTTONS
# ======================================

def menu_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Мой ключ",
                    callback_data="get_key"
                )
            ],
            [
                InlineKeyboardButton(
                    text="Скачать приложение",
                    callback_data="get_apk"
                )
            ],
            [
                InlineKeyboardButton(
                    text="Сбросить привязку",
                    callback_data="reset_my_device"
                )
            ],
            [
                InlineKeyboardButton(
                    text="Проверить подписку",
                    callback_data="check_sub"
                )
            ]
        ]
    )


def join_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подписаться на канал",
                    url=CHANNEL_URL
                )
            ],
            [
                InlineKeyboardButton(
                    text="Проверить подписку",
                    callback_data="check_sub"
                )
            ]
        ]
    )


def back_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Вернуться в меню",
                    callback_data="go_menu"
                )
            ]
        ]
    )


def reset_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подтвердить сброс",
                    callback_data="confirm_device_reset"
                )
            ],
            [
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data="go_menu"
                )
            ]
        ]
    )


# ======================================
# TELEGRAM SUBSCRIPTION
# ======================================

async def subscribed(bot, user_id):
    try:
        member = await bot.get_chat_member(
            chat_id=CHANNEL_ID,
            user_id=user_id
        )

    except TelegramAPIError as error:
        logging.warning(
            "Subscription error: %s",
            error
        )

        return None

    if member.status in (
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER
    ):
        return True

    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(
            getattr(member, "is_member", False)
        )

    return False


async def require_subscription(bot, user_id):
    result = await subscribed(
        bot,
        user_id
    )

    if result is None:
        return (
            False,
            "Не удалось проверить подписку.\n\n"
            "Повторите попытку позднее."
        )

    if not result:
        return (
            False,
            "У вас нет подписки на наш канал.\n\n"
            "Подпишитесь и нажмите "
            "«Проверить подписку»."
        )

    return True, ""


# ======================================
# USER PROFILE
# ======================================

def update_profile(user):
    if not user:
        return

    name = " ".join(
        filter(
            None,
            [
                user.first_name,
                user.last_name
            ]
        )
    )[:120]

    with db_connect() as con:
        con.execute("""
            UPDATE users
            SET
                tg_username=?,
                tg_name=?
            WHERE user_id=?
        """, (
            (user.username or "")[:64],
            name,
            user.id
        ))

        con.commit()


# ======================================
# START
# ======================================

@dp.message(CommandStart())
async def start(message: Message, bot: Bot):
    ok, problem = await require_subscription(
        bot,
        message.from_user.id
    )

    if not ok:
        await message.answer(
            page(
                "Доступ к приложению",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    update_profile(
        message.from_user
    )

    await message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard()
    )


# ======================================
# MENU
# ======================================

@dp.callback_query(F.data == "go_menu")
async def go_menu(
    callback: CallbackQuery,
    bot: Bot
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot,
        callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            page(
                "Доступ закрыт",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    update_profile(
        callback.from_user
    )

    await callback.message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard()
    )


# ======================================
# CHECK SUBSCRIPTION
# ======================================

@dp.callback_query(F.data == "check_sub")
async def check_sub(
    callback: CallbackQuery,
    bot: Bot
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot,
        callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            page(
                "Подписка не найдена",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    update_profile(
        callback.from_user
    )

    await callback.message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard()
    )


# ======================================
# MY KEY
# ======================================

@dp.callback_query(F.data == "get_key")
async def get_key(
    callback: CallbackQuery,
    bot: Bot
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot,
        callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            page(
                "Доступ закрыт",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    key = issue_key(
        callback.from_user.id
    )

    update_profile(
        callback.from_user
    )

    await callback.message.answer(
        page(
            "Ваш ключ",
            "Персональный ключ доступа:\n\n"
            f"<code>{html.escape(key)}</code>\n\n"
            "Скопируйте ключ и вставьте "
            "его в приложение.\n\n"
            "Ключ привязывается к одному "
            "устройству при первой активации."
        ),
        parse_mode="HTML",
        reply_markup=back_keyboard()
    )


@dp.message(Command("mykey"))
async def mykey(
    message: Message,
    bot: Bot
):
    ok, problem = await require_subscription(
        bot,
        message.from_user.id
    )

    if not ok:
        await message.answer(
            page(
                "Доступ закрыт",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    key = issue_key(
        message.from_user.id
    )

    update_profile(
        message.from_user
    )

    await message.answer(
        page(
            "Ваш ключ",
            f"<code>{html.escape(key)}</code>\n\n"
            "Ключ действует на одном устройстве."
        ),
        parse_mode="HTML",
        reply_markup=menu_keyboard()
    )


# ======================================
# RESET DEVICE BUTTON
# ======================================

@dp.callback_query(F.data == "reset_my_device")
async def reset_my_device(
    callback: CallbackQuery,
    bot: Bot
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot,
        callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            page(
                "Доступ закрыт",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    with db_connect() as con:
        row = con.execute("""
            SELECT
                access_key,
                device_hash,
                device_model
            FROM users
            WHERE user_id=?
        """, (
            callback.from_user.id,
        )).fetchone()

    if not row:
        await callback.message.answer(
            page(
                "Сброс привязки",
                "У вас пока нет ключа."
            ),
            parse_mode="HTML",
            reply_markup=menu_keyboard()
        )

        return

    key, device_hash, device_model = row

    if not device_hash:
        await callback.message.answer(
            page(
                "Сброс привязки",
                "Ваш ключ ещё не привязан "
                "к устройству."
            ),
            parse_mode="HTML",
            reply_markup=menu_keyboard()
        )

        return

    device = html.escape(
        device_model or "Android"
    )

    await callback.message.answer(
        page(
            "Сброс привязки",
            f"Текущее устройство: <b>{device}</b>\n\n"
            "Вы действительно хотите "
            "отвязать ключ от этого устройства?\n\n"
            "После подтверждения ключ можно "
            "будет активировать на другом телефоне."
        ),
        parse_mode="HTML",
        reply_markup=reset_keyboard()
    )


# ======================================
# CONFIRM RESET
# ======================================

@dp.callback_query(F.data == "confirm_device_reset")
async def confirm_device_reset(
    callback: CallbackQuery,
    bot: Bot
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot,
        callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            page(
                "Доступ закрыт",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    user_id = callback.from_user.id

    result_text = ""

    with db_connect() as con:
        con.execute("BEGIN IMMEDIATE")

        row = con.execute("""
            SELECT
                access_key,
                device_hash,
                last_reset
            FROM users
            WHERE user_id=?
        """, (
            user_id,
        )).fetchone()

        if not row:
            result_text = (
                "У вас пока нет ключа."
            )

        elif not row[1]:
            result_text = (
                "Ваш ключ не привязан "
                "к устройству."
            )

        else:
            last_reset = row[2]

            can_reset = True

            if (
                RESET_COOLDOWN_DAYS > 0
                and last_reset
            ):
                try:
                    last_date = datetime.fromisoformat(
                        last_reset
                    )

                    if last_date.tzinfo is None:
                        last_date = last_date.replace(
                            tzinfo=timezone.utc
                        )

                    now = datetime.now(
                        timezone.utc
                    )

                    days = (
                        now - last_date
                    ).total_seconds() / 86400

                    if days < RESET_COOLDOWN_DAYS:
                        can_reset = False

                        remaining = max(
                            1,
                            int(
                                RESET_COOLDOWN_DAYS - days
                            ) + 1
                        )

                        result_text = (
                            "Повторный сброс пока недоступен.\n\n"
                            f"Осталось примерно {remaining} дн."
                        )

                except ValueError:
                    pass

            if can_reset:
                current_time = datetime.now(
                    timezone.utc
                ).isoformat()

                con.execute("""
                    UPDATE users
                    SET
                        device_hash=NULL,
                        device_model=NULL,
                        last_seen=NULL,
                        last_reset=?,
                        reset_count=COALESCE(
                            reset_count, 0
                        ) + 1
                    WHERE user_id=?
                """, (
                    current_time,
                    user_id
                ))

                result_text = (
                    "Привязка успешно сброшена.\n\n"
                    "Теперь вы можете активировать "
                    "свой ключ на другом устройстве.\n\n"
                    "Сам ключ остался прежним."
                )

        con.commit()

    await callback.message.answer(
        page(
            "Сброс привязки",
            result_text
        ),
        parse_mode="HTML",
        reply_markup=menu_keyboard()
    )


# ======================================
# DOWNLOAD APK
# ======================================

@dp.callback_query(F.data == "get_apk")
async def get_apk(
    callback: CallbackQuery,
    bot: Bot
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot,
        callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            page(
                "Доступ закрыт",
                problem
            ),
            parse_mode="HTML",
            reply_markup=join_keyboard()
        )

        return

    apk_file_id = get_setting(
        "apk_file_id"
    )

    if not apk_file_id:
        await callback.message.answer(
            page(
                "Скачать приложение",
                "Приложение пока не загружено."
            ),
            parse_mode="HTML",
            reply_markup=back_keyboard()
        )

        return

    try:
        await bot.send_document(
            chat_id=callback.from_user.id,
            document=apk_file_id,
            caption=(
                "<b>MANSORY HOLIDOLLA</b>\n\n"
                "Установочный файл приложения."
            ),
            parse_mode="HTML"
        )

    except TelegramAPIError:
        logging.exception(
            "APK send failed"
        )

        await callback.message.answer(
            page(
                "Ошибка",
                "Не удалось отправить приложение."
            ),
            parse_mode="HTML"
        )


# ======================================
# ADMIN UPLOAD APK
# ======================================

async def save_apk(
    message: Message,
    document
):
    filename = (
        document.file_name or ""
    ).lower()

    if not filename.endswith(".apk"):
        await message.answer(
            "Отправьте APK-файл."
        )

        return

    set_setting(
        "apk_file_id",
        document.file_id
    )

    set_setting(
        "apk_filename",
        document.file_name or "app.apk"
    )

    await message.answer(
        page(
            "Приложение обновлено",
            "Новый APK теперь доступен "
            "пользователям бота."
        ),
        parse_mode="HTML"
    )


@dp.message(Command("setapk"))
async def set_apk_command(
    message: Message
):
    if message.from_user.id != ADMIN_ID:
        return

    reply = message.reply_to_message

    if not reply or not reply.document:
        await message.answer(
            "Ответьте командой /setapk "
            "на сообщение с APK."
        )

        return

    await save_apk(
        message,
        reply.document
    )


@dp.message(F.document)
async def admin_upload(
    message: Message
):
    if message.from_user.id != ADMIN_ID:
        return

    await save_apk(
        message,
        message.document
    )


# ======================================
# ADMIN STATS
# ======================================

@dp.message(Command("stats"))
async def stats(
    message: Message
):
    if message.from_user.id != ADMIN_ID:
        return

    with db_connect() as con:
        rows = con.execute("""
            SELECT
                user_id,
                access_key,
                device_hash,
                device_model,
                tg_username,
                tg_name,
                last_seen,
                reset_count
            FROM users
            ORDER BY user_id
        """).fetchall()

    total = len(rows)

    activated = sum(
        1 for row in rows
        if row[2]
    )

    apk = get_setting(
        "apk_filename"
    ) or "Не загружен"

    await message.answer(
        page(
            "Статистика",
            f"Выдано ключей: <b>{total}</b>\n"
            f"Привязано устройств: <b>{activated}</b>\n"
            f"Без привязки: <b>{total - activated}</b>\n\n"
            f"APK: {html.escape(apk)}"
        ),
        parse_mode="HTML"
    )

    if not rows:
        return

    chunk = ""

    for index, row in enumerate(
        rows,
        1
    ):
        (
            user_id,
            key,
            device_hash,
            device_model,
            username,
            name,
            last_seen,
            reset_count
        ) = row

        if username:
            telegram = (
                "@" + html.escape(username)
            )
        else:
            telegram = html.escape(
                name or "Неизвестный пользователь"
            )

        device = (
            html.escape(
                device_model or "Android"
            )
            if device_hash
            else "Не активирован"
        )

        status = (
            "Привязан"
            if device_hash
            else "Нет привязки"
        )

        entry = (
            f"<b>Пользователь #{index}</b>\n\n"
            f"Telegram: {telegram}\n"
            f"ID: <code>{user_id}</code>\n"
            f"Ключ: <code>{html.escape(key)}</code>\n"
            f"Устройство: {device}\n"
            f"Статус: {status}\n"
            f"Сбросов привязки: {reset_count or 0}\n"
            f"Последний вход: "
            f"{html.escape(last_seen or 'Нет данных')} UTC\n\n"
        )

        if len(chunk) + len(entry) > 3500:
            await message.answer(
                chunk,
                parse_mode="HTML"
            )

            chunk = ""

        chunk += entry

    if chunk:
        await message.answer(
            chunk,
            parse_mode="HTML"
        )


# ======================================
# ADMIN GENERATE KEY
# ======================================

@dp.message(Command("genkey"))
async def genkey(
    message: Message
):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (
        message.text or ""
    ).split(maxsplit=1)

    if (
        len(parts) != 2
        or not parts[1].isdigit()
    ):
        await message.answer(
            "Использование: /genkey TELEGRAM_ID"
        )

        return

    user_id = int(
        parts[1]
    )

    key = issue_key(
        user_id
    )

    await message.answer(
        page(
            "Ключ пользователя",
            f"Telegram ID: <code>{user_id}</code>\n\n"
            f"<code>{html.escape(key)}</code>"
        ),
        parse_mode="HTML"
    )


# ======================================
# ADMIN DELETE KEY
# ======================================

@dp.message(Command("delkey"))
async def delkey(
    message: Message
):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (
        message.text or ""
    ).split(maxsplit=1)

    if (
        len(parts) != 2
        or not KEY_PATTERN.fullmatch(
            parts[1].strip()
        )
    ):
        await message.answer(
            "Использование:\n"
            "/delkey MANSORY-XXXX-XXXX-XXXX"
        )

        return

    key = parts[1].strip()

    with db_connect() as con:
        result = con.execute(
            "DELETE FROM users "
            "WHERE access_key=?",
            (key,)
        )

        count = result.rowcount

        con.commit()

    await message.answer(
        page(
            "Удаление ключа",
            (
                "Ключ удалён."
                if count
                else "Ключ не найден."
            )
        ),
        parse_mode="HTML"
    )


# ======================================
# ADMIN RESET DEVICE
# ======================================

@dp.message(Command("resetdevice"))
async def admin_reset_device(
    message: Message
):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (
        message.text or ""
    ).split(maxsplit=1)

    if (
        len(parts) != 2
        or not KEY_PATTERN.fullmatch(
            parts[1].strip()
        )
    ):
        await message.answer(
            "Использование:\n"
            "/resetdevice MANSORY-XXXX-XXXX-XXXX"
        )

        return

    key = parts[1].strip()

    with db_connect() as con:
        result = con.execute("""
            UPDATE users
            SET
                device_hash=NULL,
                device_model=NULL,
                last_seen=NULL
            WHERE access_key=?
        """, (
            key,
        ))

        count = result.rowcount

        con.commit()

    await message.answer(
        page(
            "Сброс устройства",
            (
                "Привязка сброшена.\n\n"
                "Ключ можно использовать "
                "на новом устройстве."
            )
            if count
            else "Ключ не найден."
        ),
        parse_mode="HTML"
    )


# ======================================
# LICENSE API
# ======================================

async def api_verify(
    request: web.Request
):
    try:
        if (
            request.content_length is not None
            and request.content_length > 512
        ):
            return web.json_response(
                {"status": "invalid_key"}
            )

        payload = await request.json()

        if not isinstance(payload, dict):
            return web.json_response(
                {"status": "invalid_key"}
            )

        key = payload.get(
            "key",
            ""
        )

        device_id = payload.get(
            "device_id",
            ""
        )

        device_model = payload.get(
            "device_model",
            ""
        )

    except (
        ValueError,
        web.HTTPException
    ):
        return web.json_response(
            {"status": "invalid_key"}
        )

    if (
        not isinstance(key, str)
        or not KEY_PATTERN.fullmatch(key)
        or not isinstance(device_id, str)
        or not DEVICE_PATTERN.fullmatch(device_id)
        or not isinstance(device_model, str)
        or len(device_model) > 100
    ):
        return web.json_response(
            {"status": "invalid_key"}
        )

    with db_connect() as con:
        row = con.execute(
            "SELECT user_id FROM users "
            "WHERE access_key=?",
            (key,)
        ).fetchone()

    if not row:
        return web.json_response(
            {"status": "invalid_key"}
        )

    user_id = int(
        row[0]
    )

    bot = request.app[
        "telegram_bot"
    ]

    membership = await subscribed(
        bot,
        user_id
    )

    if membership is None:
        return web.json_response(
            {"status": "unavailable"},
            status=503
        )

    if not membership:
        return web.json_response(
            {"status": "no_subscription"}
        )

    device_model = "".join(
        character
        for character in device_model
        if (
            character.isprintable()
            and character not in "<>"
        )
    )[:80] or "Android"

    device_hash = hashlib.sha256(
        device_id.lower().encode(
            "ascii"
        )
    ).hexdigest()

    with db_connect() as con:
        con.execute(
            "BEGIN IMMEDIATE"
        )

        record = con.execute(
            "SELECT device_hash "
            "FROM users WHERE access_key=?",
            (key,)
        ).fetchone()

        if not record:
            con.commit()

            return web.json_response(
                {"status": "invalid_key"}
            )

        saved_hash = record[0]

        if (
            saved_hash is not None
            and saved_hash != device_hash
        ):
            con.commit()

            return web.json_response(
                {
                    "status":
                    "device_bound_elsewhere"
                }
            )

        if saved_hash is None:
            con.execute("""
                UPDATE users
                SET device_hash=?
                WHERE access_key=?
                  AND device_hash IS NULL
            """, (
                device_hash,
                key
            ))

        con.execute("""
            UPDATE users
            SET
                device_model=?,
                last_seen=CURRENT_TIMESTAMP
            WHERE access_key=?
        """, (
            device_model,
            key
        ))

        con.commit()

    return web.json_response(
        {"status": "ok"}
    )


# ======================================
# HEALTH API
# ======================================

async def api_health(
    request: web.Request
):
    return web.json_response(
        {"status": "running"}
    )


# ======================================
# MAIN
# ======================================

async def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "Укажите BOT_TOKEN "
            "в переменной окружения."
        )

    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(message)s"
        )
    )

    with db_connect():
        pass

    bot = Bot(
        token=BOT_TOKEN
    )

    app = web.Application(
        client_max_size=512
    )

    app["telegram_bot"] = bot

    app.router.add_post(
        "/api/verify",
        api_verify
    )

    app.router.add_get(
        "/health",
        api_health
    )

    runner = web.AppRunner(
        app
    )

    await runner.setup()

    site = web.TCPSite(
        runner,
        host="0.0.0.0",
        port=PORT
    )

    await site.start()

    logging.info(
        "MANSORY API started on port %s",
        PORT
    )

    try:
        await dp.start_polling(
            bot
        )

    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
