"""
Бот-сервис: продающие карточки товаров для Wildberries и Ozon.

Как работает (этап 1, полуавтомат):
  1. Продавец заказывает карточку в боте: площадка → услуга → товар →
     характеристики → фото → пожелания → проверка → отправка.
  2. Владельцу приходят фото, заказ с кнопками и готовые промпты для нейросети:
     для текстов и для слайдов.
  3. Если данных не хватает, владелец жмёт «❓ Уточнить» и задаёт клиенту вопрос,
     клиент отвечает кнопкой «✍️ Ответить».
  4. Владелец делает карточку, жмёт «📤 Отправить результат» и пересылает её клиенту.
  5. Клиент оценивает работу: «👍 Всё отлично» (и пишет отзыв) или «✏️ Нужна правка».

Пример работы: положи рядом с bot.py файлы example_01.jpg … example_09.jpg
и example_video.mp4 — бот покажет их альбомом по кнопке «👀 Пример работы».

Переменные окружения (на Render: вкладка Environment):
  BOT_TOKEN   — токен от @BotFather (обязательно);
  ADMIN_ID    — твой Telegram ID, сюда приходят заказы (узнать: напиши боту /id);
  WEBHOOK_URL — адрес сервера. На Render его указывать не нужно, он подставится сам.
"""

import asyncio
import hashlib
import logging
import os
import sys
import time
from html import escape
from pathlib import Path

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    FSInputFile,
    InputMediaPhoto,
    InputMediaVideo,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application


# ═════════════ НАСТРОЙКИ СЕРВИСА (меняй под себя) ═════════════

BRAND = "Студия карточек"
DELIVERY_TIME = "в течение 24 часов"
PRICE = "Первые карточки делаем бесплатно в обмен на честный отзыв."

MARKETPLACES = {
    "wb": "Wildberries",
    "ozon": "Ozon",
    "both": "Wildberries и Ozon",
}

SERVICES = {
    "new": "📦 Под ключ: тексты, слайды, видео",
    "slides": "🖼 Только слайды и видео",
    "improve": "✨ Улучшить мою карточку",
    "text": "📝 Только тексты",
}
WITH_SLIDES = {"new", "slides"}  # услуги, для которых нужны фото и слайды

MAX_PHOTOS = 5

# Пример работы: файлы лежат рядом с bot.py. Если их нет, бот покажет текстовый пример.
EXAMPLES_DIR = Path(__file__).resolve().parent
EXAMPLE_CAPTION = "Пример нашей работы: карточка шапки-ушанки для Wildberries. Слайды и видео в одном стиле."

EXAMPLE = (
    "<b>Пример: термокружка для Wildberries</b>\n\n"
    "<b>Было:</b> «Кружка термос 450мл СУПЕР качество!!! Подарок»\n\n"
    "<b>Стало</b>\n"
    "<b>Название:</b> Термокружка 450 мл с крышкой из нержавеющей стали\n\n"
    "<b>Описание (начало):</b> Горячий кофе остаётся горячим до 6 часов, а холодный чай "
    "холодным до 12. Двойные стенки не нагреваются снаружи, поэтому кружку удобно держать "
    "без чехла. Герметичная крышка не протекает даже в рюкзаке…\n\n"
    "<b>Ключевые слова:</b> термокружка, термостакан, кружка для кофе с собой, "
    "термокружка с крышкой, термокружка металлическая…\n\n"
    "<b>Инфографика:</b> «Держит тепло 6 часов» · «Не протекает» · «450 мл» · «Сталь 304»"
)


# ═════════════ ПРОМПТ ДЛЯ НЕЙРОСЕТИ ═════════════
# Правила площадок сверены с их требованиями на конец 2026 года.
# Если площадка поменяет правила, обнови тексты здесь.

RULES = {
    "wb": (
        "Wildberries:\n"
        "— Название не длиннее 60 символов. Без бренда, пола, возраста и сезона, без оценочных "
        "слов («лучший», «хит», «супер»), эмодзи, слов заглавными буквами и спецсимволов "
        "вроде / * + @ № % !\n"
        "— В описании нет ссылок, доменов, артикулов, спецсимволов, чужих брендов "
        "и перечисления всех цветов линейки."
    ),
    "ozon": (
        "Ozon:\n"
        "— Название по схеме: тип товара + бренд (если есть) + модель + главная характеристика "
        "(объём, размер, материал или цвет).\n"
        "— Описание уникальное, без ссылок и контактов, без копирования текстов конкурентов."
    ),
}

TASKS = {
    "new": "Составь карточку товара с нуля.",
    "improve": (
        "Улучши существующую карточку продавца: сначала коротко перечисли её главные ошибки "
        "(до 5 пунктов), затем дай новый вариант."
    ),
    "text": "Составь только название и описание.",
    "slides": "Составь только тексты для слайдов инфографики.",
}

