#!/usr/bin/env python3
"""
🤖 ReminderBot — Telegram-бот для напоминаний
Функционал: задачи, встречи, дни рождения, повторяющиеся события
"""

import logging
import sqlite3
import asyncio
from datetime import datetime, timedelta, date
from dateutil import parser as dateparser
from dateutil.relativedelta import relativedelta
import pytz
import re
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, filters, ContextTypes
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

# ─────────────────────────────────────────────
# КОНФИГУРАЦИЯ
# ─────────────────────────────────────────────
BOT_TOKEN = "8755183540:AAHReXdr81tqziiTU1628wUIL-M6AOVOTTs"   # ← вставь сюда токен от @BotFather
DEFAULT_TZ  = "Europe/Moscow"        # ← часовой пояс по умолчанию
DB_PATH     = "reminders.db"

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Состояния ConversationHandler
(
    TASK_TITLE, TASK_DATE, TASK_TIME, TASK_PRIORITY, TASK_REPEAT,
    MEET_TITLE, MEET_DATE, MEET_TIME, MEET_LOCATION,
    BDAY_NAME, BDAY_DATE,
    EDIT_CHOOSE, EDIT_FIELD, EDIT_VALUE,
    NOTE_TEXT,
    TZ_INPUT,
) = range(16)

PRIORITIES = {"🔴 Высокий": "high", "🟡 Средний": "medium", "🟢 Низкий": "low"}
PRIORITY_EMOJI = {"high": "🔴", "medium": "🟡", "low": "🟢"}
REPEAT_OPTIONS = {
    "Нет": "none", "Ежедневно": "daily", "Еженедельно": "weekly",
    "Ежемесячно": "monthly", "Ежегодно": "yearly"
}
TYPE_EMOJI = {"task": "✅", "meeting": "📅", "birthday": "🎂", "note": "📝"}
TYPE_NAME  = {"task": "Задача", "meeting": "Встреча", "birthday": "День рождения", "note": "Заметка"}

