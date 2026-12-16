import asyncio
import fcntl
import sys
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

TOKEN = os.getenv('BOT_TOKEN', '9121774505:AAGjWOeHtIatMGKvdk2XCMcok8WkCtHlTv4').strip()
ADMIN_ID = 8733257796
CHANNELS = (
    (-1005889986636, 'Mansory Holidolla', 'https://t.me/MansoryHolidolla_br'),
    (-1003952277051, 'Rampage Syndicate', 'https://t.me/rampagesoft'),
)
# Set DB_PATH to an absolute path on a persistent Bothost volume if one exists.
# Without DB_PATH, use bot.sqlite3 next to this bot.py (as in the old version).
DB_FILE = Path(os.getenv('DB_PATH', str(Path(__file__).with_name('bot.sqlite3')))).expanduser().resolve()
PORT = int(os.getenv('PORT', '3000'))
KEY_PATTERN = re.compile(r'^MANSORY-[A-Z0-9]{4}(?:-[A-Z0-9]{4}){2}$')
DEVICE_PATTERN = re.compile(r'^[0-9a-fA-F]{16}$')


def connect():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.execute('PRAGMA busy_timeout=30000')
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
        if existing and existing[0]:
            # Never silently replace an already issued key on restart.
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


# Minimal interface, no emoji or decorative separators.
BOT_TITLE = '<b>MANSORY HOLIDOLLA</b>'

def screen(title: str, body: str) -> str:
    return f'{BOT_TITLE}\n\n<b>{title}</b>\n\n{body}'


def join_keyboard():
    rows = [
        [InlineKeyboardButton(text=f'Подписаться: {name}', url=url)]
        for _, name, url in CHANNELS
    ]
    rows.append([InlineKeyboardButton(text='Проверить подписки', callback_data='check_sub')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Мой ключ', callback_data='get_key')],
        [InlineKeyboardButton(text='Скачать приложение', callback_data='get_apk')],
        [InlineKeyboardButton(text='Сбросить привязку', callback_data='reset_my_device')],
        [InlineKeyboardButton(text='Проверить подписки', callback_data='check_sub')],
    ])


def back_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Вернуться в меню', callback_data='go_menu')],
    ])


async def subscribed(bot: Bot, user_id: int) -> bool | None:
    """True only when joined to every required channel; None on Telegram error."""
    for channel_id, channel_name, _ in CHANNELS:
        try:
            member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        except TelegramAPIError as e:
            logging.warning('Membership check failed for %s: %s', channel_name, e)
            return None
        if member.status in (
            ChatMemberStatus.CREATOR,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.MEMBER,
        ):
            continue
        if member.status == ChatMemberStatus.RESTRICTED and getattr(member, 'is_member', False):
            continue
        return False
    return True


async def require_subscription(bot: Bot, user_id: int) -> tuple[bool, str]:
    status = await subscribed(bot, user_id)
    if status is None:
        return False, ('Не удалось проверить подписки. Повторите попытку позднее.\n\n'
                       'Убедитесь, что бот назначен администратором обоих каналов.')
    if not status:
        return False, ('Необходимо подписаться на оба канала:\n\n'
                       'Mansory Holidolla — @MansoryHolidolla_br\n'
                       'Rampage Syndicate — @rampagesoft\n\n'
                       'После подписки нажмите «Проверить подписки».')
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
        await message.answer(
            screen('ДОСТУП К СИСТЕМЕ', problem),
            parse_mode='HTML', reply_markup=join_keyboard()
        )
        return
    update_tg_profile(message.from_user)
    await message.answer(
        BOT_TITLE + '\n\nПодписка подтверждена.\n\nВыберите нужный раздел.',
        parse_mode='HTML', reply_markup=menu_keyboard()
    )


