import asyncio
import os
import re


import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from config import ADMIN_IDS, BOT_TOKEN, CAFE_NAME, DB_PATH, PHOTOS_DIR

try:
    from config import CAFE_ADDRESS
except ImportError:
    CAFE_ADDRESS = "АДРЕС_КАФЕ_ПОКА_НЕ_ВПИСАН"

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

def check_phone(phone: str) -> bool:
    # убираем пробелы, скобки и дефисы: +7 (999) 123-45-67 -> +79991234567
    cleaned = re.sub(r"[\s\-\(\)]", "", phone)
    # только + и цифры, ровно 11 цифр, начинается с 7 или 8
    return bool(re.fullmatch(r"\+?[78]\d{10}", cleaned))

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📖 Меню"), KeyboardButton(text="🛒 Корзина")]
    ],
    resize_keyboard=True,
)


class Order(StatesGroup):
    waiting_name = State()
    waiting_phone = State()
    waiting_delivery = State()


# ---------- работа с базой ----------

async def ensure_schema():
    # добавляем колонку стоп-листа, если её ещё нет
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute("ALTER TABLE menu ADD COLUMN available INTEGER DEFAULT 1")
            await db.commit()
        except aiosqlite.OperationalError:
            pass  # колонка уже существует


async def get_categories():
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT DISTINCT category FROM menu WHERE IFNULL(available, 1) = 1"
        )
        rows = await cursor.fetchall()
    return [r[0] for r in rows]


async def get_items(category: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, name, description, price, photo FROM menu "
            "WHERE category = ? AND IFNULL(available, 1) = 1",
            (category,),
        )
        rows = await cursor.fetchall()
    return rows


# ---------- меню ----------

async def show_menu(message: Message):
    cats = await get_categories()
    if not cats:
        await message.answer("Меню обновляется, загляните чуть позже 📖")
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=c, callback_data=f"cat:{i}")]
            for i, c in enumerate(cats)
        ]
    )
    await message.answer(f"Меню «{CAFE_NAME}» 📖\nВыберите категорию:", reply_markup=kb)


@dp.callback_query(F.data.startswith("cat:"))
async def show_category(call: CallbackQuery):
    cats = await get_categories()
    idx = int(call.data.split(":")[1])
    if idx >= len(cats):
        await call.answer()
        return
    category = cats[idx]
    items = await get_items(category)
    if not items:
        await call.message.answer("В этой категории пока ничего нет.")
        await call.answer()
        return

    text = f"<b>{category}</b>\n\n" + "\n\n".join(
        f"<b>{name}</b> — {price} ₽\n<i>{desc}</i>" for _, name, desc, price, _ in items
    )
    rows = [
        [InlineKeyboardButton(text=f"＋ {name} — {price} ₽", callback_data=f"add:{item_id}")]
        for item_id, name, _, price, _ in items
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад к категориям", callback_data="menu")])
    await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await call.answer()

# ---------- корзина ----------

def cart_text(cart: dict, items: dict) -> str:
    lines, total = [], 0
    for item_id, qty in cart.items():
        name, price = items[item_id]
        lines.append(f"• {name} × {qty} = {price * qty} ₽")
        total += price * qty
    return "\n".join(lines), total


async def show_cart(message: Message, state: FSMContext):
    data = await state.get_data()
    cart: dict = data.get("cart", {})
    if not cart:
        await message.answer("Корзина пуста. Загляните в меню 📖")
        return
    item_ids = list(cart.keys())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            f"SELECT id, name, price FROM menu WHERE id IN ({','.join('?' * len(item_ids))})",
            item_ids,
        )
        rows = await cursor.fetchall()
    items = {r[0]: (r[1], r[2]) for r in rows}
    lines, total = cart_text(cart, items)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Оформить заказ", callback_data="checkout")],
            [InlineKeyboardButton(text="🗑 Очистить корзину", callback_data="clear")],
        ]
    )
    await message.answer(f"🛒 <b>Ваш заказ:</b>\n{lines}\n\n<b>Итого: {total} ₽</b>", reply_markup=kb)


@dp.callback_query(F.data == "add")
async def noop(call: CallbackQuery):
    await call.answer()


