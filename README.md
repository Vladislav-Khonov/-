# 🤖 ReminderBot — Telegram-бот для напоминаний

## ✨ Функционал

| Возможность | Описание |
|---|---|
| ✅ Задачи | Добавление с приоритетами (🔴🟡🟢), дедлайнами, повторением |
| 📅 Встречи | Встречи с местом проведения и уведомлениями |
| 🎂 Дни рождения | Ежегодные напоминания за день до события |
| 📝 Заметки | Быстрые записи |
| 🔄 Повторения | Ежедневно / Еженедельно / Ежемесячно / Ежегодно |
| 🌅 Утренний дайджест | Сводка событий каждое утро в 8:00 |
| 🔍 Поиск | По названию, описанию, месту |
| 📊 Статистика | Прогресс выполнения, счётчики по типам |
| ⚙️ Настройки | Часовой пояс, время уведомлений |
| 🕐 Умный парсинг дат | «завтра 15:30», «через 2 часа», «25.12» и др. |

## 🚀 Установка и запуск

### 1. Получи токен бота
1. Открой [@BotFather](https://t.me/BotFather) в Telegram
2. Отправь `/newbot` и следуй инструкциям
3. Скопируй токен вида `123456:ABC-DEF...`

### 2. Установи Python (3.10+)
```bash
python --version  # должно быть 3.10+
```

### 3. Установи зависимости
```bash
cd reminder_bot
pip install -r requirements.txt
```

### 4. Вставь токен в bot.py
Открой `bot.py` и замени строку:
```python
BOT_TOKEN = "YOUR_BOT_TOKEN_HERE"
```
на:
```python
BOT_TOKEN = "123456:твой-токен-сюда"
```

При желании измени часовой пояс:
```python
DEFAULT_TZ = "Europe/Moscow"  # или Europe/Kiev, Asia/Almaty и т.д.
```

### 5. Запусти бота
```bash
python bot.py
```

### 6. Запусти в фоне (Linux/Mac)
```bash
nohup python bot.py > bot.log 2>&1 &
```

### 7. Запусти как сервис (systemd, Linux)
Создай файл `/etc/systemd/system/reminderbot.service`:
```ini
[Unit]
Description=Telegram Reminder Bot
After=network.target

[Service]
ExecStart=/usr/bin/python3 /path/to/bot.py
WorkingDirectory=/path/to/reminder_bot
Restart=always
User=youruser

[Install]
WantedBy=multi-user.target
```
Затем:
```bash
sudo systemctl enable reminderbot
sudo systemctl start reminderbot
```

## 📋 Команды бота

| Команда | Действие |
|---|---|
| `/start` | Главное меню |
| `/today` | События на сегодня |
| `/week` | События на 7 дней |
| `/list` | Все активные события |
| `/done <id>` | Отметить выполненным |
| `/del <id>` | Удалить событие |
| `/search <текст>` | Поиск по событиям |
| `/stats` | Статистика |
| `/settings` | Настройки |
| `/help` | Справка |

## 📅 Форматы дат
- `завтра 15:30`
- `сегодня 18:00`
- `послезавтра`
- `через 2 часа`
- `через 3 дня`
- `25.12 10:00`
- `25.12.2025 10:00`

## 📁 Структура файлов
```
reminder_bot/
├── bot.py           # Основной код бота
├── requirements.txt # Зависимости
├── README.md        # Эта документация
└── reminders.db     # База данных (создаётся автоматически)
```

## ⚠️ Требования
- Python 3.10+
- Постоянный интернет для работы бота
- Для продакшена: сервер/VPS (например, Oracle Free Tier, Railway, Render)

## 🆓 Бесплатный хостинг
- **Railway**: https://railway.app (бесплатный план)
- **Render**: https://render.com (бесплатный план)
- **Oracle Cloud**: бесплатный VPS навсегда
