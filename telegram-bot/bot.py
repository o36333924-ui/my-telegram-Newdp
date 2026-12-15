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
from aiogram.types import CallbackQuery, Document, InlineKeyboardButton, InlineKeyboardMarkup, Message

TOKEN = os.getenv('BOT_TOKEN', '').strip()
CHANNEL_ID = -1005889986636
ADMIN_ID = 8733257796
CHANNEL_URL = 'https://t.me/MansoryHolidolla_br'
DB_FILE = Path(__file__).with_name('bot.sqlite3')
PORT = int(os.getenv('PORT', '3000'))
KEY_PATTERN = re.compile(r'^MANSORY-[A-Z0-9]{4}(?:-[A-Z0-9]{4}){2}$')
DEVICE_PATTERN = re.compile(r'^[0-9a-fA-F]{16}$')


def connect():
    con = sqlite3.connect(DB_FILE)
    con.execute('CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, access_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
    # Automatic migration: preserve previously issued keys and their owners.
    columns = {row[1] for row in con.execute('PRAGMA table_info(users)')}
    if 'device_hash' not in columns:
        con.execute('ALTER TABLE users ADD COLUMN device_hash TEXT')
    for field in ('device_model', 'tg_username', 'tg_name', 'last_seen'):
        if field not in columns:
            con.execute(f'ALTER TABLE users ADD COLUMN {field} TEXT')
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
        if existing and KEY_PATTERN.fullmatch(existing[0]):
            return existing[0]
        # Старые ключи без разделителей перевыпускаются в новом формате.
        for _ in range(10):
            alphabet = string.ascii_uppercase + string.digits
            key = 'MANSORY-' + '-'.join(''.join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))
            try:
                con.execute('INSERT INTO users(user_id,access_key) VALUES (?,?) '
                            'ON CONFLICT(user_id) DO UPDATE SET access_key=excluded.access_key, device_hash=NULL', (user_id, key))
                con.commit()
                return key
            except sqlite3.IntegrityError:
                pass
        raise RuntimeError('Не удалось создать уникальный ключ')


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


def update_tg_profile(user):
    if not user:
        return
    name = ' '.join(filter(None, [user.first_name, user.last_name]))[:120]
    with connect() as con:
        con.execute('UPDATE users SET tg_username=?, tg_name=? WHERE user_id=?',
                    ((user.username or '')[:64], name, user.id))
        con.commit()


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
    update_tg_profile(callback.from_user)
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
        rows = con.execute(
            'SELECT user_id, access_key, device_hash, device_model, '
            'tg_username, tg_name, last_seen FROM users ORDER BY user_id'
        ).fetchall()
    apk_name = get_setting('apk_filename') or 'не загружен'
    activated = sum(1 for r in rows if r[2])
    header = (f'📊 <b>MANSORY — статистика</b>\n'
              f'Ключей: {len(rows)} | Привязано устройств: {activated}\n'
              f'APK: {html.escape(apk_name)}\n\n')
    chunks = [header]
    for user_id, key, device_hash, device_model, username, name, last_seen in rows:
        user = f'@{html.escape(username)}' if username else html.escape(name or 'Неизвестен')
        model = html.escape(device_model or 'Модель ещё не передана') if device_hash else 'Не активирован'
        entry = (f'👤 {user} | ID: <code>{user_id}</code>\n'
                 f'🔑 <code>{html.escape(key)}</code>\n'
                 f'📱 {model}\n'
                 f'🔒 {"Привязан" if device_hash else "Нет привязки"}\n'
                 f'🕒 {html.escape(last_seen or "Нет входов")} UTC\n\n')
        if len(chunks[-1]) + len(entry) > 3500:
            chunks.append('')
        chunks[-1] += entry
    for chunk in chunks:
        await message.answer(chunk, parse_mode='HTML')


@dp.message(Command('mykey'))
async def mykey(message: Message, bot: Bot):
    ok, problem = await require_subscription(bot, message.from_user.id)
    if not ok:
        await message.answer(problem, reply_markup=join_keyboard())
        return
    key = issue_key(message.from_user.id)
    update_tg_profile(message.from_user)
    await message.answer(f'🔑 Ваш ключ: <code>{key}</code>', parse_mode='HTML')