FORMAT_TITLE_DESC = (
    "1. Название.\n"
    "2. Описание: 1000–2000 символов (если у категории в кабинете другой лимит, подстройся "
    "под него), короткие абзацы, сначала выгоды для покупателя, потом характеристики, "
    "ключевые слова встрой естественно."
)
FORMAT_FULL = FORMAT_TITLE_DESC + (
    "\n3. Ключевые слова: 15–20 запросов, по которым покупатели ищут такой товар, через запятую.\n"
    "4. Тексты для 9 слайдов инфографики: заголовок до 3 слов и подпись до 12 слов.\n"
    "5. Характеристики для заполнения: «параметр — значение»."
)
FORMAT_SLIDES = (
    "Тексты для 9 слайдов: на каждый заголовок до 3 слов и подпись до 12 слов. "
    "Слайд 1 — обложка: название товара и 3 главных преимущества через «|». "
    "Слайды 2–7 — по одному преимуществу или детали. Слайд 8 — размер или как выбрать. "
    "Слайд 9 — характеристики списком «параметр — значение»."
)


def build_prompt(data: dict) -> str:
    mp = data.get("marketplace", "wb")
    service = data.get("service", "new")
    rules = "\n\n".join(RULES[key] for key in (["wb", "ozon"] if mp == "both" else [mp]))
    answer_format = {"text": FORMAT_TITLE_DESC, "slides": FORMAT_SLIDES}.get(service, FORMAT_FULL)
    if mp == "both" and service != "slides":
        answer_format += "\nНазвание и описание дай отдельно для Wildberries и для Ozon."
    details_label = "Текущая карточка" if service == "improve" else "Характеристики и преимущества"
    photos_line = "\nФото товара прикладываю." if data.get("photos") else ""
    return (
        f"Ты опытный копирайтер и SEO-специалист по карточкам товаров на {MARKETPLACES[mp]}.\n\n"
        f"Задача: {TASKS[service]}\n\n"
        f"Данные от продавца:\n"
        f"Товар: {data.get('product', '')}\n"
        f"{details_label}: {data.get('details', '')}\n"
        f"Пожелания: {data.get('wishes') or 'нет'}"
        f"{photos_line}\n\n"
        f"Правила площадки:\n{rules}\n\n"
        f"Формат ответа:\n{answer_format}\n\n"
        "Не выдумывай характеристики, которых нет в данных: если чего-то не хватает, в конце "
        "напиши «Уточнить у продавца: …». Пиши по-русски, без эмодзи и без разметки Markdown."
    )


def build_slides_prompt(data: dict) -> str:
    """Второй промпт: слайды и видео в фирменном стиле. Отправляется в том же чате после текстов."""
    mp = MARKETPLACES[data.get("marketplace", "wb")]
    return (
        f"Теперь сделай слайды для карточки на {mp} по фото, которые я приложил, и по текстам выше.\n\n"
        "Формат: 10 слайдов 1200×1600 (3:4) в JPG и видео 8 секунд 900×1200 в MP4, "
        "где кадры с товаром сменяют друг друга сдвигом.\n\n"
        "Структура:\n"
        "1 — обложка: крупное название, 3 преимущества через «|», товар по центру, плашка с размером или главной цифрой.\n"
        "2–6 — по одному преимуществу: заголовок до 3 слов, подпись до 12 слов, товар или крупный план материала.\n"
        "7 — детали: фото товара с подписями-выносками.\n"
        "8 — размер или как выбрать: схема и шаги.\n"
        "9 — кому подойдёт: 3 иконки с подписями.\n"
        "10 — характеристики таблицей.\n\n"
        "Стиль: чередуй светлые и тёмные фоны, один акцентный цвет под товар, жирный шрифт без засечек "
        "в заголовках, мягкая тень под товаром. Убери с фото лишнее: остатки фона, руки, бирки, номера. "
        "Не добавляй людей и факты, которых нет в данных."
    )


# ═════════════ ТЕХНИЧЕСКИЕ НАСТРОЙКИ (обычно не трогаем) ═════════════