@dp.callback_query(F.data.startswith("add:"))
async def add_item(call: CallbackQuery, state: FSMContext):
    item_id = int(call.data.split(":")[1])
    data = await state.get_data()
    cart: dict = data.get("cart", {})
    cart[item_id] = cart.get(item_id, 0) + 1
    await state.update_data(cart=cart)
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT name, price FROM menu WHERE id = ?", (item_id,))
        row = await cursor.fetchone()
    if row is None:  # блюдо могло уйти в стоп-лист после отрисовки меню
        await call.answer("Этого блюда уже нет в наличии", show_alert=True)
        return
    name, price = row
    await call.answer(f"{name} добавлен в корзину ✓ ({price} ₽)", show_alert=False)


@dp.callback_query(F.data == "clear")
async def clear_cart(call: CallbackQuery, state: FSMContext):
    await state.update_data(cart={})
    await call.message.answer("Корзина очищена 🗑")
    await call.answer()


@dp.callback_query(F.data == "menu")
async def back_to_menu(call: CallbackQuery):
    cats = await get_categories()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=c, callback_data=f"cat:{i}")]
            for i, c in enumerate(cats)
        ]
    )
    await call.message.answer("Выберите категорию:", reply_markup=kb)
    await call.answer()


# ---------- оформление заказа ----------

@dp.callback_query(F.data == "checkout")
async def checkout(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data.get("cart"):
        await call.answer("Корзина пуста!", show_alert=True)
        return
    await state.set_state(Order.waiting_name)
    await call.message.answer("Как вас зовут? (имя получателя заказа)")
    await call.answer()


@dp.message(Order.waiting_name)
async def get_name(message: Message, state: FSMContext):
    await state.update_data(user_name=message.text)
    await state.set_state(Order.waiting_phone)
    await message.answer("Приятно познакомиться! Теперь телефон для связи ☎️")


@dp.message(Order.waiting_phone)
async def get_phone(message: Message, state: FSMContext):
    if not check_phone(message.text or ""):
        await message.answer(
            "Номер введён неправильно ☎️\n"
            "Напишите свой номер, как в примере: +71234567891\n"
            "Можно с пробелами и скобками: +7 (123) 456-78-91 — я всё пойму."
        )
        return  # остаёмся здесь — ждём правильный номер
    await state.update_data(phone=message.text)
    await state.set_state(Order.waiting_delivery)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚗 Доставка (такси)", callback_data="deliv")],
            [InlineKeyboardButton(text="🏠 Самовывоз", callback_data="pickup")],
        ]
    )
    await message.answer("Как вы получите заказ?", reply_markup=kb)


@dp.callback_query(Order.waiting_delivery, F.data.in_({"deliv", "pickup"}))
async def get_delivery(call: CallbackQuery, state: FSMContext):
    if call.data == "deliv":
        await state.update_data(delivery="Доставка (такси)")
        await call.message.answer(
            "🚗 <b>Как работает доставка:</b>\n"
            "Мы не отправляем свою доставку — вы вызываете такси сами "
            "(например, через приложение такси), а заказ мы передадим водителю.\n\n"
            f"Вызовите такси по адресу: <b>{CAFE_ADDRESS}</b>"
        )
    else:
        await state.update_data(delivery="Самовывоз")
    await finish_order(call.message, state)
    await call.answer()