@dp.callback_query(F.data == 'go_menu')
async def go_menu(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(screen('ДОСТУП ЗАКРЫТ', problem), parse_mode='HTML', reply_markup=join_keyboard())
        return
    await callback.message.answer(BOT_TITLE + '\n\nПодписка подтверждена.\n\nВыберите нужный раздел.', parse_mode='HTML', reply_markup=menu_keyboard())


@dp.callback_query(F.data == 'check_sub')
async def check_sub(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer('Подписка подтверждена' if ok else 'Подписка не подтверждена', show_alert=False)
    if ok:
        update_tg_profile(callback.from_user)
        await callback.message.answer(
            BOT_TITLE + '\n\nПодписка подтверждена.\n\nВыберите нужный раздел.',
            parse_mode='HTML', reply_markup=menu_keyboard()
        )
    else:
        await callback.message.answer(screen('ДОСТУП ЗАКРЫТ', problem), parse_mode='HTML', reply_markup=join_keyboard())


@dp.callback_query(F.data == 'get_key')
async def get_key(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(screen('ДОСТУП ЗАКРЫТ', problem), parse_mode='HTML', reply_markup=join_keyboard())
        return
    key = issue_key(callback.from_user.id)
    update_tg_profile(callback.from_user)
    body = (f'Ваш персональный ключ:\n\n<code>{html.escape(key)}</code>\n\n'
            'Скопируйте ключ и вставьте его в окно авторизации приложения.\n\n'
            'Ключ индивидуален и привязывается к одному устройству при первой активации.')
    await callback.message.answer(screen('ЛИЦЕНЗИОННЫЙ КЛЮЧ', body), parse_mode='HTML', reply_markup=back_keyboard())


def confirm_reset_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Подтвердить сброс', callback_data='confirm_device_reset')],
        [InlineKeyboardButton(text='Отмена', callback_data='go_menu')],
    ])


@dp.callback_query(F.data == 'reset_my_device')
async def reset_my_device(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(screen('Доступ закрыт', problem), parse_mode='HTML', reply_markup=join_keyboard())
        return
    with connect() as con:
        row = con.execute('SELECT access_key, device_hash, device_model FROM users WHERE user_id=?',
                          (callback.from_user.id,)).fetchone()
    if not row:
        text = 'У вас пока нет ключа. Сначала нажмите «Мой ключ».'
    elif not row[1]:
        text = 'Ваш ключ пока не привязан к устройству.'
    else:
        await callback.message.answer(
            screen('Сброс привязки',
                   f'Текущее устройство: {html.escape(row[2] or "Android")}\n\n'
                   'Подтвердите отвязку. После сброса ключ можно активировать на новом телефоне.'),
            parse_mode='HTML', reply_markup=confirm_reset_keyboard())
        return
    await callback.message.answer(screen('Сброс привязки', text), parse_mode='HTML', reply_markup=menu_keyboard())


@dp.callback_query(F.data == 'confirm_device_reset')
async def confirm_device_reset(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(screen('Доступ закрыт', problem), parse_mode='HTML', reply_markup=join_keyboard())
        return
    with connect() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT device_hash FROM users WHERE user_id=?', (callback.from_user.id,)).fetchone()
        if row and row[0]:
            con.execute('UPDATE users SET device_hash=NULL, device_model=NULL, last_seen=NULL WHERE user_id=?',
                        (callback.from_user.id,))
            text = 'Привязка сброшена. Ваш ключ не изменился. Теперь его можно активировать на другом устройстве.'
        elif row:
            text = 'Ваш ключ не привязан к устройству.'
        else:
            text = 'У вас пока нет ключа.'
        con.commit()
    await callback.message.answer(screen('Сброс привязки', text), parse_mode='HTML', reply_markup=menu_keyboard())


@dp.callback_query(F.data == 'get_apk')
async def get_apk(callback: CallbackQuery, bot: Bot):
    ok, problem = await require_subscription(bot, callback.from_user.id)
    await callback.answer()
    if not ok:
        await callback.message.answer(screen('ДОСТУП ЗАКРЫТ', problem), parse_mode='HTML', reply_markup=join_keyboard())
        return
    apk_file_id = get_setting('apk_file_id')
    if not apk_file_id:
        await callback.message.answer(screen('ПРИЛОЖЕНИЕ', 'Файл пока не загружен администратором.'), parse_mode='HTML', reply_markup=back_keyboard())
        return
    try:
        await bot.send_document(chat_id=callback.from_user.id, document=apk_file_id,
                                caption=screen('ПРИЛОЖЕНИЕ', 'Установочный APK-файл.'), parse_mode='HTML')
    except TelegramAPIError:
        logging.exception('Failed to send APK')
        await callback.message.answer(screen('ОШИБКА ЗАГРУЗКИ', 'Не удалось отправить файл. Обратитесь к администратору.'), parse_mode='HTML')


@dp.message(Command('setapk'))
async def set_apk_command(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    if not message.reply_to_message or not message.reply_to_message.document:
        await message.answer('Ответьте командой /setapk на сообщение с APK-файлом.')
        return
    await save_apk(message, message.reply_to_message.document)


async def save_apk(message: Message, document: Document):
    filename = (document.file_name or '').lower()
    if not filename.endswith('.apk'):
        await message.answer('Требуется файл формата .apk.')
        return
    set_setting('apk_file_id', document.file_id)
    set_setting('apk_filename', document.file_name or 'app.apk')
    await message.answer(screen('ФАЙЛ ОБНОВЛЁН', 'APK сохранён и доступен подписчикам.'), parse_mode='HTML')


@dp.message(F.document)
async def admin_upload(message: Message):
    if message.from_user.id == ADMIN_ID:
        await save_apk(message, message.document)


@dp.message(Command('enable'))
async def enable_service(message: Message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    set_setting('license_service_status', '1')
    await message.answer(screen('СТАТУС СЕРВИСА', 'Доступ к проверке лицензий включён (1).'), parse_mode='HTML')


@dp.message(Command('disable'))
async def disable_service(message: Message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    set_setting('license_service_status', '2')
    await message.answer(screen('СТАТУС СЕРВИСА', 'Доступ к проверке лицензий отключён (2).'), parse_mode='HTML')


@dp.message(Command('status'))
async def service_status(message: Message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    state = get_setting('license_service_status') or '1'
    await message.answer(screen('СТАТУС СЕРВИСА',
                                f'Статус: {state} — ' + ('включён' if state == '1' else 'отключён')),
                         parse_mode='HTML')


# Client versions are compared numerically: 6.10 > 6.9.
VERSION_PATTERN = re.compile(r'^\d+(?:\.\d+){1,2}$')


def version_parts(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split('.'))


@dp.message(Command('setversion'))
async def set_minimum_version(message: Message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    args = (message.text or '').split()
    if len(args) != 2 or not VERSION_PATTERN.fullmatch(args[1]):
        await message.answer('Использование: /setversion 6.1')
        return
    value = args[1]
    set_setting('license_min_version', value)
    await message.answer(f'Минимальная версия: {value}. Старые версии больше не получат доступ.')


@dp.message(Command('version'))
async def show_minimum_version(message: Message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await message.answer('Минимальная версия: ' + (get_setting('license_min_version') or '6.0'))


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
    header = screen('СТАТИСТИКА',
        f'Выдано ключей: <b>{len(rows)}</b>\n'
        f'Активных привязок: <b>{activated}</b>\n'
        f'APK: {html.escape(apk_name)}')
    await message.answer(header, parse_mode='HTML')
    if not rows:
        return
    chunks = []
    current = ''
    for i, (user_id, key, device_hash, device_model, username, name, last_seen) in enumerate(rows, 1):
        user = f'@{html.escape(username)}' if username else html.escape(name or 'Неизвестен')
        model = html.escape(device_model or 'Модель не передана') if device_hash else 'Не активирован'
        entry = (f'<b>ПОЛЬЗОВАТЕЛЬ {i}</b>\n'
                 f'Telegram: {user}\n'
                 f'ID: <code>{user_id}</code>\n'
                 f'Ключ: <code>{html.escape(key)}</code>\n'
                 f'Устройство: {model}\n'
                 f'Привязка: {"Да" if device_hash else "Нет"}\n'
                 f'Последний вход: {html.escape(last_seen or "Нет данных")} UTC\n'
                 '\n')
        if len(current) + len(entry) > 3500:
            chunks.append(current)
            current = ''
        current += entry
    if current:
        chunks.append(current)
    for chunk in chunks:
        await message.answer(chunk, parse_mode='HTML')


@dp.message(Command('mykey'))
async def mykey(message: Message, bot: Bot):
    ok, problem = await require_subscription(bot, message.from_user.id)
    if not ok:
        await message.answer(screen('ДОСТУП ЗАКРЫТ', problem), parse_mode='HTML', reply_markup=join_keyboard())
        return
    key = issue_key(message.from_user.id)
    update_tg_profile(message.from_user)
    await message.answer(screen('ВАШ КЛЮЧ', f'<code>{html.escape(key)}</code>\n\nКлюч привязывается к одному устройству.'), parse_mode='HTML', reply_markup=menu_keyboard())


# Ключ является секретом доступа (bearer credential). Не публикуйте его.
# Проверка всегда выполняется на сервере; в APK не размещайте токен Telegram-бота.
async def api_verify(request: web.Request) -> web.Response:
    # Fail closed when the owner disables access. Stored in the existing SQLite DB.
    if get_setting('license_service_status') == '2':
        return web.json_response({'status': 'disabled', 'service_status': 2},
                                 headers={'Cache-Control': 'no-store'})
    try:
        if request.content_length is not None and request.content_length > 512:
            return web.json_response({'status': 'invalid_key'})
        payload = await request.json()
        key = payload.get('key', '') if isinstance(payload, dict) else ''
        device_id = payload.get('device_id', '') if isinstance(payload, dict) else ''
        device_model = payload.get('device_model', '') if isinstance(payload, dict) else ''
        client_version = payload.get('version', '6.0') if isinstance(payload, dict) else '6.0'
    except (ValueError, web.HTTPException):
        return web.json_response({'status': 'invalid_key'})

    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key) or not isinstance(device_id, str) or not DEVICE_PATTERN.fullmatch(device_id) or not isinstance(device_model, str) or len(device_model) > 100:
        return web.json_response({'status': 'invalid_key'})
    minimum_version = get_setting('license_min_version') or '6.0'
    if (not isinstance(client_version, str) or
            not VERSION_PATTERN.fullmatch(client_version) or
            version_parts(client_version) < version_parts(minimum_version)):
        return web.json_response({'status': 'update_required', 'min_version': minimum_version},
                                 headers={'Cache-Control': 'no-store'})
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
    if get_setting('license_service_status') == '2':
        return web.json_response({'status': 'disabled', 'service_status': 2},
                                 headers={'Cache-Control': 'no-store'})
    return web.json_response({'status': 'ok', 'service_status': 1},
                             headers={'Cache-Control': 'no-store'})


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
    await message.answer(screen('СБРОС ПРИВЯЗКИ', 'Привязка сброшена. Следующий успешный вход зарегистрирует новое устройство.' if result.rowcount else 'Ключ не найден.'), parse_mode='HTML')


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
    await message.answer(screen('УДАЛЕНИЕ КЛЮЧА', 'Ключ аннулирован.' if count else 'Ключ не найден.'), parse_mode='HTML')


@dp.message(Command('genkey'))
async def genkey(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or '').split(maxsplit=1)
    if len(parts) != 2 or not parts[1].strip().isdigit():
        await message.answer('Использование: /genkey TELEGRAM_USER_ID')
        return
    user_id = int(parts[1].strip())
    await message.answer(screen('НОВЫЙ КЛЮЧ', f'Telegram ID: <code>{user_id}</code>\n\n<code>{issue_key(user_id)}</code>'), parse_mode='HTML')


async def main():
    if not TOKEN:
        raise RuntimeError('Укажите BOT_TOKEN в переменной окружения.')
    with connect():
        pass
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(message)s')
    logging.info('SQLite database path: %s', DB_FILE)
    bot = Bot(token=TOKEN)
    app = web.Application(client_max_size=512)
    app['telegram_bot'] = bot
    app.router.add_post('/api/verify', api_verify)
    app.router.add_get('/health', api_health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host='0.0.0.0', port=PORT)
    await site.start()
    logging.info('MANSORY API started on port %d', PORT)
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == '__main__':
    # One instance per container. Keep the lock descriptor open for the entire process.
    lock = open('/tmp/mansory_holidolla.lock', 'w')
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('MANSORY HOLIDOLLA: бот уже запущен в этом контейнере.', file=sys.stderr)
        sys.exit(1)
    asyncio.run(main())
