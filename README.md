# 🎮 CS2 School Tournament Bot

Telegram-бот + веб-сайт для проведения школьного турнира по CS2.  
Работает на **render.com** (бесплатный тариф), не засыпает благодаря self-ping.

---

## 📦 Стек
- **aiogram 3.x** — Telegram Bot
- **Flask** — веб-интерфейс (главная, команды, сетка)
- **SQLite** — база данных (без внешних сервисов)
- **Self-ping** — пинг `/ping` каждые 14 минут, чтобы render.com не усыпил

---

## 🚀 Деплой на render.com

### 1. Создай бота
Напиши [@BotFather](https://t.me/BotFather) → `/newbot` → получи **BOT_TOKEN**

### 2. Узнай свой Telegram ID
Напиши [@userinfobot](https://t.me/userinfobot) → получи **ADMIN_ID**

### 3. Залей на GitHub
```bash
git init
git add .
git commit -m "CS2 tournament bot"
git remote add origin https://github.com/ТВО_ИМЯ/cs2-tournament.git
git push -u origin main
```

### 4. Создай сервис на render.com
1. Зайди на [render.com](https://render.com) → New → Web Service
2. Подключи GitHub репозиторий
3. Настройки:
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `python main.py`
4. Environment Variables:
   | Ключ | Значение |
   |------|----------|
   | `BOT_TOKEN` | токен от @BotFather |
   | `ADMIN_ID` | твой Telegram ID |
   | `APP_URL` | *пока пусто, добавишь после деплоя* |
5. Deploy → подожди ~2 минуты
6. Скопируй URL сервиса (например `https://cs2-tournament.onrender.com`)
7. Добавь `APP_URL` = этот URL → Save → сервис перезапустится

---

## 🤖 Команды бота

### Для всех участников
| Команда / кнопка | Описание |
|-----------------|----------|
| `/start` | Приветствие + меню |
| `📝 Регистрация` | Зарегистрировать команду |
| `👤 Моя команда` | Посмотреть свою команду и статус оплаты |
| `📋 Команды` | Список всех команд |
| `🏆 Сетка` | Турнирная сетка |
| `ℹ️ О турнире` | Правила и инструкция |

### Только для админа
| Команда | Описание |
|---------|----------|
| `/admin` | Панель с инструкциями |
| `/pay <название>` | Подтвердить оплату команды |
| `/unpay <название>` | Снять подтверждение |
| `/unpaid` | Список тех, кто не оплатил |
| `/delteam <название>` | Удалить команду |
| `/draw` | Сгенерировать сетку (только оплатившие) |
| `/result <id> <команда> <счёт>` | Записать результат матча |

### Пример записи результата
```
/result 3 ГигаЧады 16-10
```

---

## 🌐 Веб-сайт
- `/` — Главная с инфой о турнире
- `/teams` — Список команд
- `/bracket` — Турнирная сетка
- `/api/teams` — JSON API
- `/api/bracket` — JSON API

---

## 🔧 Локальный запуск (для теста)
```bash
pip install -r requirements.txt
export BOT_TOKEN="твой_токен"
export ADMIN_ID="твой_id"
python main.py
```