async def finish_order(message: Message, state: FSMContext):
    data = await state.get_data()
    cart: dict = data.get("cart", {})
    item_ids = list(cart.keys())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            f"SELECT id, name, price FROM menu WHERE id IN ({','.join('?' * len(item_ids))})",
            item_ids,
        )
        rows = await cursor.fetchall()
        items = {r[0]: (r[1], r[2]) for r in rows}
        lines, total = cart_text(cart, items)
        # для базы и админа: каждая позиция на своей строке
        items_str = "\n".join(f"{items[i][0]} x{q}" for i, q in cart.items())
        await db.execute(
            "INSERT INTO orders (user_id, user_name, phone, delivery, address, items, total) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                message.from_user.id,
                data.get("user_name", ""),
                data.get("phone", ""),
                data.get("delivery", ""),
                data.get("address", "—"),
                items_str,
                total,
            ),
        )
        await db.commit()

        cursor = await db.execute("SELECT last_insert_rowid()")
        order_id = (await cursor.fetchone())[0]

    # клиенту — без номера заказа и служебных пометок
    delivery = data.get("delivery", "")
    delivery_note = ""
    if delivery == "Доставка (такси)":
        delivery_note = (
            "\n\n🚗 Не забудьте вызвать такси по адресу: "
            f"<b>{CAFE_ADDRESS}</b>. Когда водитель приедет, мы отдадим ему заказ."
        )
    await message.answer(
        f"✅ <b>Заказ принят!</b>\n\n{lines}\n\n"
        f"Итого: <b>{total} ₽</b>\nСпособ: {delivery}"
        + (f"\nАдрес: {data.get('address')}" if data.get("address") else "")
        + delivery_note
        + "\n\nСкоро с вами свяжутся. Приятного аппетита! 🍽",
        reply_markup=MAIN_KB,
    )

    # админу — с номером заказа и позициями в столбец
    text = (
        f"🔔 <b>НОВЫЙ ЗАКАЗ №{order_id}</b>\n\n"
        f"👤 {data.get('user_name')} (ID: {message.from_user.id})\n"
        f"☎️ {data.get('phone')}\n"
        f"🚗 {delivery}"
        + (f"\n🏠 {data.get('address')}" if data.get("address") else "")
        + f"\n\n{items_str}\n<b>Итого: {total} ₽</b>"
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            pass  # админ не написал боту первым — уведомление не уйдёт

    await state.set_state(None)
    await state.update_data(cart={})


# ---------- админ ----------

def is_admin(message: Message) -> bool:
    return message.from_user.id in ADMIN_IDS


async def set_availability(message: Message, name: str, available: int):
    if not name:
        await message.answer(
            "Напишите так: /стоп Стейк — или /стоп Стейк (250)\n"
            "Можно часть названия, например «Стейк» — уберутся оба размера."
        )
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT id, name FROM menu WHERE name LIKE ?", (f"%{name}%",))
        rows = await cursor.fetchall()
        if not rows:
            await message.answer(f"Не нашла блюдо «{name}». Попробуйте часть названия, как в меню.")
            return
        ids = [r[0] for r in rows]
        await db.execute(
            f"UPDATE menu SET available = ? WHERE id IN ({','.join('?' * len(ids))})",
            [available, *ids],
        )
        await db.commit()
    verb = "убрала из меню (стоп-лист)" if available == 0 else "вернула в меню"
    await message.answer(
        f"Готово, {verb}:\n" + "\n".join(f"• {r[1]}" for r in rows)
    )


@dp.message(Command("stop"))
async def stop_cmd(message: Message, command: CommandObject):
    if not is_admin(message):
        return
    await set_availability(message, (command.args or "").strip(), 0)


@dp.message(F.text.startswith("/стоп"))
async def stop_cmd_ru(message: Message):
    if not is_admin(message):
        return
    parts = message.text.split(maxsplit=1)
    await set_availability(message, parts[1].strip() if len(parts) > 1 else "", 0)


@dp.message(Command("return"))
async def return_cmd(message: Message, command: CommandObject):
    if not is_admin(message):
        return
    await set_availability(message, (command.args or "").strip(), 1)


@dp.message(F.text.startswith("/вернуть"))
async def return_cmd_ru(message: Message):
    if not is_admin(message):
        return
    parts = message.text.split(maxsplit=1)
    await set_availability(message, parts[1].strip() if len(parts) > 1 else "", 1)


@dp.message(Command("id"))
async def id_cmd(message: Message):
    await message.answer(f"Ваш ID: <code>{message.from_user.id}</code>")


PAGE_SIZE = 10  # сколько заказов показывать за один раз


async def send_orders_page(message: Message, state: FSMContext):
    data = await state.get_data()
    offset = data.get("orders_offset", 0)
    async with aiosqlite.connect(DB_PATH) as db:
        # берём на 1 заказ больше, чтобы понять, есть ли ещё страница впереди
        cursor = await db.execute(
            "SELECT id, user_name, phone, delivery, address, items, total, status, created "
            "FROM orders ORDER BY id DESC LIMIT ? OFFSET ?",
            (PAGE_SIZE + 1, offset),
        )
        rows = await cursor.fetchall()
    has_more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    if not rows:
        await message.answer("Заказов пока нет.")
        return
    text = "\n\n".join(
        f"№{r[0]} | {r[8]}\n{r[1]}, {r[2]}\n{r[3]}"
        + (f", {r[4]}" if r[4] and r[4] != "—" else "")
        + f"\n{r[5]}\n{r[6]} ₽ | {r[7]}"
        for r in rows
    )
    kb = None
    if has_more:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="👇 Показать ещё", callback_data="orders_more")]]
        )
    await message.answer(f"📋 <b>Заказы {offset + 1}–{offset + len(rows)}:</b>\n\n{text}", reply_markup=kb)


