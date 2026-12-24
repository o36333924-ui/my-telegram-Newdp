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
DASHBOARD_PORT = int(os.getenv('DASHBOARD_PORT', '8080'))
DASHBOARD_HOST = '127.0.0.1'  # Do not expose user/license data on public network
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
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        screen('СТАТИСТИКА',
               f'Веб-панель: http://127.0.0.1:{DASHBOARD_PORT}\n\n'
               'Открывайте на компьютере, где запущен бот. '
               'Если бот находится на сервере, используйте SSH-туннель.'),
        parse_mode='HTML'
    )


def dashboard_html() -> str:
    # Read-only dashboard, only on the loopback interface.
    with connect() as con:
        rows = con.execute(
            'SELECT user_id, access_key, device_hash, device_model, '
            'tg_username, tg_name, last_seen FROM users ORDER BY user_id DESC'
        ).fetchall()
    count = len(rows)
    activated = sum(1 for r in rows if r[2])
    apk_name = get_setting('apk_filename') or 'Не загружен'
    minimum_version = get_setting('license_min_version') or '6.0'
    enabled = get_setting('license_service_status') != '2'

    def safe(value):
        return html.escape(str(value or ''), quote=True)

    items = []
    for user_id, key, device_hash, device_model, username, name, last_seen in rows:
        person = ('@' + username) if username else (name or 'Без имени')
        # Avoid displaying usable license keys in a dashboard screenshot.
        masked_key = (key[:8] + '••••-' + key[-4:]) if key else '—'
        status = '<span class="tag active">Активирован</span>' if device_hash else '<span class="tag">Не активирован</span>'
        items.append(
            '<tr><td class="identity"><strong>' + safe(person) + '</strong><small>' + safe(user_id) + '</small></td>'
            '<td class="monospace">' + safe(masked_key) + '</td>'
            '<td>' + safe(device_model if device_hash else '—') + '</td>'
            '<td>' + status + '</td>'
            '<td class="date">' + safe(last_seen or '—') + '</td></tr>'
        )
    table_rows = ''.join(items) or '<tr><td colspan="5" class="empty">Пока нет пользователей</td></tr>'
    service = '<span class="on">Работает</span>' if enabled else '<span class="off">Отключён</span>'
    return f'''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30"><title>Mansory | Статистика</title>
<style>
:root{{color-scheme:dark;font-family:Inter,system-ui,-apple-system,Segoe UI,sans-serif;background:#0b0e14;color:#f5f7fb}}
*{{box-sizing:border-box}} body{{margin:0}} .layout{{max-width:1220px;margin:auto;padding:32px 22px 70px}}
header{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:32px}}
.logo{{font-weight:850;font-size:21px;letter-spacing:1px}}.logo em{{font-style:normal;color:#a78bfa}}
.sub{{font-size:13px;color:#8f98ab;margin-top:5px}} .pill{{background:#172a23;color:#7ce6af;border:1px solid #244e38;padding:7px 12px;border-radius:20px;font-size:12px}}
h1{{font-size:29px;letter-spacing:-.7px;margin:0 0 7px}}p{{color:#929aab;font-size:14px;margin:0 0 24px}}
.cards{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin-bottom:28px}}
.card,.panel{{background:#121721;border:1px solid #242b38;border-radius:14px}}.card{{padding:22px}}.card label{{display:block;font-size:12px;color:#949eaf;margin-bottom:12px}}.card b{{font-size:27px}}
.on{{color:#83e5b2}}.off{{color:#ff9292}}.card .textvalue{{font-size:20px}}
.panel{{overflow:hidden}}.paneltop{{padding:22px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
h2{{font-size:17px;margin:0}}input{{background:#0d1119;color:white;border:1px solid #303747;border-radius:9px;padding:11px 13px;width:280px;max-width:100%;outline:none}}
input:focus{{border-color:#9c85f5}}.scroll{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:13px;text-align:left}}
th{{background:#181e29;color:#929bad;font-weight:600;white-space:nowrap}}th,td{{padding:15px 20px;border-top:1px solid #252b37}}td{{color:#d5dbe6}}tbody tr:hover{{background:#181e29}}
.identity strong,.identity small{{display:block}}.identity small{{color:#8590a3;font-size:11px;margin-top:5px}}.monospace{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;white-space:nowrap}}
.tag{{display:inline-block;background:#282c37;color:#a8afbd;padding:6px 9px;border-radius:7px;white-space:nowrap;font-size:11px}}.tag.active{{background:#193329;color:#84e2aa}}.date{{white-space:nowrap;color:#a7afbf}}.empty{{text-align:center;padding:35px;color:#8f98ab}}
footer{{font-size:12px;color:#737f92;margin-top:20px}}@media(max-width:850px){{.cards{{grid-template-columns:repeat(2,1fr)}}}}@media(max-width:480px){{.cards{{grid-template-columns:1fr 1fr;gap:9px}}.card{{padding:15px}}.card b{{font-size:20px}}.layout{{padding:22px 12px}}}}
</style></head><body><main class="layout">
<header><div><div class="logo">MANSORY <em>HOLIDOLLA</em></div><div class="sub">Локальная панель администратора</div></div><span class="pill">● LOCAL</span></header>
<h1>Статистика</h1><p>Данные из SQLite-бота · автообновление каждые 30 секунд</p>
<div class="cards"><section class="card"><label>Всего пользователей</label><b>{count}</b></section>
<section class="card"><label>Активных привязок</label><b>{activated}</b></section>
<section class="card"><label>Минимальная версия</label><b>{safe(minimum_version)}</b></section>
<section class="card"><label>Лицензионный сервис</label><b class="textvalue">{service}</b></section></div>
<div class="panel"><div class="paneltop"><div><h2>Пользователи</h2><div class="sub">APK: {safe(apk_name)}</div></div>
<input id="search" type="search" placeholder="Поиск по пользователям..." aria-label="Поиск"></div>
<div class="scroll"><table id="users"><thead><tr><th>Telegram</th><th>Ключ (частично скрыт)</th><th>Устройство</th><th>Привязка</th><th>Последний вход (UTC)</th></tr></thead>
<tbody>{table_rows}</tbody></table></div></div>
<footer>Страница доступна только на компьютере с ботом. Ключи и идентификаторы устройств не раскрываются полностью.</footer>
</main><script>
const search=document.getElementById('search');search.addEventListener('input',()=>{{const q=search.value.toLocaleLowerCase();document.querySelectorAll('#users tbody tr').forEach(row=>{{row.hidden=!row.textContent.toLocaleLowerCase().includes(q)}})}});
</script></body></html>'''


async def dashboard_page(request: web.Request) -> web.Response:
    return web.Response(text=dashboard_html(), content_type='text/html', charset='utf-8', headers={
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
        'Referrer-Policy': 'no-referrer',
    })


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
    dashboard_app = web.Application()
    dashboard_app.router.add_get('/', dashboard_page)
    dashboard_runner = web.AppRunner(dashboard_app)
    try:
        await dashboard_runner.setup()
        dashboard_site = web.TCPSite(dashboard_runner, host=DASHBOARD_HOST, port=DASHBOARD_PORT)
        await dashboard_site.start()
        logging.info('Dashboard available at http://%s:%d', DASHBOARD_HOST, DASHBOARD_PORT)
        await dp.start_polling(bot)
    finally:
        await dashboard_runner.cleanup()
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
