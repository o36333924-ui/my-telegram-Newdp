
import asyncio
import fcntl
import hashlib
import html
import logging
import os
import re
import secrets
import sqlite3
import string
import sys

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

# MANSORY HOLIDOLLA

TOKEN = os.getenv("BOT_TOKEN", "9121774505:AAGjWOeHtIatMGKvdk2XCMcok8WkCtHlTv4").strip()
ADMIN_ID = 8733257796
CHANNEL_ID = -1005889986636
CHANNEL_URL = "https://t.me/MansoryHolidolla_br"
PORT = int(os.getenv("PORT", "3000"))

DB_FILE = Path(__file__).with_name("bot.sqlite3")

KEY_PATTERN = re.compile(
    r"^MANSORY-[A-Z0-9]{4}(?:-[A-Z0-9]{4}){2}$"
)
DEVICE_PATTERN = re.compile(r"^[0-9a-fA-F]{16}$")

TITLE = "<b>MANSORY HOLIDOLLA</b>"
dp = Dispatcher()


# DATABASE

def connect():
    con = sqlite3.connect(DB_FILE, timeout=30)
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


# KEY SYSTEM

def issue_key(user_id):
    alphabet = string.ascii_uppercase + string.digits

    with connect() as con:
        old = con.execute(
            "SELECT access_key FROM users WHERE user_id=?",
            (user_id,),
        ).fetchone()

        if old and KEY_PATTERN.fullmatch(old[0]):
            return old[0]

        for _ in range(30):
            key = "MANSORY-" + "-".join(
                "".join(
                    secrets.choice(alphabet)
                    for _ in range(4)
                )
                for _ in range(3)
            )

            try:
                con.execute("""
                    INSERT INTO users(user_id, access_key)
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


# DESIGN

def screen(title, body):
    return (
        f"{TITLE}\n\n"
        f"<b>{title}</b>\n\n"
        f"{body}"
    )


def main_text():
    return (
        f"{TITLE}\n\n"
        "Подписка подтверждена.\n\n"
        "Выберите нужный раздел."
    )


def menu_keyboard():
    names = (
        ("Мой ключ", "get_key"),
        ("Скачать приложение", "get_apk"),
        ("Сбросить привязку", "reset_my_device"),
        ("Проверить подписку", "check_sub"),
    )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=name,
                    callback_data=action,
                )
            ]
            for name, action in names
        ]
    )


def join_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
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
    ])


def back_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="Вернуться в меню",
                callback_data="go_menu",
            )
        ]
    ])


def reset_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="Подтвердить сброс",
                callback_data="confirm_device_reset",
            )
        ],
        [
            InlineKeyboardButton(
                text="Отмена",
                callback_data="go_menu",
            )
        ],
    ])


# SUBSCRIPTION

async def subscribed(bot, user_id):
    try:
        member = await bot.get_chat_member(
            chat_id=CHANNEL_ID,
            user_id=user_id,
        )
    except TelegramAPIError as error:
        logging.warning(
            "Ошибка проверки подписки: %s", error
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
    result = await subscribed(bot, user_id)

    if result is None:
        return (
            False,
            "Не удалось проверить подписку. "
            "Повторите попытку позднее.",
        )

    if not result:
        return (
            False,
            "Подписка не найдена.\n\n"
            "Подпишитесь на канал и нажмите "
            "«Проверить подписку».",
        )

    return True, ""


def update_profile(user):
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


# START AND MENU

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

    update_profile(message.from_user)

    await message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


@dp.callback_query(F.data == "go_menu")
async def go_menu(callback: CallbackQuery, bot: Bot):
    await callback.answer()

    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    await callback.message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


@dp.callback_query(F.data == "check_sub")
async def check_sub(callback: CallbackQuery, bot: Bot):
    await callback.answer()

    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            screen("Подписка не найдена", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    update_profile(callback.from_user)

    await callback.message.answer(
        main_text(),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


# MY KEY

async def send_key(message, bot, user):
    ok, problem = await require_subscription(bot, user.id)

    if not ok:
        await message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    key = issue_key(user.id)
    update_profile(user)

    await message.answer(
        screen(
            "Ваш ключ",
            "Персональный ключ доступа:\n\n"
            f"<code>{html.escape(key)}</code>\n\n"
            "Скопируйте ключ и вставьте его "
            "в приложение.\n\n"
            "Ключ привязывается к одному "
            "устройству при первой активации.",
        ),
        parse_mode="HTML",
        reply_markup=back_keyboard(),
    )


@dp.callback_query(F.data == "get_key")
async def get_key(callback: CallbackQuery, bot: Bot):
    await callback.answer()
    await send_key(
        callback.message, bot, callback.from_user
    )


@dp.message(Command("mykey"))
async def mykey(message: Message, bot: Bot):
    await send_key(message, bot, message.from_user)


# RESET DEVICE

@dp.callback_query(F.data == "reset_my_device")
async def reset_my_device(callback: CallbackQuery, bot: Bot):
    await callback.answer()

    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    with connect() as con:
        row = con.execute("""
            SELECT access_key, device_hash, device_model
            FROM users WHERE user_id=?
        """, (callback.from_user.id,)).fetchone()

    if not row:
        text = "У вас пока нет ключа."
    elif not row[1]:
        text = "Ваш ключ ещё не привязан к устройству."
    else:
        device = html.escape(row[2] or "Android")

        await callback.message.answer(
            screen(
                "Сброс привязки",
                f"Текущее устройство: <b>{device}</b>\n\n"
                "Вы действительно хотите отвязать ключ?\n\n"
                "После сброса его можно активировать "
                "на другом телефоне.",
            ),
            parse_mode="HTML",
            reply_markup=reset_keyboard(),
        )
        return

    await callback.message.answer(
        screen("Сброс привязки", text),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


@dp.callback_query(F.data == "confirm_device_reset")
async def confirm_device_reset(
    callback: CallbackQuery,
    bot: Bot,
):
    await callback.answer()

    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    with connect() as con:
        con.execute("BEGIN IMMEDIATE")

        row = con.execute("""
            SELECT device_hash
            FROM users WHERE user_id=?
        """, (callback.from_user.id,)).fetchone()

        if not row:
            result = "У вас пока нет ключа."

        elif not row[0]:
            result = "Ваш ключ не привязан к устройству."

        else:
            con.execute("""
                UPDATE users
                SET
                    device_hash=NULL,
                    device_model=NULL,
                    last_seen=NULL
                WHERE user_id=?
            """, (callback.from_user.id,))

            result = (
                "Привязка успешно сброшена.\n\n"
                "Ключ остался прежним.\n\n"
                "Теперь его можно активировать "
                "на другом телефоне."
            )

        con.commit()

    await callback.message.answer(
        screen("Сброс привязки", result),
        parse_mode="HTML",
        reply_markup=menu_keyboard(),
    )


# APK

async def save_apk(message, document):
    filename = document.file_name or ""

    if not filename.lower().endswith(".apk"):
        await message.answer("Отправьте APK-файл.")
        return

    set_setting("apk_file_id", document.file_id)
    set_setting("apk_filename", filename)

    await message.answer(
        screen(
            "Приложение обновлено",
            "Новый APK доступен подписчикам.",
        ),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "get_apk")
async def get_apk(callback: CallbackQuery, bot: Bot):
    await callback.answer()

    ok, problem = await require_subscription(
        bot, callback.from_user.id
    )

    if not ok:
        await callback.message.answer(
            screen("Доступ закрыт", problem),
            parse_mode="HTML",
            reply_markup=join_keyboard(),
        )
        return

    file_id = get_setting("apk_file_id")

    if not file_id:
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
            document=file_id,
            caption=f"{TITLE}\n\nУстановочный APK-файл.",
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


# ADMIN STATS

@dp.message(Command("stats"))
async def stats(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    with connect() as con:
        rows = con.execute("""
            SELECT
                user_id, access_key, device_hash,
                device_model, tg_username, tg_name,
                last_seen
            FROM users
            ORDER BY user_id
        """).fetchall()

    activated = sum(1 for row in rows if row[2])
    apk = get_setting("apk_filename") or "Не загружен"

    await message.answer(
        screen(
            "Статистика",
            f"Выдано ключей: <b>{len(rows)}</b>\n"
            f"Привязано устройств: <b>{activated}</b>\n"
            f"Без привязки: <b>{len(rows) - activated}</b>\n\n"
            f"APK: {html.escape(apk)}",
        ),
        parse_mode="HTML",
    )

    chunk = ""

    for number, row in enumerate(rows, 1):
        (
            user_id, key, device_hash,
            device_model, username, name, last_seen,
        ) = row

        tg_user = (
            "@" + html.escape(username)
            if username
            else html.escape(name or "Неизвестен")
        )

        device = (
            html.escape(device_model or "Android")
            if device_hash
            else "Не активирован"
        )

        entry = (
            f"<b>Пользователь #{number}</b>\n"
            f"Telegram: {tg_user}\n"
            f"ID: <code>{user_id}</code>\n"
            f"Ключ: <code>{html.escape(key)}</code>\n"
            f"Устройство: {device}\n"
            f"Привязка: {'Да' if device_hash else 'Нет'}\n"
            f"Последний вход: "
            f"{html.escape(last_seen or 'Нет данных')} UTC\n\n"
        )

        if len(chunk) + len(entry) > 3500:
            await message.answer(chunk, parse_mode="HTML")
            chunk = ""

        chunk += entry

    if chunk:
        await message.answer(chunk, parse_mode="HTML")


# ADMIN COMMANDS

@dp.message(Command("genkey"))
async def genkey(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").split(maxsplit=1)

    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer(
            "Использование: /genkey TELEGRAM_ID"
        )
        return

    user_id = int(parts[1])
    key = issue_key(user_id)

    await message.answer(
        screen(
            "Ключ пользователя",
            f"ID: <code>{user_id}</code>\n\n"
            f"<code>{html.escape(key)}</code>",
        ),
        parse_mode="HTML",
    )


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

    with connect() as con:
        count = con.execute(
            "DELETE FROM users WHERE access_key=?",
            (parts[1].strip(),),
        ).rowcount
        con.commit()

    await message.answer(
        screen(
            "Удаление ключа",
            "Ключ удалён." if count else "Ключ не найден.",
        ),
        parse_mode="HTML",
    )


@dp.message(Command("resetdevice"))
async def admin_reset_device(message: Message):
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

    with connect() as con:
        count = con.execute("""
            UPDATE users
            SET
                device_hash=NULL,
                device_model=NULL,
                last_seen=NULL
            WHERE access_key=?
        """, (parts[1].strip(),)).rowcount

        con.commit()

    await message.answer(
        screen(
            "Сброс привязки",
            (
                "Привязка сброшена."
                if count
                else "Ключ не найден."
            ),
        ),
        parse_mode="HTML",
    )


# LICENSE API

async def api_verify(request):
    try:
        if (
            request.content_length is not None
            and request.content_length > 512
        ):
            return web.json_response(
                {"status": "invalid_key"}
            )

        data = await request.json()

        if not isinstance(data, dict):
            raise ValueError("Invalid JSON")

        key = data.get("key", "")
        device_id = data.get("device_id", "")
        model = data.get("device_model", "")

    except (ValueError, web.HTTPException):
        return web.json_response(
            {"status": "invalid_key"}
        )

    if (
        not isinstance(key, str)
        or not KEY_PATTERN.fullmatch(key)
        or not isinstance(device_id, str)
        or not DEVICE_PATTERN.fullmatch(device_id)
        or not isinstance(model, str)
        or len(model) > 100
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

    bot = request.app["telegram_bot"]

    member = await subscribed(bot, int(row[0]))

    if member is None:
        return web.json_response(
            {"status": "unavailable"},
            status=503,
        )

    if not member:
        return web.json_response(
            {"status": "no_subscription"}
        )

    device_hash = hashlib.sha256(
        device_id.lower().encode("ascii")
    ).hexdigest()

    model = "".join(
        c for c in model
        if c.isprintable() and c not in "<>"
    )[:80] or "Android"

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

        if (
            record[0] is not None
            and record[0] != device_hash
        ):
            return web.json_response(
                {"status": "device_bound_elsewhere"}
            )

        if record[0] is None:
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
        """, (model, key))

        con.commit()

    return web.json_response({"status": "ok"})