@dp.message(Command("orders"))
async def list_orders(message: Message, state: FSMContext):
    if not is_admin(message):
        await message.answer("Эта команда только для админов 🙂")
        return
    await state.update_data(orders_offset=0)
    await send_orders_page(message, state)


@dp.callback_query(F.data == "orders_more")
async def orders_more(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    offset = data.get("orders_offset", 0) + PAGE_SIZE
    await state.update_data(orders_offset=offset)
    await send_orders_page(call.message, state)
    await call.answer()

# ---------- управление меню (CRUD, только для админа) ----------

@dp.message(F.text.startswith("/добавить"))
async def add_menu_item(message: Message):
    if not is_admin(message):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    arg = parts[0].split(maxsplit=1)
    parts[0] = arg[1].strip() if len(arg) > 1 else ""
    if not all(parts[:3]):
        await message.answer(
            "Формат: /добавить Название | Категория | Цена | Описание\n"
            "Пример: /добавить Чуду с мясом | Даргинские чуду | 250 | С сочной говядиной"
        )
        return
    name, category, price_text = parts[0], parts[1], parts[2]
    description = parts[3] if len(parts) > 3 else ""
    if not price_text.isdigit():
        await message.answer("Цена должна быть числом. Например: 250")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO menu (name, description, price, category) VALUES (?, ?, ?, ?)",
            (name, description, int(price_text), category),
        )
        await db.commit()
        item_id = (await (await db.execute("SELECT last_insert_id()")).fetchone())[0]
    await message.answer(f"Добавила: {name} — {price_text} ₽ (категория «{category}», номер {item_id})")


@dp.message(F.text.startswith("/позиции"))
async def list_menu_items(message: Message):
    if not is_admin(message):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, name, price, category, IFNULL(available, 1) FROM menu ORDER BY category, id"
        )
        rows = await cursor.fetchall()
    if not rows:
        await message.answer("В базе пока нет позиций.")
        return
    text = "\n".join(
        f"№{r[0]} | {r[3]} | {r[1]} — {r[2]} ₽" + (" 🚫 стоп" if not r[4] else "")
        for r in rows
    )
    await message.answer(f"📖 Все позиции меню:\n\n{text}\n\nЧтобы изменить: /изменить номер поле значение")


@dp.message(F.text.startswith("/изменить"))
async def edit_menu_item(message: Message):
    if not is_admin(message):
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) < 4 or not parts[1].isdigit():
        await message.answer(
            "Формат: /изменить номер_блюда поле новое_значение\n"
            "Поля: название, цена, описание, категория\n"
            "Пример: /изменить 5 цена 300"
        )
        return
    item_id, field, value = int(parts[1]), parts[2].lower(), parts[3].strip()
    columns = {"название": "name", "цена": "price", "описание": "description", "категория": "category"}
    if field not in columns:
        await message.answer("Не знаю такого поля. Можно: название, цена, описание, категория")
        return
    if field == "цена" and not value.isdigit():
        await message.answer("Цена должна быть числом. Например: /изменить 5 цена 300")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT id FROM menu WHERE id = ?", (item_id,))
        if await cursor.fetchone() is None:
            await message.answer(f"Блюда с номером {item_id} нет. Номера смотрятся командой /позиции")
            return
        await db.execute(f"UPDATE menu SET {columns[field]} = ? WHERE id = ?", (value, item_id))
        await db.commit()
    await message.answer(f"Готово! Блюдо №{item_id}: поле «{field}» теперь «{value}»")


# ---------- старт ----------

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        f"👋 Здравствуйте! Это бот кафе «{CAFE_NAME}».\n"
        "Посмотрите меню, соберите заказ в корзину — и я всё оформлю!",
        reply_markup=MAIN_KB,
    )


@dp.message(Command("menu"))
@dp.message(F.text == "📖 Меню")
async def menu_handler(message: Message, state: FSMContext):
    await state.set_state(None)
    await show_menu(message)


@dp.message(F.text == "🛒 Корзина")
async def cart_handler(message: Message, state: FSMContext):
    await show_cart(message, state)


async def main():
    await ensure_schema()
    print("Бот запущен! Чтобы выключить — Ctrl+C")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
