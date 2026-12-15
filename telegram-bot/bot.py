import asyncio
import logging
import os
import secrets
import sqlite3
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Document, InlineKeyboardButton, InlineKeyboardMarkup, Message

TOKEN = os.getenv('BOT_TOKEN', '9121774505:AAGjWOeHtIatMGKvdk2XCMcok8WkCtHlTv4').strip()
CHANNEL_ID = -1005889986636
ADMIN_ID = 8733257796
CHANNEL_URL = 'https://t.me/MansoryHolidolla_br'
DB_FILE = Path(__file__).with_name('bot.sqlite3')


def connect():
    con = sqlite3.connect(DB_FILE)
    con.execute('CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, access_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
    con.execute('CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)')
    con.commit()
    return con


def get_setting(name: str):
    with connect() as con:
        row = con.execute('SELECT value FROM settings WHERE name=?', (name,)).fetchone()
        return row[0] if row else None


def set_setting(name: str, value: str):
    with connect() as con:
        con.execute('INSERT INTO settings (name, value) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value', (name, value))
        con.commit()


def issue_key(user_id: int) -> str:
    with connect() as con:
        existing = con.execute('SELECT access_key FROM users WHERE user_id=?', (user_id,)).fetchone()
        if existing:
            return existing[0]
        key = 'MANSORY-' + secrets.token_hex(8).upper()
        con.execute('INSERT INTO users (user_id, access_key) VALUES (?, ?)', (user_id, key))
        con.commit()
        return key


def join_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='📢 Подписаться на канал', url=CHANNEL_URL)],
        [InlineKeyboardButton(text='✅ Проверить подписку', callback_data='check_sub')],
    ])


def menu_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='🔑 Получить ключ', callback_data='get_key')],
        [InlineKeyboardButton(text='📦 Скачать APK', callback_data='get_apk')],
        [InlineKeyboardButton(text='🔄 Проверить подписку', callback_data='check_sub')],
    ])


async def subscribed(bot: Bot, user_id: int) -> bool | None:
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
    except TelegramAPIError as e:
        logging.warning('Membership check failed: %s', e)
        return None
    if member.status in (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.MEMBER):
        return True
    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, 'is_member', False))
    return False


async def require_subscription(bot: Bot, user_id: int) -> tuple[bool, str]:
    status = await subscribed(bot, user_id)
    if status is None:
        return False, '⚠️ Не получилось проверить подписку. Убедитесь, что бот — администратор канала, и повторите попытку.'
    if not status:
        return False, '🔒 Сначала подпишитесь на наш канал, затем нажмите «Проверить подписку».'
    return True, ''


dp = Dispatcher()


@dp.message(CommandStart())
async def start(message: Message, bot: Bot):
    ok, problem = await require_subscription(bot, message.from_user.id)
    if not ok:
        await message.answer('👋 Добро пожаловать в MANSORY HOLIDOLLA!\n\n' + problem, reply_markup=join_keyboard())
        return
    await message.answer('✅ Подписка подтверждена!\nВыберите действие:', reply_markup=menu_keyboard())


@dp.callback_query(F.data == 'check_sub')
async def check_sub(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer('Подписка подтверждена!' if ok else 'Подписка не подтверждена', show_alert=False)
    if ok:
        await callback.message.answer('✅ Доступ открыт! Выберите действие:', reply_markup=menu_keyboard())
    else:
        await callback.message.answer(problem, reply_markup=join_keyboard())


@dp.callback_query(F.data == 'get_key')
async def get_key(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(problem, reply_markup=join_keyboard())
        return
    key = issue_key(callback.from_user.id)
    await callback.message.answer(f'🔑 Ваш персональный ключ:\n\n<code>{key}</code>\n\nКлюч закреплён за вашим Telegram ID.', parse_mode='HTML')


@dp.callback_query(F.data == 'get_apk')
async def get_apk(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(problem, reply_markup=join_keyboard())
        return
    apk_file_id = get_setting('apk_file_id')
    if not apk_file_id:
        await callback.message.answer('📦 APK пока не загружен администратором.')
        return
    try:
        await bot.send_document(chat_id=callback.from_user.id, document=apk_file_id, caption='📦 MANSORY HOLIDOLLA — APK')
    except TelegramAPIError:
        logging.exception('Failed to send APK')
        await callback.message.answer('⚠️ Не удалось отправить APK. Сообщите администратору.')


@dp.message(Command('setapk'))
async def set_apk_command(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    if not message.reply_to_message or not message.reply_to_message.document:
        await message.answer('Ответь командой /setapk на сообщение с APK-файлом.')
        return
    await save_apk(message, message.reply_to_message.document)


async def save_apk(message: Message, document: Document):
    filename = (document.file_name or '').lower()
    if not filename.endswith('.apk'):
        await message.answer('❌ Нужен файл с расширением .apk.')
        return
    set_setting('apk_file_id', document.file_id)
    set_setting('apk_filename', document.file_name or 'app.apk')
    await message.answer('✅ APK сохранён. Подписчики смогут получить его кнопкой «Скачать APK».')


@dp.message(F.document)
async def admin_upload(message: Message):
    if message.from_user.id == ADMIN_ID:
        await save_apk(message, message.document)


@dp.message(Command('stats'))
async def stats(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    with connect() as con:
        total = con.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    apk_name = get_setting('apk_filename') or 'не загружен'
    await message.answer(f'📊 Выдано ключей: {total}\n📦 APK: {apk_name}')


@dp.message(Command('mykey'))
async def mykey(message: Message, bot: Bot):
    ok, problem = await require_subscription(bot, message.from_user.id)
    if not ok:
        await message.answer(problem, reply_markup=join_keyboard())
        return
    await message.answer(f'🔑 Ваш ключ: <code>{issue_key(message.from_user.id)}</code>', parse_mode='HTML')


async def main():
    if not TOKEN:
        raise RuntimeError('Укажите BOT_TOKEN в переменной окружения.')
    with connect():
        pass
    logging.basicConfig(level=logging.INFO)
    bot = Bot(token=TOKEN)
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == '__main__':
    asyncio.run(main())