# ─────────────────────────────────────────────
# БАЗА ДАННЫХ
# ─────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS reminders (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL,
            type        TEXT NOT NULL,          -- task / meeting / birthday / note
            title       TEXT NOT NULL,
            description TEXT,
            remind_at   TEXT,                   -- ISO datetime для уведомления
            date_label  TEXT,                   -- отображаемая дата/время
            priority    TEXT DEFAULT 'medium',  -- high / medium / low
            repeat      TEXT DEFAULT 'none',    -- none/daily/weekly/monthly/yearly
            location    TEXT,
            done        INTEGER DEFAULT 0,
            created_at  TEXT DEFAULT (datetime('now')),
            notified    INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id     INTEGER PRIMARY KEY,
            timezone    TEXT DEFAULT 'Europe/Moscow',
            notify_before_min INTEGER DEFAULT 30,
            morning_digest  INTEGER DEFAULT 1,
            morning_time    TEXT DEFAULT '08:00'
        );
        CREATE INDEX IF NOT EXISTS idx_user ON reminders(user_id);
        CREATE INDEX IF NOT EXISTS idx_remind ON reminders(remind_at);
    """)
    db.commit()
    db.close()

def get_user_tz(user_id: int) -> pytz.timezone:
    db = get_db()
    row = db.execute("SELECT timezone FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
    db.close()
    tz_str = row["timezone"] if row else DEFAULT_TZ
    return pytz.timezone(tz_str)

def ensure_user(user_id: int):
    db = get_db()
    db.execute("INSERT OR IGNORE INTO user_settings(user_id) VALUES(?)", (user_id,))
    db.commit()
    db.close()

def parse_datetime_user(text: str, user_id: int) -> datetime | None:
    """Парсинг даты/времени с учётом часового пояса пользователя."""
    tz = get_user_tz(user_id)
    # Поддержка относительных выражений
    text = text.strip()
    now = datetime.now(tz)
    rel_map = {
        r"сегодня":    now.replace(hour=9, minute=0, second=0, microsecond=0),
        r"завтра":     (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0),
        r"послезавтра":(now + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0),
        r"через\s+(\d+)\s+ч":  None,
        r"через\s+(\d+)\s+д":  None,
        r"через\s+(\d+)\s+мин": None,
    }
    low = text.lower()
    if "сегодня" in low:
        base = now.replace(second=0, microsecond=0)
        time_part = re.search(r"(\d{1,2})[:\.](\d{2})", text)
        if time_part:
            base = base.replace(hour=int(time_part[1]), minute=int(time_part[2]))
        return base
    if "завтра" in low:
        base = (now + timedelta(days=1)).replace(second=0, microsecond=0)
        time_part = re.search(r"(\d{1,2})[:\.](\d{2})", text)
        if time_part:
            base = base.replace(hour=int(time_part[1]), minute=int(time_part[2]))
        return base
    m = re.search(r"через\s+(\d+)\s+(час|ч\b)", low)
    if m: return now + timedelta(hours=int(m[1]))
    m = re.search(r"через\s+(\d+)\s+(мин)", low)
    if m: return now + timedelta(minutes=int(m[1]))
    m = re.search(r"через\s+(\d+)\s+(д\b|дн|день|дня|дней)", low)
    if m: return now + timedelta(days=int(m[1]))
    try:
        dt = dateparser.parse(text, dayfirst=True)
        if dt:
            if dt.tzinfo is None:
                dt = tz.localize(dt)
            return dt
    except Exception:
        pass
    return None

def next_repeat(dt: datetime, repeat: str) -> datetime:
    if repeat == "daily":   return dt + timedelta(days=1)
    if repeat == "weekly":  return dt + timedelta(weeks=1)
    if repeat == "monthly": return dt + relativedelta(months=1)
    if repeat == "yearly":  return dt + relativedelta(years=1)
    return dt

# ─────────────────────────────────────────────
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ UI
# ─────────────────────────────────────────────
def main_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Задачи",      callback_data="menu_tasks"),
         InlineKeyboardButton("📅 Встречи",     callback_data="menu_meetings")],
        [InlineKeyboardButton("🎂 Дни рождения",callback_data="menu_birthdays"),
         InlineKeyboardButton("📝 Заметки",     callback_data="menu_notes")],
        [InlineKeyboardButton("📋 Все события", callback_data="list_all"),
         InlineKeyboardButton("🔍 Поиск",       callback_data="search_start")],
        [InlineKeyboardButton("⚙️ Настройки",   callback_data="menu_settings"),
         InlineKeyboardButton("📊 Статистика",  callback_data="stats")],
    ])

def add_menu_keyboard(rtype: str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"➕ Добавить", callback_data=f"add_{rtype}"),
         InlineKeyboardButton(f"📋 Список",   callback_data=f"list_{rtype}")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main_menu")],
    ])

def cancel_keyboard():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("❌ Отмена", callback_data="cancel")
    ]])

def format_reminder(row) -> str:
    em = TYPE_EMOJI.get(row["type"], "📌")
    pr = PRIORITY_EMOJI.get(row["priority"], "")
    done = "~~" if row["done"] else ""
    rep = f" 🔄 {row['repeat']}" if row["repeat"] != "none" else ""
    loc = f"\n📍 {row['location']}" if row["location"] else ""
    label = f"\n🕐 {row['date_label']}" if row["date_label"] else ""
    desc = f"\n💬 {row['description']}" if row["description"] else ""
    return (
        f"{em} {pr} <b>{done}{row['title']}{done}</b>{rep}"
        f"{label}{loc}{desc}"
    )

# ─────────────────────────────────────────────
# КОМАНДЫ
# ─────────────────────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user.id)
    name = update.effective_user.first_name
    await update.message.reply_text(
        f"👋 Привет, <b>{name}</b>!\n\n"
        "Я — твой персональный помощник-напоминалка 🤖\n\n"
        "Я умею:\n"
        "• ✅ Управлять задачами с приоритетами\n"
        "• 📅 Следить за встречами и напоминать заранее\n"
        "• 🎂 Не давать забыть дни рождения\n"
        "• 📝 Хранить быстрые заметки\n"
        "• 🔄 Настраивать повторяющиеся события\n"
        "• 🌅 Присылать утренний дайджест\n\n"
        "Выбери действие:",
        parse_mode="HTML",
        reply_markup=main_menu_keyboard()
    )

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 <b>Команды бота</b>\n\n"
        "/start — главное меню\n"
        "/add — быстрое добавление события\n"
        "/today — события на сегодня\n"
        "/week — события на неделю\n"
        "/list — все активные события\n"
        "/done &lt;id&gt; — отметить задачу выполненной\n"
        "/del &lt;id&gt; — удалить событие\n"
        "/search &lt;текст&gt; — поиск\n"
        "/stats — статистика\n"
        "/settings — настройки\n"
        "/help — эта справка\n\n"
        "💡 <b>Форматы даты/времени:</b>\n"
        "• <code>завтра 15:30</code>\n"
        "• <code>сегодня 18:00</code>\n"
        "• <code>25.12 10:00</code>\n"
        "• <code>через 2 часа</code>\n"
        "• <code>через 3 дня</code>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🏠 Главное меню", callback_data="main_menu")
        ]])
    )

async def cmd_today(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    tz = get_user_tz(uid)
    now = datetime.now(tz)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(pytz.utc)
    today_end   = now.replace(hour=23, minute=59, second=59).astimezone(pytz.utc)
    db = get_db()
    rows = db.execute("""
        SELECT * FROM reminders WHERE user_id=? AND done=0
        AND remind_at >= ? AND remind_at <= ?
        ORDER BY remind_at ASC
    """, (uid, today_start.isoformat(), today_end.isoformat())).fetchall()
    db.close()
    if not rows:
        text = "🌟 На сегодня событий нет. Наслаждайся свободным днём!"
    else:
        lines = [f"📅 <b>События на сегодня ({now.strftime('%d.%m.%Y')})</b>\n"]
        for r in rows:
            lines.append(format_reminder(r))
            lines.append(f"  🆔 ID: {r['id']}\n")
        text = "\n".join(lines)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=main_menu_keyboard())

async def cmd_week(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    tz = get_user_tz(uid)
    now = datetime.now(tz)
    week_end = (now + timedelta(days=7)).astimezone(pytz.utc)
    now_utc  = now.astimezone(pytz.utc)
    db = get_db()
    rows = db.execute("""
        SELECT * FROM reminders WHERE user_id=? AND done=0
        AND remind_at >= ? AND remind_at <= ?
        ORDER BY remind_at ASC
    """, (uid, now_utc.isoformat(), week_end.isoformat())).fetchall()
    db.close()
    if not rows:
        text = "✨ На ближайшую неделю событий нет!"
    else:
        lines = [f"🗓 <b>Ближайшие 7 дней</b>\n"]
        cur_day = None
        for r in rows:
            dt = datetime.fromisoformat(r["remind_at"]).astimezone(tz)
            day_str = dt.strftime("%A, %d.%m")
            if day_str != cur_day:
                lines.append(f"\n<b>📆 {day_str}</b>")
                cur_day = day_str
            lines.append(format_reminder(r) + f"\n  🆔 ID: {r['id']}\n")
        text = "\n".join(lines)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=main_menu_keyboard())

async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await list_all_events(update.message, update.effective_user.id)

async def list_all_events(msg_obj, uid: int):
    db = get_db()
    rows = db.execute("""
        SELECT * FROM reminders WHERE user_id=? AND done=0
        ORDER BY type, remind_at ASC
    """, (uid,)).fetchall()
    db.close()
    if not rows:
        text = "📭 Список пуст. Добавь своё первое событие!"
    else:
        lines = [f"📋 <b>Все активные события ({len(rows)})</b>\n"]
        cur_type = None
        for r in rows:
            if r["type"] != cur_type:
                cur_type = r["type"]
                lines.append(f"\n<b>{TYPE_EMOJI.get(cur_type,'')} {TYPE_NAME.get(cur_type,'')}</b>")
            lines.append(format_reminder(r) + f"\n  🆔 ID: {r['id']}\n")
        text = "\n".join(lines)
    await msg_obj.reply_text(text, parse_mode="HTML", reply_markup=main_menu_keyboard())

async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not ctx.args:
        await update.message.reply_text("Использование: /done <id>")
        return
    try:
        rid = int(ctx.args[0])
    except ValueError:
        await update.message.reply_text("ID должен быть числом.")
        return
    db = get_db()
    row = db.execute("SELECT * FROM reminders WHERE id=? AND user_id=?", (rid, uid)).fetchone()
    if not row:
        db.close()
        await update.message.reply_text("❌ Событие не найдено.")
        return
    db.execute("UPDATE reminders SET done=1 WHERE id=?", (rid,))
    db.commit()
    db.close()
    await update.message.reply_text(
        f"✅ <b>{row['title']}</b> — отмечено как выполненное!", parse_mode="HTML"
    )

async def cmd_del(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not ctx.args:
        await update.message.reply_text("Использование: /del <id>")
        return
    try:
        rid = int(ctx.args[0])
    except ValueError:
        await update.message.reply_text("ID должен быть числом.")
        return
    db = get_db()
    row = db.execute("SELECT * FROM reminders WHERE id=? AND user_id=?", (rid, uid)).fetchone()
    if not row:
        db.close()
        await update.message.reply_text("❌ Событие не найдено.")
        return
    db.execute("DELETE FROM reminders WHERE id=?", (rid,))
    db.commit()
    db.close()
    await update.message.reply_text(f"🗑 <b>{row['title']}</b> удалено.", parse_mode="HTML")

async def cmd_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    query = " ".join(ctx.args).strip()
    if not query:
        await update.message.reply_text("Использование: /search <текст>")
        return
    db = get_db()
    rows = db.execute("""
        SELECT * FROM reminders WHERE user_id=? AND done=0
        AND (title LIKE ? OR description LIKE ? OR location LIKE ?)
        ORDER BY remind_at ASC
    """, (uid, f"%{query}%", f"%{query}%", f"%{query}%")).fetchall()
    db.close()
    if not rows:
        text = f"🔍 По запросу «<b>{query}</b>» ничего не найдено."
    else:
        lines = [f"🔍 <b>Результаты поиска «{query}»</b>\n"]
        for r in rows:
            lines.append(format_reminder(r) + f"\n  🆔 ID: {r['id']}\n")
        text = "\n".join(lines)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=main_menu_keyboard())

async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    db = get_db()
    total    = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=?", (uid,)).fetchone()[0]
    done_c   = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND done=1", (uid,)).fetchone()[0]
    active   = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND done=0", (uid,)).fetchone()[0]
    tasks    = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND type='task' AND done=0", (uid,)).fetchone()[0]
    meetings = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND type='meeting' AND done=0", (uid,)).fetchone()[0]
    bdays    = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND type='birthday'", (uid,)).fetchone()[0]
    high_p   = db.execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND priority='high' AND done=0", (uid,)).fetchone()[0]
    db.close()
    pct = round(done_c / total * 100) if total else 0
    bar = "█" * (pct // 10) + "░" * (10 - pct // 10)
    await update.message.reply_text(
        f"📊 <b>Твоя статистика</b>\n\n"
        f"📌 Всего создано: <b>{total}</b>\n"
        f"✅ Выполнено: <b>{done_c}</b>\n"
        f"🔥 Активных: <b>{active}</b>\n"
        f"🔴 Высокий приоритет: <b>{high_p}</b>\n\n"
        f"<b>По типам (активные):</b>\n"
        f"✅ Задачи: {tasks}\n"
        f"📅 Встречи: {meetings}\n"
        f"🎂 Дни рождения: {bdays}\n\n"
        f"<b>Прогресс выполнения:</b>\n"
        f"[{bar}] {pct}%",
        parse_mode="HTML",
        reply_markup=main_menu_keyboard()
    )

async def cmd_settings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    db = get_db()
    s = db.execute("SELECT * FROM user_settings WHERE user_id=?", (uid,)).fetchone()
    db.close()
    tz_str   = s["timezone"] if s else DEFAULT_TZ
    notif    = s["notify_before_min"] if s else 30
    digest   = "Вкл ✅" if (s and s["morning_digest"]) else "Выкл ❌"
    mtime    = s["morning_time"] if s else "08:00"
    await update.message.reply_text(
        f"⚙️ <b>Настройки</b>\n\n"
        f"🌍 Часовой пояс: <code>{tz_str}</code>\n"
        f"⏰ Напоминать за: <b>{notif} мин.</b>\n"
        f"🌅 Утренний дайджест: <b>{digest}</b>\n"
        f"🕗 Время дайджеста: <b>{mtime}</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🌍 Изменить часовой пояс", callback_data="set_tz")],
            [InlineKeyboardButton("⏰ Изменить время уведомления", callback_data="set_notif")],
            [InlineKeyboardButton("🌅 Переключить дайджест", callback_data="toggle_digest")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main_menu")],
        ])
    )

# ─────────────────────────────────────────────
# CONVERSATION: ДОБАВЛЕНИЕ ЗАДАЧИ
# ─────────────────────────────────────────────
async def add_task_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query: await query.answer()
    msg = query.message if query else update.message
    await msg.reply_text(
        "✅ <b>Новая задача</b>\n\nВведи название задачи:",
        parse_mode="HTML", reply_markup=cancel_keyboard()
    )
    return TASK_TITLE

async def task_title(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["new_item"] = {"type": "task", "title": update.message.text.strip()}
    await update.message.reply_text(
        "📅 Когда напомнить?\n\n"
        "Примеры: <code>завтра 15:30</code>, <code>25.12 10:00</code>, "
        "<code>через 2 часа</code>\n\nИли нажми /skip чтобы без даты:",
        parse_mode="HTML", reply_markup=cancel_keyboard()
    )
    return TASK_DATE

async def task_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text != "/skip":
        dt = parse_datetime_user(text, update.effective_user.id)
        if not dt:
            await update.message.reply_text("❓ Не понял дату. Попробуй снова или /skip:")
            return TASK_DATE
        ctx.user_data["new_item"]["remind_at"] = dt.astimezone(pytz.utc).isoformat()
        ctx.user_data["new_item"]["date_label"] = dt.strftime("%d.%m.%Y %H:%M")
    kbd = InlineKeyboardMarkup([[
        InlineKeyboardButton(k, callback_data=f"prio_{v}")
        for k, v in PRIORITIES.items()
    ]] + [[InlineKeyboardButton("❌ Отмена", callback_data="cancel")]])
    await update.message.reply_text("🎯 Выбери приоритет:", reply_markup=kbd)
    return TASK_PRIORITY

async def task_skip_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    kbd = InlineKeyboardMarkup([[
        InlineKeyboardButton(k, callback_data=f"prio_{v}")
        for k, v in PRIORITIES.items()
    ]])
    await update.message.reply_text("🎯 Выбери приоритет:", reply_markup=kbd)
    return TASK_PRIORITY

async def task_priority(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    prio = query.data.replace("prio_", "")
    ctx.user_data["new_item"]["priority"] = prio
    kbd = InlineKeyboardMarkup([[
        InlineKeyboardButton(k, callback_data=f"rep_{v}")
        for k, v in REPEAT_OPTIONS.items()
    ]])
    await query.message.reply_text("🔄 Повторять?", reply_markup=kbd)
    return TASK_REPEAT

async def task_repeat(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    rep = query.data.replace("rep_", "")
    ctx.user_data["new_item"]["repeat"] = rep
    return await _save_reminder(query.message, ctx, update.effective_user.id)

async def _save_reminder(msg, ctx, uid: int):
    item = ctx.user_data.pop("new_item", {})
    db = get_db()
    db.execute("""
        INSERT INTO reminders(user_id, type, title, description, remind_at, date_label,
                              priority, repeat, location)
        VALUES(?,?,?,?,?,?,?,?,?)
    """, (uid, item.get("type","task"), item.get("title",""),
          item.get("description"), item.get("remind_at"), item.get("date_label"),
          item.get("priority","medium"), item.get("repeat","none"), item.get("location")))
    db.commit()
    rid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.close()
    em = TYPE_EMOJI.get(item.get("type","task"), "📌")
    date_info = f"\n🕐 {item['date_label']}" if item.get("date_label") else ""
    await msg.reply_text(
        f"{em} <b>Сохранено!</b>\n\n"
        f"<b>{item.get('title')}</b>{date_info}\n"
        f"🆔 ID: {rid}",
        parse_mode="HTML", reply_markup=main_menu_keyboard()
    )
    return ConversationHandler.END

# ─────────────────────────────────────────────
# CONVERSATION: ДОБАВЛЕНИЕ ВСТРЕЧИ
# ─────────────────────────────────────────────
async def add_meeting_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query: await query.answer()
    msg = query.message if query else update.message
    await msg.reply_text(
        "📅 <b>Новая встреча</b>\n\nВведи название встречи:",
        parse_mode="HTML", reply_markup=cancel_keyboard()
    )
    return MEET_TITLE

async def meet_title(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["new_item"] = {"type": "meeting", "title": update.message.text.strip()}
    await update.message.reply_text("📅 Дата и время встречи:", reply_markup=cancel_keyboard())
    return MEET_DATE

async def meet_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    dt = parse_datetime_user(update.message.text, update.effective_user.id)
    if not dt:
        await update.message.reply_text("❓ Не понял дату, попробуй снова:")
        return MEET_DATE
    ctx.user_data["new_item"]["remind_at"] = dt.astimezone(pytz.utc).isoformat()
    ctx.user_data["new_item"]["date_label"] = dt.strftime("%d.%m.%Y %H:%M")
    await update.message.reply_text("📍 Место встречи (или /skip):", reply_markup=cancel_keyboard())
    return MEET_LOCATION

async def meet_location(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text != "/skip":
        ctx.user_data["new_item"]["location"] = text
    ctx.user_data["new_item"]["priority"] = "medium"
    ctx.user_data["new_item"]["repeat"] = "none"
    return await _save_reminder(update.message, ctx, update.effective_user.id)

# ─────────────────────────────────────────────
# CONVERSATION: ДОБАВЛЕНИЕ ДНЯ РОЖДЕНИЯ
# ─────────────────────────────────────────────
async def add_birthday_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query: await query.answer()
    msg = query.message if query else update.message
    await msg.reply_text(
        "🎂 <b>Новый день рождения</b>\n\nИмя человека:",
        parse_mode="HTML", reply_markup=cancel_keyboard()
    )
    return BDAY_NAME

async def bday_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["new_item"] = {
        "type": "birthday", "priority": "high", "repeat": "yearly",
        "title": f"🎂 День рождения: {update.message.text.strip()}"
    }
    await update.message.reply_text(
        "📅 Дата рождения (например: <code>15.03</code> или <code>15.03.1990</code>):",
        parse_mode="HTML", reply_markup=cancel_keyboard()
    )
    return BDAY_DATE

async def bday_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    uid  = update.effective_user.id
    tz   = get_user_tz(uid)
    try:
        # Поддержка дд.мм и дд.мм.гггг
        parts = text.split(".")
        day, month = int(parts[0]), int(parts[1])
        now = datetime.now(tz)
        year = now.year
        bday_this_year = tz.localize(datetime(year, month, day, 9, 0))
        if bday_this_year <= now:
            bday_this_year = tz.localize(datetime(year + 1, month, day, 9, 0))
        ctx.user_data["new_item"]["remind_at"] = bday_this_year.astimezone(pytz.utc).isoformat()
        ctx.user_data["new_item"]["date_label"] = f"{day:02d}.{month:02d} (ежегодно)"
    except Exception:
        await update.message.reply_text("❓ Неверный формат, попробуй: 15.03 или 15.03.1990")
        return BDAY_DATE
    return await _save_reminder(update.message, ctx, uid)

# ─────────────────────────────────────────────
# CONVERSATION: ДОБАВЛЕНИЕ ЗАМЕТКИ
# ─────────────────────────────────────────────
async def add_note_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query: await query.answer()
    msg = query.message if query else update.message
    await msg.reply_text("📝 <b>Новая заметка</b>\n\nВведи текст:", parse_mode="HTML", reply_markup=cancel_keyboard())
    return NOTE_TEXT

async def note_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["new_item"] = {
        "type": "note", "title": update.message.text.strip()[:200],
        "priority": "low", "repeat": "none"
    }
    return await _save_reminder(update.message, ctx, update.effective_user.id)

# ─────────────────────────────────────────────
# CALLBACKS
# ─────────────────────────────────────────────
async def callback_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    uid  = update.effective_user.id

    if data == "main_menu":
        await query.message.reply_text("🏠 Главное меню:", reply_markup=main_menu_keyboard())
    elif data == "menu_tasks":
        await query.message.reply_text("✅ <b>Задачи</b>", parse_mode="HTML", reply_markup=add_menu_keyboard("task"))
    elif data == "menu_meetings":
        await query.message.reply_text("📅 <b>Встречи</b>", parse_mode="HTML", reply_markup=add_menu_keyboard("meeting"))
    elif data == "menu_birthdays":
        await query.message.reply_text("🎂 <b>Дни рождения</b>", parse_mode="HTML", reply_markup=add_menu_keyboard("birthday"))
    elif data == "menu_notes":
        await query.message.reply_text("📝 <b>Заметки</b>", parse_mode="HTML", reply_markup=add_menu_keyboard("note"))
    elif data == "list_all":
        await list_all_events(query.message, uid)
    elif data.startswith("list_"):
        rtype = data.replace("list_", "")
        db = get_db()
        rows = db.execute("SELECT * FROM reminders WHERE user_id=? AND type=? AND done=0 ORDER BY remind_at ASC", (uid, rtype)).fetchall()
        db.close()
        em = TYPE_EMOJI.get(rtype, "📌")
        name = TYPE_NAME.get(rtype, rtype)
        if not rows:
            text = f"{em} Нет активных событий типа «{name}»."
        else:
            lines = [f"{em} <b>{name} ({len(rows)})</b>\n"]
            for r in rows:
                lines.append(format_reminder(r) + f"\n  🆔 ID: {r['id']}\n")
            text = "\n".join(lines)
        await query.message.reply_text(text, parse_mode="HTML", reply_markup=add_menu_keyboard(rtype))
    elif data == "stats":
        await cmd_stats(update, ctx)
    elif data == "toggle_digest":
        db = get_db()
        cur = db.execute("SELECT morning_digest FROM user_settings WHERE user_id=?", (uid,)).fetchone()
        new_val = 0 if (cur and cur["morning_digest"]) else 1
        db.execute("UPDATE user_settings SET morning_digest=? WHERE user_id=?", (new_val, uid))
        db.commit()
        db.close()
        status = "включён ✅" if new_val else "отключён ❌"
        await query.message.reply_text(f"🌅 Утренний дайджест {status}.")

async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query:
        await query.answer()
        await query.message.reply_text("❌ Отменено.", reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text("❌ Отменено.", reply_markup=main_menu_keyboard())
    ctx.user_data.clear()
    return ConversationHandler.END

# ─────────────────────────────────────────────
# SCHEDULER: УВЕДОМЛЕНИЯ
# ─────────────────────────────────────────────
async def send_reminders(app: Application):
    """Проверяем и отправляем напоминания каждую минуту."""
    now_utc = datetime.now(pytz.utc)
    window  = (now_utc + timedelta(minutes=1)).isoformat()
    db = get_db()
    rows = db.execute("""
        SELECT r.*, s.notify_before_min
        FROM reminders r
        LEFT JOIN user_settings s ON r.user_id = s.user_id
        WHERE r.done=0 AND r.notified=0
        AND r.remind_at <= ?
    """, (window,)).fetchall()
    for row in rows:
        try:
            em = TYPE_EMOJI.get(row["type"], "📌")
            loc = f"\n📍 {row['location']}" if row["location"] else ""
            text = (
                f"🔔 <b>Напоминание!</b>\n\n"
                f"{em} <b>{row['title']}</b>\n"
                f"🕐 {row['date_label'] or 'Сейчас'}{loc}\n\n"
                f"🆔 ID: {row['id']}\n"
                f"Выполнено? → /done {row['id']}"
            )
            await app.bot.send_message(row["user_id"], text, parse_mode="HTML")
            if row["repeat"] != "none":
                dt = datetime.fromisoformat(row["remind_at"])
                new_dt = next_repeat(dt, row["repeat"])
                db.execute("""
                    UPDATE reminders SET remind_at=?, date_label=?, notified=0
                    WHERE id=?
                """, (new_dt.isoformat(), new_dt.strftime("%d.%m.%Y %H:%M"), row["id"]))
            else:
                db.execute("UPDATE reminders SET notified=1 WHERE id=?", (row["id"],))
        except Exception as e:
            logger.error(f"Ошибка отправки напоминания {row['id']}: {e}")
    db.commit()
    db.close()

async def send_morning_digest(app: Application):
    """Рассылаем утренний дайджест всем пользователям, у которых он включён."""
    db = get_db()
    users = db.execute("""
        SELECT user_id, timezone FROM user_settings WHERE morning_digest=1
    """).fetchall()
    for u in users:
        uid = u["user_id"]
        tz  = pytz.timezone(u["timezone"])
        now = datetime.now(tz)
        end = (now + timedelta(days=1)).replace(hour=23, minute=59)
        end_utc = end.astimezone(pytz.utc)
        now_utc = now.astimezone(pytz.utc)
        rows = db.execute("""
            SELECT * FROM reminders WHERE user_id=? AND done=0
            AND (remind_at IS NULL OR (remind_at >= ? AND remind_at <= ?))
            ORDER BY remind_at ASC
        """, (uid, now_utc.isoformat(), end_utc.isoformat())).fetchall()
        if not rows:
            continue
        lines = [f"🌅 <b>Доброе утро! События на сегодня ({now.strftime('%d.%m')}):</b>\n"]
        for r in rows:
            em = TYPE_EMOJI.get(r["type"], "📌")
            lines.append(f"{em} {r['title']}")
            if r["date_label"]:
                lines.append(f"   🕐 {r['date_label']}")
        lines.append("\nУдачного дня! 🚀")
        try:
            await app.bot.send_message(uid, "\n".join(lines), parse_mode="HTML")
        except Exception as e:
            logger.error(f"Дайджест для {uid}: {e}")
    db.close()

# ─────────────────────────────────────────────
# BIRTHDAY: ежегодные напоминалки за день
# ─────────────────────────────────────────────
async def check_birthdays(app: Application):
    db = get_db()
    tomorrow = (datetime.now(pytz.utc) + timedelta(days=1)).date()
    rows = db.execute("""
        SELECT * FROM reminders WHERE type='birthday' AND done=0
    """).fetchall()
    for r in rows:
        if not r["date_label"]: continue
        try:
            parts = r["date_label"].split(" ")[0].split(".")
            d, m = int(parts[0]), int(parts[1])
            if tomorrow.day == d and tomorrow.month == m:
                await app.bot.send_message(
                    r["user_id"],
                    f"🎂 <b>Напоминание!</b>\nЗавтра — {r['title'].replace('🎂 День рождения: ', '')} 🎉\nНе забудь поздравить!",
                    parse_mode="HTML"
                )
        except Exception: pass
    db.close()

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    # ConversationHandler — Задача
    task_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_task_start, pattern="^add_task$")],
        states={
            TASK_TITLE:    [MessageHandler(filters.TEXT & ~filters.COMMAND, task_title)],
            TASK_DATE:     [MessageHandler(filters.TEXT & ~filters.COMMAND, task_date),
                            CommandHandler("skip", task_skip_date)],
            TASK_PRIORITY: [CallbackQueryHandler(task_priority, pattern="^prio_")],
            TASK_REPEAT:   [CallbackQueryHandler(task_repeat, pattern="^rep_")],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"),
                   CommandHandler("cancel", cancel)],
    )

    # ConversationHandler — Встреча
    meet_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_meeting_start, pattern="^add_meeting$")],
        states={
            MEET_TITLE:    [MessageHandler(filters.TEXT & ~filters.COMMAND, meet_title)],
            MEET_DATE:     [MessageHandler(filters.TEXT & ~filters.COMMAND, meet_date)],
            MEET_LOCATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, meet_location),
                            CommandHandler("skip", meet_location)],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"),
                   CommandHandler("cancel", cancel)],
    )

    # ConversationHandler — День рождения
    bday_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_birthday_start, pattern="^add_birthday$")],
        states={
            BDAY_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, bday_name)],
            BDAY_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, bday_date)],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"),
                   CommandHandler("cancel", cancel)],
    )

    # ConversationHandler — Заметка
    note_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_note_start, pattern="^add_note$")],
        states={
            NOTE_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, note_text)],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^cancel$"),
                   CommandHandler("cancel", cancel)],
    )

    app.add_handler(task_conv)
    app.add_handler(meet_conv)
    app.add_handler(bday_conv)
    app.add_handler(note_conv)

    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("help",     cmd_help))
    app.add_handler(CommandHandler("today",    cmd_today))
    app.add_handler(CommandHandler("week",     cmd_week))
    app.add_handler(CommandHandler("list",     cmd_list))
    app.add_handler(CommandHandler("done",     cmd_done))
    app.add_handler(CommandHandler("del",      cmd_del))
    app.add_handler(CommandHandler("search",   cmd_search))
    app.add_handler(CommandHandler("stats",    cmd_stats))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CallbackQueryHandler(callback_handler))

    # Планировщик
    scheduler = AsyncIOScheduler()
    scheduler.add_job(send_reminders, "interval", minutes=1, args=[app])
    scheduler.add_job(send_morning_digest, CronTrigger(hour=8, minute=0), args=[app])
    scheduler.add_job(check_birthdays, CronTrigger(hour=9, minute=0), args=[app])
    scheduler.start()

    logger.info("🤖 Бот запущен!")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