# Ключ является секретом доступа (bearer credential). Не публикуйте его.
# Проверка всегда выполняется на сервере; в APK не размещайте токен Telegram-бота.
async def api_verify(request: web.Request) -> web.Response:
    try:
        if request.content_length is not None and request.content_length > 512:
            return web.json_response({'status': 'invalid_key'})
        payload = await request.json()
        key = payload.get('key', '') if isinstance(payload, dict) else ''
        device_id = payload.get('device_id', '') if isinstance(payload, dict) else ''
        device_model = payload.get('device_model', '') if isinstance(payload, dict) else ''
    except (ValueError, web.HTTPException):
        return web.json_response({'status': 'invalid_key'})

    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key) or not isinstance(device_id, str) or not DEVICE_PATTERN.fullmatch(device_id) or not isinstance(device_model, str) or len(device_model) > 100:
        return web.json_response({'status': 'invalid_key'})
    with connect() as con:
        row = con.execute('SELECT user_id FROM users WHERE access_key=?', (key,)).fetchone()
    if not row:
        return web.json_response({'status': 'invalid_key'})

    bot: Bot = request.app['telegram_bot']
    membership = await subscribed(bot, int(row[0]))
    if membership is None:
        return web.json_response({'status': 'unavailable'}, status=503)
    if not membership:
        return web.json_response({'status': 'no_subscription'})
    # Device binding happens *after* subscription verification. Transaction
    # ensures that two simultaneous first activations cannot claim one key.
    device_model = ''.join(c for c in device_model if c.isprintable() and c not in '<>')[:80] or 'Android (модель неизвестна)'
    digest = hashlib.sha256(device_id.lower().encode('ascii')).hexdigest()
    with connect() as con:
        con.execute('BEGIN IMMEDIATE')
        record = con.execute('SELECT device_hash FROM users WHERE access_key=?', (key,)).fetchone()
        if record is None:
            return web.json_response({'status': 'invalid_key'})
        if record[0] is not None and record[0] != digest:
            return web.json_response({'status': 'device_bound_elsewhere'})
        if record[0] is None:
            con.execute('UPDATE users SET device_hash=? WHERE access_key=? AND device_hash IS NULL', (digest, key))
        con.execute('UPDATE users SET device_model=?, last_seen=CURRENT_TIMESTAMP WHERE access_key=?', (device_model, key))
        con.commit()
    return web.json_response({'status': 'ok'})


async def api_health(request: web.Request) -> web.Response:
    return web.json_response({'status': 'running'})


@dp.message(Command('resetdevice'))
async def reset_device(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or '').split(maxsplit=1)
    if len(parts) != 2 or not KEY_PATTERN.fullmatch(parts[1].strip()):
        await message.answer('Использование: /resetdevice MANSORY-XXXX-XXXX-XXXX')
        return
    with connect() as con:
        result = con.execute('UPDATE users SET device_hash=NULL, device_model=NULL, last_seen=NULL WHERE access_key=?', (parts[1].strip(),))
        con.commit()
    await message.answer('Привязка устройства сброшена. Следующий успешный вход привяжет новое устройство.' if result.rowcount else 'Ключ не найден.')


@dp.message(Command('delkey'))
async def delkey(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or '').split(maxsplit=1)
    if len(parts) != 2 or not KEY_PATTERN.fullmatch(parts[1].strip()):
        await message.answer('Использование: /delkey MANSORY-XXXX-XXXX-XXXX')
        return
    with connect() as con:
        count = con.execute('DELETE FROM users WHERE access_key=?', (parts[1].strip(),)).rowcount
        con.commit()
    await message.answer('Ключ аннулирован.' if count else 'Ключ не найден.')


@dp.message(Command('genkey'))
async def genkey(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or '').split(maxsplit=1)
    if len(parts) != 2 or not parts[1].strip().isdigit():
        await message.answer('Использование: /genkey TELEGRAM_USER_ID')
        return
    user_id = int(parts[1].strip())
    await message.answer(f'Ключ для {user_id}: <code>{issue_key(user_id)}</code>', parse_mode='HTML')


async def main():
    if not TOKEN:
        raise RuntimeError('Укажите BOT_TOKEN в переменной окружения.')
    with connect():
        pass
    logging.basicConfig(level=logging.INFO)
    bot = Bot(token=TOKEN)
    app = web.Application(client_max_size=512)
    app['telegram_bot'] = bot
    app.router.add_post('/api/verify', api_verify)
    app.router.add_get('/health', api_health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host='0.0.0.0', port=PORT)
    await site.start()
    logging.info('License API listening on port %d', PORT)
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == '__main__':
    asyncio.run(main())