def read_admin_id() -> int:
    raw = os.getenv("ADMIN_ID", "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else 0


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = read_admin_id()

# Render сам кладёт адрес сервиса в RENDER_EXTERNAL_URL.
BASE_URL = (os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
WEBHOOK_PATH = "/webhook"
# Секрет, по которому бот узнаёт, что запрос пришёл именно от Telegram.
WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:32]

# Тексты кнопок. Обработчики ниже сравнивают с ними сообщения пользователя.
BTN_ORDER = "🛒 Заказать карточку"
BTN_EXAMPLE = "👀 Пример работы"
BTN_HOW = "❓ Как это работает"
BTN_ASK = "💬 Задать вопрос"
BTN_CANCEL = "❌ Отмена"
BTN_SKIP = "⏭ Пропустить"
BTN_NEXT = "➡️ Дальше"
BTN_FINISH = "✅ Завершить отправку"


# ═════════════ КЛАВИАТУРЫ ═════════════

def reply_kb(*rows: list[str]) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in rows],
        resize_keyboard=True,
    )


def main_menu() -> ReplyKeyboardMarkup:
    return reply_kb([BTN_ORDER], [BTN_EXAMPLE, BTN_HOW], [BTN_ASK])


def cancel_kb() -> ReplyKeyboardMarkup:
    return reply_kb([BTN_CANCEL])


def skip_kb() -> ReplyKeyboardMarkup:
    return reply_kb([BTN_SKIP], [BTN_CANCEL])


def photos_kb() -> ReplyKeyboardMarkup:
    return reply_kb([BTN_NEXT], [BTN_CANCEL])


def deliver_kb() -> ReplyKeyboardMarkup:
    return reply_kb([BTN_FINISH], [BTN_CANCEL])


def inline_kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows]
    )


def marketplaces_kb() -> InlineKeyboardMarkup:
    return inline_kb(*[[(name, f"mp:{key}")] for key, name in MARKETPLACES.items()])


def services_kb() -> InlineKeyboardMarkup:
    return inline_kb(*[[(title, f"svc:{key}")] for key, title in SERVICES.items()])


def confirm_kb() -> InlineKeyboardMarkup:
    return inline_kb(
        [("✅ Отправить заказ", "order:send")],
        [("✏️ Заново", "order:restart"), ("❌ Отмена", "order:cancel")],
    )


def admin_order_kb(user_id: int, number: str, taken: bool = False) -> InlineKeyboardMarkup:
    work_rows = [
        [("❓ Уточнить у клиента", f"adm:ask:{user_id}:{number}")],
        [("📤 Отправить результат", f"adm:result:{user_id}:{number}")],
    ]
    if taken:
        return inline_kb(*work_rows)
    return inline_kb(
        [("✅ Беру", f"adm:take:{user_id}:{number}"), ("❌ Отказ", f"adm:reject:{user_id}:{number}")],
        *work_rows,
    )


def answer_kb(number: str) -> InlineKeyboardMarkup:
    return inline_kb([("✍️ Ответить", f"ans:{number}")])


def admin_reply_kb(user_id: int) -> InlineKeyboardMarkup:
    return inline_kb([("↩️ Ответить", f"adm:reply:{user_id}:-")])


def feedback_kb(number: str) -> InlineKeyboardMarkup:
    return inline_kb([("👍 Всё отлично", f"fb:ok:{number}"), ("✏️ Нужна правка", f"fb:fix:{number}")])


# ═════════════ СОСТОЯНИЯ (шаги диалогов) ═════════════

class Order(StatesGroup):
    marketplace = State()
    service = State()
    product = State()
    details = State()
    photos = State()
    wishes = State()
    confirm = State()


class Feedback(StatesGroup):
    review = State()
    fix = State()


class Question(StatesGroup):
    text = State()


class Answer(StatesGroup):  # клиент отвечает на уточняющий вопрос
    text = State()


class Deliver(StatesGroup):  # владелец пересылает клиенту результат, ответ или вопрос
    collect = State()


# Что и с каким заголовком пересылает владелец клиенту.
DELIVER_MODES = {
    "result": ("результат по заказу №{n}", "🎉 Ваша карточка по заказу №{n} готова:", "📤 Результат отправлен"),
    "reply": ("ответ на вопрос", "💬 Ответ на ваш вопрос:", "💬 Ответ отправлен"),
    "ask": ("вопрос клиенту по заказу №{n}", "❓ Вопрос по вашему заказу №{n}:", "❓ Вопрос отправлен"),
}

# file_id альбома-примера: после первой отправки Telegram хранит файлы у себя.
EXAMPLE_CACHE: list[tuple[str, str]] = []


# Чтобы части длинного результата доходили клиенту по порядку.
DELIVER_LOCK = asyncio.Lock()


# ═════════════ ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ═════════════

def order_text(data: dict) -> str:
    """Текст заказа. escape() защищает от символов < > &, которые сломали бы разметку."""
    photos = data.get("photos") or []
    details_label = "Текущая карточка" if data.get("service") == "improve" else "О товаре"
    return (
        f"<b>Площадка:</b> {escape(MARKETPLACES.get(data.get('marketplace'), '—'))}\n"
        f"<b>Услуга:</b> {escape(SERVICES.get(data.get('service'), '—'))}\n"
        f"<b>Товар:</b> {escape(data.get('product', '—'))}\n"
        f"<b>{details_label}:</b> {escape(data.get('details', '—'))}\n"
        f"<b>Фото:</b> {f'{len(photos)} шт.' if photos else 'нет'}\n"
        f"<b>Пожелания:</b> {escape(data.get('wishes') or '—')}"
    )