async def api_health(request):
    return web.json_response(
        {"status": "running"}
    )


# SINGLE INSTANCE PROTECTION

def acquire_lock():
    lock = open("/tmp/mansory_holidolla.lock", "w")

    try:
        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )
    except BlockingIOError:
        lock.close()
        return None

    lock.write(str(os.getpid()))
    lock.flush()
    return lock


# MAIN

async def main():
    if not TOKEN:
        raise RuntimeError(
            "Укажите BOT_TOKEN в переменных окружения."
        )

    with connect():
        pass

    bot = Bot(token=TOKEN)

    app = web.Application(client_max_size=512)
    app["telegram_bot"] = bot

    app.router.add_post("/api/verify", api_verify)
    app.router.add_get("/health", api_health)

    runner = web.AppRunner(app)

    try:
        await runner.setup()

        site = web.TCPSite(
            runner,
            host="0.0.0.0",
            port=PORT,
        )

        await site.start()

        logging.info(
            "MANSORY API started on port %s",
            PORT,
        )

        # Polling запускается только здесь.
        await dp.start_polling(bot)

    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(message)s"
        ),
    )

    lock = acquire_lock()

    if lock is None:
        logging.error(
            "MANSORY HOLIDOLLA уже запущен "
            "в этом контейнере."
        )
        sys.exit(1)

    try:
        asyncio.run(main())
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
