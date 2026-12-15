
import asyncio
import logging
import os
import secrets
import string
import re
import sqlite3
import hashlib
import html

from pathlib import Path
from aiohttp import web

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    Document,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# НАСТРОЙКИ

TOKEN = os.getenv("BOT_TOKEN", "").strip()

ADMIN_ID = 8733257796
CHANNEL_ID = -1005889986636
CHANNEL_URL = "https://t.me/MansoryHolidolla_br"

PORT = int(os.getenv("PORT", "3000"))
DB_FILE = Path(__file__).with_name("bot.sqlite3")

KEY_PATTERN = re.compile(
    r"^MANSORY-[A-Z0-9]{4}(?:-[A-Z0-9]{4}){2}$"
)

DEVICE_PATTERN = re.compile(r"^[0-9a-fA-F]{16}$")

dp = Dispatcher()


# БАЗА ДАННЫХ

def connect():
    con = sqlite3.connect(DB_FILE)

    con.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            access_key TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    columns = {
        row[1]
        for row in con.execute("PRAGMA table_info(users)")
    }

    for field in (
        "device_hash",
        "device_model",
        "tg_username",
        "tg_name",
        "last_seen",
    ):
        if field not in columns:
            con.execute(
                f"ALTER TABLE users ADD COLUMN {field} TEXT"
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
    with connect() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE name=?",
            (name,),
        ).fetchone()

        return row[0] if row else None


def set_setting(name, value):
    with connect() as con:
        con.execute("""
            INSERT INTO settings (name, value)
            VALUES (?, ?)
            ON CONFLICT(name)
            DO UPDATE SET value=excluded.value
        """, (name, value))

        con.commit()


# ГЕНЕРАЦИЯ КЛЮЧЕЙ

def generate_key():
    alphabet = string.ascii_uppercase + string.digits

    blocks = [
        "".join(secrets.choice(alphabet) for _ in range(4))
        for _ in range(3)
    ]

    return "MANSORY-" + "-".join(blocks)