def user_link(user) -> str:
    link = f'<a href="tg://user?id={user.id}">{escape(user.full_name)}</a>'
    if user.username:
        link += f" (@{escape(user.username)})"
    return link


def new_order_number() -> str:
    """Номер заказа из даты и времени, например 0312-171503."""
    return time.strftime("%d%m-%H%M%S")


async def notify_admin(bot: Bot, text: str, reply_markup=None) -> bool:
    if not ADMIN_ID:
        logging.warning("ADMIN_ID не задан, сообщение владельцу не отправлено")
        return False
    try:
        await bot.send_message(ADMIN_ID, text, reply_markup=reply_markup)
        return True
    except Exception:
        logging.exception("Не удалось написать владельцу (ADMIN_ID=%s)", ADMIN_ID)
        return False


async def send_order_to_admin(bot: Bot, user, number: str, data: dict) -> bool:
    if not ADMIN_ID:
        logging.warning("ADMIN_ID не задан, заказ №%s никуда не ушёл", number)
        return False
    photos = data.get("photos") or []
    try:
        if len(photos) == 1:
            await bot.send_photo(ADMIN_ID, photos[0])
        elif photos:
            await bot.send_media_group(ADMIN_ID, [InputMediaPhoto(media=p) for p in photos])
        await bot.send_message(
            ADMIN_ID,
            f"🆕 <b>Заказ №{number}</b>\nОт: {user_link(user)}\n\n{order_text(data)}",
            reply_markup=admin_order_kb(user.id, number),
        )
        hint = " и приложи фото выше" if photos else ""
        await bot.send_message(
            ADMIN_ID,
            f"🤖 <b>Промпт 1: тексты.</b> Скопируй в новый чат с нейросетью{hint}:\n\n"
            f"<pre>{escape(build_prompt(data))}</pre>",
        )
        if data.get("service") in WITH_SLIDES:
            await bot.send_message(
                ADMIN_ID,
                "🖼 <b>Промпт 2: слайды и видео.</b> Отправь в тот же чат, когда тексты будут готовы:\n\n"
                f"<pre>{escape(build_slides_prompt(data))}</pre>",
            )
        return True
    except Exception:
        logging.exception("Не удалось отправить заказ №%s владельцу", number)
        return False


# ═════════════ ОБРАБОТЧИКИ ═════════════
# Порядок важен: сообщение попадает в первый подходящий обработчик.

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        f"Здравствуйте! Это {escape(BRAND)} 👋\n\n"
        "Делаем продающие карточки для Wildberries и Ozon: слайды с инфографикой, видео, "
        "название, описание и ключевые слова.\n\n"
        f"{escape(PRICE)}",
        reply_markup=main_menu(),
    )