def issue_key(user_id):
    with connect() as con:
        row = con.execute(
            "SELECT access_key FROM users WHERE user_id=?",
            (user_id,),
        ).fetchone()

        if row and KEY_PATTERN.fullmatch(row[0]):
            return row[0]

        for _ in range(20):
            key = generate_key()

            try:
                con.execute("""
                    INSERT INTO users (user_id, access_key)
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

    raise RuntimeError("Не удалось создать ключ")


# ОФОРМЛЕНИЕ

BOT_TITLE = "<b>MANSORY HOLIDOLLA</b>"


def screen(title, body):
    return (
        f"{BOT_TITLE}\n\n"
        f"<b>{title}</b>\n\n"
        f"{body}"
    )


def main_text():
    return (
        "<b>MANSORY HOLIDOLLA</b>\n\n"
        "Подписка подтверждена.\n\n"
        "Выберите нужный раздел."
    )


def join_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подписаться на канал",
                    url=CHANNEL_URL,
                )
            ],
            [
                InlineKeyboardButton(
                    text="Проверить подписку",
                    callback_data="check_sub",
                )
            ],
        ]
    )


def menu_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Мой ключ",
                    callback_data="get_key",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Скачать приложение",
                    callback_data="get_apk",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Проверить подписку",
                    callback_data="check_sub",
                )
            ],
        ]
    )


def back_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Вернуться в меню",
                    callback_data="go_menu",
                )
            ]
        ]
    )


# ПРОВЕРКА ПОДПИСКИ

async def subscribed(bot, user_id):
    try:
        member = await bot.get_chat_member(
            chat_id=CHANNEL_ID,
            user_id=user_id,
        )

    except TelegramAPIError as e:
        logging.warning(
            "Ошибка проверки подписки: %s", e
        )
        return None

    if member.status in (
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
    ):
        return True

    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False))

    return False


async def require_subscription(bot, user_id):
    status = await subscribed(bot, user_id)

    if status is None:
        return (
            False,
            "Не удалось проверить подписку.\n\n"
            "Попробуйте ещё раз позднее.",
        )

    if not status:
        return (
            False,
            "У вас нет подписки на наш канал.\n\n"
            "Подпишитесь и нажмите "
            "«Проверить подписку».",
        )

    return True, ""


# TELEGRAM ПРОФИЛЬ

def update_tg_profile(user):
    if not user:
        return

    name = " ".join(
        filter(None, [user.first_name, user.last_name])
    )[:120]

    with connect() as con:
        con.execute("""
            UPDATE users
            SET tg_username=?, tg_name=?
            WHERE user_id=?
        """, (
            (user.username or "")[:64],
            name,
            user.id,
        ))

        con.commit()


# ГЛАВНОЕ МЕНЮ

@dp.message(CommandStart())
async def start(message: Message, bot: Bot):
    ok, problem = await require_subscription(
        bot, message.from_user.id
    )

    if not ok:
        await message.answer(
            screen("Доступ к приложению", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    update_tg_profile(message.from_user)

    await message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


@dp.callback_query(F.data == "go_menu")
async def go_menu(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    await callback.answer()

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    update_tg_profile(callback.from_user)

    await callback.message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


# ПРОВЕРКА ПОДПИСКИ

@dp.callback_query(F.data == "check_sub")
async def check_sub(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    await callback.answer()

    if ok:
        update_tg_profile(callback.from_user)

        await callback.message.answer(
            main_text(),
            parse_mode="HTML",
            reply_markup=menu_keyboard(),
        )

    else:
        await callback.message.answer(
            screen("Подписка не найдена", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )


# ПОЛУЧЕНИЕ КЛЮЧА

@dp.callback_query(F.data == "get_key")
async def get_key(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    await callback.answer()

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    key = issue_key(callback.from_user.id)
    update_tg_profile(callback.from_user)

    text = (
        "Ваш персональный ключ:\n\n"
        f"<code>{html.escape(key)}</code>\n\n"
        "Скопируйте ключ и вставьте его "
        "в окно авторизации приложения.\n\n"
        "Ключ привязывается к одному устройству "
        "при первой успешной активации."
    )

    await callback.message.answer(
        screen("Ваш ключ", text),
        parse_mode="HTML",
        reply_markup=back_keyboard(),
    )


@dp.message(Command("mykey"))
async def mykey(message: Message, bot: Bot):
    ok, problem = await require_subscription(
        bot, message.from_user.id
    )

    if not ok:
        await message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    key = issue_key(message.from_user.id)
    update_tg_profile(message.from_user)

    await message.answer(
        screen(
            "Ваш ключ",
            f"<code>{html.escape(key)}</code>\n\n"
            "Ключ действует на одном устройстве.",
        ),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


# СКАЧИВАНИЕ APK

@dp.callback_query(F.data == "get_apk")
async def get_apk(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    await callback.answer()

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    apk_file_id = get_setting("apk_file_id")

    if not apk_file_id:
        await callback.message.answer(
            screen(
                "Скачать приложение",
                "Приложение пока не загружено.",
            ),
            parse_mode="HTML",
            reply_markup=back_keyboard(),
        )
        return

    try:
        await bot.send_document(
            chat_id=callback.from_user.id,
            document=apk_file_id,
            caption=screen(
                "MANSORY HOLIDOLLA",
                "Установочный APK-файл.",
            ),
            parse_mode="HTML",
        )

    except TelegramAPIError:
        logging.exception("Ошибка отправки APK")

        await callback.message.answer(
            screen(
                "Ошибка",
                "Не удалось отправить приложение.",
            ),
            parse_mode="HTML",
        )


# ЗАГРУЗКА APK АДМИНИСТРАТОРОМ

async def save_apk(message: Message, document: Document):
    filename = (document.file_name or "").lower()

    if not filename.endswith(".apk"):
        await message.answer(
            "Отправьте файл в формате APK."
        )
        return

    set_setting("apk_file_id", document.file_id)
    set_setting(
        "apk_filename",
        document.file_name or "app.apk",
    )

    await message.answer(
        screen(
            "Приложение обновлено",
            "Новый APK доступен подписчикам.",
        ),
        parse_mode="HTML",
    )


@dp.message(Command("setapk"))
async def set_apk_command(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    reply = message.reply_to_message

    if not reply or not reply.document:
        await message.answer(
            "Ответьте командой /setapk "
            "на сообщение с APK."
        )
        return

    await save_apk(message, reply.document)


@dp.message(F.document)
async def admin_upload(message: Message):
    if message.from_user.id == ADMIN_ID:
        await save_apk(message, message.document)


# АДМИНСКАЯ СТАТИСТИКА

@dp.message(Command("stats"))
async def stats(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    with connect() as con:
        rows = con.execute("""
            SELECT
                user_id,
                access_key,
                device_hash,
                device_model,
                tg_username,
                tg_name,
                last_seen
            FROM users
            ORDER BY user_id
        """).fetchall()

    total = len(rows)
    activated = sum(1 for row in rows if row[2])
    apk = get_setting("apk_filename") or "Не загружен"

    await message.answer(
        screen(
            "Статистика",
            f"Выдано ключей: <b>{total}</b>\n"
            f"Привязано устройств: <b>{activated}</b>\n"
            f"Без привязки: <b>{total - activated}</b>\n\n"
            f"APK: {html.escape(apk)}",
        ),
        parse_mode="HTML",
    )

    if not rows:
        return

    chunks = []
    current = ""

    for i, row in enumerate(rows, 1):
        (
            user_id,
            key,
            device_hash,
            device_model,
            username,
            name,
            last_seen,
        ) = row

        if username:
            telegram = "@" + html.escape(username)
        else:
            telegram = html.escape(
                name or "Неизвестный пользователь"
            )

        if device_hash:
            device = html.escape(
                device_model or "Android"
            )
            binding = "Привязан"
        else:
            device = "Не активирован"
            binding = "Нет привязки"

        entry = (
            f"<b>Пользователь #{i}</b>\n\n"
            f"Telegram: {telegram}\n"
            f"ID: <code>{user_id}</code>\n"
            f"Ключ: <code>{html.escape(key)}</code>\n"
            f"Устройство: {device}\n"
            f"Статус: {binding}\n"
            f"Последний вход: "
            f"{html.escape(last_seen or 'Нет данных')} UTC\n\n"
        )

        if len(current) + len(entry) > 3500:
            chunks.append(current)
            current = ""

        current += entry

    if current:
        chunks.append(current)

    for chunk in chunks:
        await message.answer(
            chunk,
            parse_mode="HTML",
        )


# СОЗДАНИЕ КЛЮЧА АДМИНИСТРАТОРОМ

@dp.message(Command("genkey"))
async def genkey(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").split(maxsplit=1)

    if len(parts) != 2 or not parts[1].strip().isdigit():
        await message.answer(
            "Использование: /genkey TELEGRAM_ID"
        )
        return

    user_id = int(parts[1].strip())
    key = issue_key(user_id)

    await message.answer(
        screen(
            "Ключ пользователя",
            f"Telegram ID: <code>{user_id}</code>\n\n"
            f"<code>{html.escape(key)}</code>",
        ),
        parse_mode="HTML",
    )


# УДАЛЕНИЕ КЛЮЧА

@dp.message(Command("delkey"))
async def delkey(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").split(maxsplit=1)

    if (
        len(parts) != 2
        or not KEY_PATTERN.fullmatch(parts[1].strip())
    ):
        await message.answer(
            "Использование:\n"
            "/delkey MANSORY-XXXX-XXXX-XXXX"
        )
        return

    key = parts[1].strip()

    with connect() as con:
        result = con.execute(
            "DELETE FROM users WHERE access_key=?",
            (key,),
        )

        count = result.rowcount
        con.commit()

    await message.answer(
        screen(
            "Удаление ключа",
            "Ключ удалён." if count else "Ключ не найден.",
        ),
        parse_mode="HTML",
    )


# СБРОС ПРИВЯЗКИ УСТРОЙСТВА

@dp.message(Command("resetdevice"))
async def reset_device(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").split(maxsplit=1)

    if (
        len(parts) != 2
        or not KEY_PATTERN.fullmatch(parts[1].strip())
    ):
        await message.answer(
            "Использование:\n"
            "/resetdevice MANSORY-XXXX-XXXX-XXXX"
        )
        return

    key = parts[1].strip()

    with connect() as con:
        result = con.execute("""
            UPDATE users
            SET
                device_hash=NULL,
                device_model=NULL,
                last_seen=NULL
            WHERE access_key=?
        """, (key,))

        count = result.rowcount
        con.commit()

    await message.answer(
        screen(
            "Сброс устройства",
            (
                "Привязка сброшена.\n\n"
                "Ключ можно активировать "
                "на новом устройстве."
            ) if count else "Ключ не найден.",
        ),
        parse_mode="HTML",
    )


# API ПРОВЕРКИ КЛЮЧА

async def api_verify(request: web.Request):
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

        key = payload.get("key", "")
        device_id = payload.get("device_id", "")
        device_model = payload.get("device_model", "")

    except (ValueError, web.HTTPException):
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

    with connect() as con:
        row = con.execute(
            "SELECT user_id FROM users WHERE access_key=?",
            (key,),
        ).fetchone()

    if not row:
        return web.json_response(
            {"status": "invalid_key"}
        )

    user_id = int(row[0])
    bot = request.app["telegram_bot"]

    membership = await subscribed(bot, user_id)

    if membership is None:
        return web.json_response(
            {"status": "unavailable"},
            status=503,
        )

    if not membership:
        return web.json_response(
            {"status": "no_subscription"}
        )

    device_model = "".join(
        c for c in device_model
        if c.isprintable() and c not in "<>"
    )[:80] or "Android"

    device_hash = hashlib.sha256(
        device_id.lower().encode("ascii")
    ).hexdigest()

    with connect() as con:
        con.execute("BEGIN IMMEDIATE")

        record = con.execute(
            "SELECT device_hash FROM users WHERE access_key=?",
            (key,),
        ).fetchone()

        if not record:
            return web.json_response(
                {"status": "invalid_key"}
            )

        saved_hash = record[0]

        if (
            saved_hash is not None
            and saved_hash != device_hash
        ):
            return web.json_response(
                {"status": "device_bound_elsewhere"}
            )

        if saved_hash is None:
            con.execute("""
                UPDATE users
                SET device_hash=?
                WHERE access_key=?
                  AND device_hash IS NULL
            """, (device_hash, key))

        con.execute("""
            UPDATE users
            SET
                device_model=?,
                last_seen=CURRENT_TIMESTAMP
            WHERE access_key=?
        """, (device_model, key))

        con.commit()

    return web.json_response(
        {"status": "ok"}
    )


# ПРОВЕРКА РАБОТЫ СЕРВЕРА

async def api_health(request: web.Request):
    return web.json_response(
        {"status": "running"}
    )


# ЗАПУСК

async def main():
    if not TOKEN:
        raise RuntimeError(
            "Укажите BOT_TOKEN в переменной окружения."
        )

    with connect():
        pass

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    bot = Bot(token=TOKEN)

    app = web.Application(client_max_size=512)
    app["telegram_bot"] = bot

    app.router.add_post(
        "/api/verify",
        api_verify,
    )

    app.router.add_get(
        "/health",
        api_health,
    )

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(
        runner,
        host="0.0.0.0",
        port=PORT,
    )

    await site.start()

    logging.info(
        "MANSORY API запущен на порту %s",
        PORT,
    )

    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