@router.message(Command("id"))
async def cmd_id(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>")


@router.message(Command("cancel"))
@router.message(F.text == BTN_CANCEL)
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено. Чем ещё помочь?", reply_markup=main_menu())


def example_files() -> list[tuple[str, Path]]:
    photos = sorted(EXAMPLES_DIR.glob("example_*.jpg"))[:9]
    files = [("photo", f) for f in photos]
    video = EXAMPLES_DIR / "example_video.mp4"
    if video.exists():
        files.append(("video", video))
    return files


@router.message(F.text == BTN_EXAMPLE)
async def example(message: Message, bot: Bot):
    def media(kind, src, first):
        cls = InputMediaPhoto if kind == "photo" else InputMediaVideo
        return cls(media=src, caption=EXAMPLE_CAPTION if first else None)

    try:
        if EXAMPLE_CACHE:
            await bot.send_media_group(
                message.chat.id, [media(k, fid, i == 0) for i, (k, fid) in enumerate(EXAMPLE_CACHE)]
            )
        else:
            files = example_files()
            if not files:
                await message.answer(EXAMPLE)
                return
            await bot.send_chat_action(message.chat.id, "upload_photo")
            sent = await bot.send_media_group(
                message.chat.id, [media(k, FSInputFile(f), i == 0) for i, (k, f) in enumerate(files)]
            )
            EXAMPLE_CACHE[:] = [
                ("photo", m.photo[-1].file_id) if m.photo else ("video", m.video.file_id) for m in sent
            ]
    except Exception:
        logging.exception("Не удалось отправить альбом-пример")
        EXAMPLE_CACHE.clear()
        await message.answer(EXAMPLE)
        return
    await message.answer(f"Хотите так же для своего товара? Нажмите «{BTN_ORDER}».", reply_markup=main_menu())


@router.message(F.text == BTN_HOW)
async def how_it_works(message: Message):
    await message.answer(
        "<b>Как это работает</b>\n\n"
        f"1. Нажмите «{BTN_ORDER}» и ответьте на несколько вопросов о товаре.\n"
        "2. Мы сделаем слайды с инфографикой и видео, напишем название, описание "
        "и ключевые слова по правилам площадки. Если чего-то не хватит, уточним у вас.\n"
        f"3. Пришлём готовую карточку сюда же {escape(DELIVERY_TIME)}. Если что-то не так, поправим.\n\n"
        f"💰 {escape(PRICE)}"
    )


# ── Вопрос владельцу ──

@router.message(F.text == BTN_ASK)
async def ask_start(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Question.text)
    await message.answer("Напишите вопрос одним сообщением, ответим здесь же.", reply_markup=cancel_kb())


@router.message(Question.text, F.text)
async def ask_text(message: Message, state: FSMContext, bot: Bot):
    text = message.text.strip()
    if len(text) > 1000:
        await message.answer("Слишком длинно: уложитесь, пожалуйста, в 1000 символов.")
        return
    await state.clear()
    sent = await notify_admin(
        bot,
        f"💬 <b>Вопрос</b>\nОт: {user_link(message.from_user)}\n\n{escape(text)}",
        reply_markup=admin_reply_kb(message.from_user.id),
    )
    await message.answer(
        "Вопрос отправлен! Ответим в этом чате." if sent else "Не получилось отправить вопрос, попробуйте позже.",
        reply_markup=main_menu(),
    )


# ── Заказ ──

@router.message(F.text == BTN_ORDER)
async def order_start(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Order.marketplace)
    await message.answer("Оформляем заказ. Прервать можно кнопкой «Отмена».", reply_markup=cancel_kb())
    await message.answer("Для какой площадки карточка?", reply_markup=marketplaces_kb())


@router.callback_query(Order.marketplace, F.data.startswith("mp:"))
async def order_marketplace(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":", 1)[1]
    if key not in MARKETPLACES:
        await callback.answer("Такой площадки нет", show_alert=True)
        return
    await state.update_data(marketplace=key)
    await state.set_state(Order.service)
    await callback.message.edit_text(f"Площадка: <b>{escape(MARKETPLACES[key])}</b>")
    await callback.message.answer("Что нужно сделать?", reply_markup=services_kb())
    await callback.answer()


@router.callback_query(Order.service, F.data.startswith("svc:"))
async def order_service(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":", 1)[1]
    if key not in SERVICES:
        await callback.answer("Такой услуги нет", show_alert=True)
        return
    await state.update_data(service=key)
    await state.set_state(Order.product)
    await callback.message.edit_text(f"Услуга: <b>{escape(SERVICES[key])}</b>")
    await callback.message.answer(
        "Что за товар? Напишите название, например: «Термокружка 450 мл, нержавеющая сталь».",
        reply_markup=cancel_kb(),
    )
    await callback.answer()


@router.message(Order.product, F.text)
async def order_product(message: Message, state: FSMContext):
    product = message.text.strip()
    if product.startswith("/") or not 2 <= len(product) <= 150:
        await message.answer("Напишите название товара: от 2 до 150 символов.")
        return
    await state.update_data(product=product)
    await state.set_state(Order.details)
    data = await state.get_data()
    if data.get("service") == "improve":
        text = "Вставьте текущее название и описание карточки, а если есть, то и ссылку на неё."
    else:
        text = (
            "Расскажите о товаре: материал, размеры, цвет, комплектация, для кого он "
            "и чем лучше аналогов. Можно списком."
        )
    await message.answer(text, reply_markup=cancel_kb())


@router.message(Order.details, F.text)
async def order_details(message: Message, state: FSMContext):
    details = message.text.strip()
    if not 10 <= len(details) <= 1500:
        await message.answer("Нужно от 10 до 1500 символов. Попробуйте ещё раз.")
        return
    await state.update_data(details=details, photos=[], last_group=None, warned=False)
    await state.set_state(Order.photos)
    data = await state.get_data()
    if data.get("service") in WITH_SLIDES:
        text = (f"Пришлите 3–{MAX_PHOTOS} фото товара с разных сторон: из них сделаем слайды. "
                f"Лучше на светлом однотонном фоне. Когда закончите, нажмите «{BTN_NEXT}».")
    else:
        text = (f"Пришлите до {MAX_PHOTOS} фото товара. Когда закончите или если фото нет, "
                f"нажмите «{BTN_NEXT}».")
    await message.answer(text, reply_markup=photos_kb())


@router.message(Order.photos, F.photo)
async def order_photo(message: Message, state: FSMContext):
    # Сначала читаем и сохраняем данные без пауз, чтобы фото из альбома не потерялись.
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    group = message.media_group_id
    first_in_album = group is None or group != data.get("last_group")
    if len(photos) < MAX_PHOTOS:
        photos.append(message.photo[-1].file_id)  # последний вариант = лучшее качество
    await state.update_data(photos=photos, last_group=group)
    if first_in_album:  # на альбом отвечаем один раз, а не на каждое фото
        await message.answer(f"Фото получено 👍 Пришлите ещё или нажмите «{BTN_NEXT}».")


@router.message(Order.photos, F.text == BTN_NEXT)
async def order_photos_done(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("service") in WITH_SLIDES and not data.get("photos") and not data.get("warned"):
        await state.update_data(warned=True)
        await message.answer(
            "Для слайдов нужны фото товара. Пришлите хотя бы одно. "
            f"Если пришлёте позже, нажмите «{BTN_NEXT}» ещё раз."
        )
        return
    await state.set_state(Order.wishes)
    await message.answer(
        "Есть пожелания? Например: стиль текста, на что сделать упор, ссылки на конкурентов. "
        f"Или нажмите «{BTN_SKIP}».",
        reply_markup=skip_kb(),
    )


@router.message(Order.wishes, F.text)
async def order_wishes(message: Message, state: FSMContext):
    wishes = "" if message.text == BTN_SKIP else message.text.strip()
    if len(wishes) > 500:
        await message.answer("Слишком длинно: уложитесь, пожалуйста, в 500 символов.")
        return
    await state.update_data(wishes=wishes)
    await state.set_state(Order.confirm)
    data = await state.get_data()
    await message.answer("Почти готово! Проверьте заказ 👇", reply_markup=ReplyKeyboardRemove())
    await message.answer(order_text(data), reply_markup=confirm_kb())


@router.callback_query(Order.confirm, F.data == "order:send")
async def order_send(callback: CallbackQuery, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    number = new_order_number()
    if await send_order_to_admin(bot, callback.from_user, number, data):
        await callback.message.edit_text(order_text(data) + f"\n\n✅ <b>Заказ №{number} отправлен</b>")
        await callback.message.answer(
            f"Спасибо! Пришлём готовую карточку сюда же {escape(DELIVERY_TIME)}.",
            reply_markup=main_menu(),
        )
    else:
        await callback.message.edit_text(order_text(data))
        await callback.message.answer(
            f"⚠️ Не получилось передать заказ. Попробуйте ещё раз чуть позже или нажмите «{BTN_ASK}».",
            reply_markup=main_menu(),
        )
    await callback.answer()


@router.callback_query(Order.confirm, F.data == "order:restart")
async def order_restart(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_reply_markup(reply_markup=None)
    await state.clear()
    await state.set_state(Order.marketplace)
    await callback.message.answer("Заполним заново.", reply_markup=cancel_kb())
    await callback.message.answer("Для какой площадки карточка?", reply_markup=marketplaces_kb())
    await callback.answer()


@router.callback_query(F.data == "order:cancel")
async def order_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("Заказ отменён.", reply_markup=main_menu())
    await callback.answer()


# ── Кнопки владельца ──

@router.callback_query(F.data.startswith("adm:"))
async def admin_action(callback: CallbackQuery, state: FSMContext, bot: Bot):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Эта кнопка только для владельца", show_alert=True)
        return
    _, action, user_id, number = callback.data.split(":")
    client_id = int(user_id)

    if action in DELIVER_MODES:
        await state.clear()
        await state.set_state(Deliver.collect)
        await state.update_data(
            mode=action, client_id=client_id, number=number, sent=0,
            src_id=callback.message.message_id, src_html=callback.message.html_text,
        )
        what = DELIVER_MODES[action][0].format(n=number)
        await callback.message.answer(
            f"Пришли {what}: текстом или файлом, можно несколькими сообщениями. "
            f"Каждое сразу уйдёт клиенту. В конце нажми «{BTN_FINISH}».",
            reply_markup=deliver_kb(),
        )
        await callback.answer()
        return

    if action == "take":
        status, markup = "✅ В работе", admin_order_kb(client_id, number, taken=True)
        client_text = f"Взяли заказ №{number} в работу 🔧 Пришлём карточку {escape(DELIVERY_TIME)}."
    else:
        status, markup = "❌ Отклонён", None
        client_text = (
            f"К сожалению, не сможем взяться за заказ №{number}. "
            f"Если есть вопросы, нажмите «{BTN_ASK}»."
        )
    await callback.message.edit_text(callback.message.html_text + f"\n\n<b>{status}</b>", reply_markup=markup)
    try:
        await bot.send_message(client_id, client_text)
    except Exception:
        logging.exception("Не удалось уведомить клиента %s", client_id)
        await callback.answer("Клиента уведомить не удалось: возможно, он заблокировал бота", show_alert=True)
        return
    await callback.answer("Клиент уведомлён")


@router.message(Deliver.collect, F.text == BTN_FINISH)
async def deliver_finish(message: Message, state: FSMContext, bot: Bot):
    async with DELIVER_LOCK:
        data = await state.get_data()
        if not data.get("sent"):
            await message.answer("Сначала пришли результат: текст или файл.")
            return
        await state.clear()

    mode, client_id, number = data["mode"], data["client_id"], data["number"]
    status = DELIVER_MODES[mode][2]
    if mode == "reply":
        src_markup = admin_reply_kb(client_id)
    else:
        # Если заказ ещё не взяли в работу, кнопки «Беру/Отказ» оставляем.
        taken = mode == "result" or "В работе" in (data.get("src_html") or "")
        src_markup = admin_order_kb(client_id, number, taken=taken)
        follow_up = {
            "result": ("Как вам результат?", feedback_kb(number)),
            "ask": ("Нажмите «✍️ Ответить», чтобы ответить на вопрос.", answer_kb(number)),
        }[mode]
        try:
            await bot.send_message(client_id, follow_up[0], reply_markup=follow_up[1])
        except Exception:
            logging.exception("Не удалось отправить кнопки клиенту %s", client_id)

    # Отмечаем исходное сообщение (заказ или вопрос), чтобы было видно, что уже сделано.
    src_html = data.get("src_html") or ""
    if src_html and status not in src_html:
        try:
            await bot.edit_message_text(
                text=src_html + f"\n\n<b>{status}</b>",
                chat_id=message.chat.id,
                message_id=data["src_id"],
                reply_markup=src_markup,
            )
        except Exception:
            logging.exception("Не удалось отметить исходное сообщение")
    await message.answer("Готово ✅ Клиент всё получил.", reply_markup=main_menu())


@router.message(Deliver.collect)
async def deliver_part(message: Message, state: FSMContext, bot: Bot):
    async with DELIVER_LOCK:
        data = await state.get_data()
        if not data:  # отправку уже завершили
            return
        client_id = data["client_id"]
        try:
            if not data.get("sent"):
                await bot.send_message(client_id, DELIVER_MODES[data["mode"]][1].format(n=data["number"]))
            await bot.copy_message(chat_id=client_id, from_chat_id=message.chat.id, message_id=message.message_id)
        except Exception:
            logging.exception("Не удалось переслать клиенту %s", client_id)
            await message.answer("Не получилось отправить клиенту: возможно, он заблокировал бота.")
            return
        await state.update_data(sent=data.get("sent", 0) + 1)
    await message.answer(f"Ушло клиенту ✅ Пришли ещё или нажми «{BTN_FINISH}».")


# ── Ответ клиента на уточняющий вопрос ──

@router.callback_query(F.data.startswith("ans:"))
async def answer_start(callback: CallbackQuery, state: FSMContext):
    number = callback.data.split(":", 1)[1][:20]
    await callback.message.edit_reply_markup(reply_markup=None)
    await state.clear()
    await state.update_data(number=number)
    await state.set_state(Answer.text)
    await callback.message.answer("Напишите ответ одним сообщением.", reply_markup=cancel_kb())
    await callback.answer()


@router.message(Answer.text, F.text)
async def answer_text(message: Message, state: FSMContext, bot: Bot):
    text = message.text.strip()
    if len(text) > 1500:
        await message.answer("Слишком длинно: уложитесь, пожалуйста, в 1500 символов.")
        return
    data = await state.get_data()
    await state.clear()
    number = data.get("number", "?")
    sent = await notify_admin(
        bot,
        f"✍️ <b>Ответ по заказу №{escape(number)}</b>\nОт: {user_link(message.from_user)}\n\n{escape(text)}",
        reply_markup=admin_order_kb(message.from_user.id, number, taken=True),
    )
    await message.answer(
        "Спасибо, передали ответ исполнителю!" if sent
        else f"Не получилось передать ответ. Попробуйте позже или нажмите «{BTN_ASK}».",
        reply_markup=main_menu(),
    )


# ── Отзыв и правки от клиента ──

@router.callback_query(F.data.startswith("fb:"))
async def feedback_choice(callback: CallbackQuery, state: FSMContext):
    _, kind, number = callback.data.split(":", 2)
    await callback.message.edit_reply_markup(reply_markup=None)
    await state.clear()
    await state.update_data(number=number[:20])
    if kind == "ok":
        await state.set_state(Feedback.review)
        await callback.message.answer(
            "Спасибо! 🙌 Напишите пару слов о результате: ваш отзыв очень поможет. "
            f"Или нажмите «{BTN_SKIP}».",
            reply_markup=skip_kb(),
        )
    else:
        await state.set_state(Feedback.fix)
        await callback.message.answer(
            "Напишите, что поправить, и мы пришлём исправленный вариант.", reply_markup=cancel_kb()
        )
    await callback.answer()


@router.message(Feedback.review, F.text)
async def feedback_review(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    number = escape(data.get("number", "?"))
    who = user_link(message.from_user)
    if message.text == BTN_SKIP:
        await notify_admin(bot, f"👍 {who} принял заказ №{number} без отзыва.")
        await message.answer("Спасибо, что выбрали нас! Будем рады новым заказам.", reply_markup=main_menu())
        return
    await notify_admin(bot, f"⭐ <b>Отзыв по заказу №{number}</b>\nОт: {who}\n\n{escape(message.text[:1000])}")
    await message.answer("Спасибо за отзыв! 💛", reply_markup=main_menu())


@router.message(Feedback.fix, F.text)
async def feedback_fix(message: Message, state: FSMContext, bot: Bot):
    text = message.text.strip()
    if len(text) > 1000:
        await message.answer("Слишком длинно: уложитесь, пожалуйста, в 1000 символов.")
        return
    data = await state.get_data()
    await state.clear()
    number = data.get("number", "?")
    sent = await notify_admin(
        bot,
        f"✏️ <b>Правка по заказу №{escape(number)}</b>\nОт: {user_link(message.from_user)}\n\n{escape(text)}",
        reply_markup=admin_order_kb(message.from_user.id, number, taken=True),
    )
    await message.answer(
        "Передали исполнителю, пришлём исправленный вариант." if sent
        else f"Не получилось передать правку. Попробуйте позже или нажмите «{BTN_ASK}».",
        reply_markup=main_menu(),
    )


# ── Всё остальное ──

@router.message(Order.photos)
async def need_photo(message: Message):
    await message.answer(f"Пришлите фото (не файлом) или нажмите «{BTN_NEXT}».")


@router.message(StateFilter(Order.product, Order.details, Order.wishes, Question.text, Feedback.review, Feedback.fix,
                            Answer.text))
async def need_text(message: Message):
    await message.answer("Ответьте, пожалуйста, текстом 🙂 Или нажмите «Отмена».")


@router.message(StateFilter(Order.marketplace, Order.service, Order.confirm))
async def need_button(message: Message):
    await message.answer("Выберите вариант кнопкой в сообщении выше 👆 Или нажмите «Отмена».")


@router.message()
async def unknown(message: Message):
    await message.answer("Не совсем понял 🙂 Воспользуйтесь меню ниже.", reply_markup=main_menu())


@router.callback_query()
async def stale_button(callback: CallbackQuery):
    await callback.answer(f"Эта кнопка устарела. Нажмите «{BTN_ORDER}».", show_alert=True)


# ═════════════ ЗАПУСК ═════════════

COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="cancel", description="Отменить текущее действие"),
]


async def on_startup_webhook(bot: Bot):
    await bot.set_my_commands(COMMANDS)
    await bot.set_webhook(f"{BASE_URL}{WEBHOOK_PATH}", secret_token=WEBHOOK_SECRET)
    logging.info("Вебхук установлен: %s%s", BASE_URL, WEBHOOK_PATH)


async def health(_request: web.Request) -> web.Response:
    return web.Response(text="OK")


def run_webhook(bot: Bot, dp: Dispatcher):
    """Режим для сервера: Telegram сам присылает сообщения на наш адрес."""
    dp.startup.register(on_startup_webhook)
    app = web.Application()
    app.router.add_get("/", health)
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=WEBHOOK_SECRET).register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)
    web.run_app(app, host="0.0.0.0", port=PORT)


async def run_polling(bot: Bot, dp: Dispatcher):
    """Режим для своего компьютера: бот сам спрашивает у Telegram новые сообщения."""
    await bot.set_my_commands(COMMANDS)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    if not BOT_TOKEN:
        sys.exit("Не задан BOT_TOKEN: добавь токен от @BotFather в переменные окружения.")
    if not ADMIN_ID:
        logging.warning("ADMIN_ID не задан: заказы не будут приходить. Напиши боту /id и добавь ADMIN_ID.")

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    if BASE_URL:
        run_webhook(bot, dp)
    else:
        asyncio.run(run_polling(bot, dp))


if __name__ == "__main__":
    main()
