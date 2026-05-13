#!/usr/bin/env python3
"""
CS2 School Tournament — Telegram Bot + Web Interface
Запуск: python main.py
Render.com: web service, startCommand = python main.py
"""

import asyncio
import json
import math
import os
import random
import sqlite3
import threading
import time
from datetime import datetime

import requests
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove,
)
from flask import Flask, jsonify, render_template_string

# ─────────────────────────────────────────────────────────────────────────────
#  CONFIG — задаётся через переменные окружения на render.com
# ─────────────────────────────────────────────────────────────────────────────
BOT_TOKEN   = os.getenv("BOT_TOKEN", "")          # токен от @BotFather
ADMIN_ID    = int(os.getenv("ADMIN_ID", "0"))      # твой Telegram ID
APP_URL     = os.getenv("APP_URL", "")             # https://xxx.onrender.com (для keep-alive)
MAX_PLAYERS = 5
ENTRY_FEE   = 250

# ─────────────────────────────────────────────────────────────────────────────
#  DATABASE
# ─────────────────────────────────────────────────────────────────────────────
DB_PATH = "tournament.db"

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

DB_LOCK = threading.Lock()

def init_db():
    with DB_LOCK, get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS teams (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            name         TEXT    UNIQUE NOT NULL,
            captain_id   INTEGER NOT NULL,
            captain_name TEXT,
            players      TEXT    NOT NULL,
            paid         INTEGER DEFAULT 0,
            created_at   TEXT    DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS matches (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            round_num   INTEGER NOT NULL,
            position    INTEGER NOT NULL,
            team1_id    INTEGER,
            team2_id    INTEGER,
            winner_id   INTEGER,
            score       TEXT,
            played      INTEGER DEFAULT 0
        );
        """)

# ─── DB helpers ───────────────────────────────────────────────────────────────

def get_team_by_captain(cid):
    with DB_LOCK, get_db() as conn:
        return conn.execute("SELECT * FROM teams WHERE captain_id=?", (cid,)).fetchone()

def get_team_by_name(name):
    with DB_LOCK, get_db() as conn:
        return conn.execute("SELECT * FROM teams WHERE LOWER(name)=LOWER(?)", (name,)).fetchone()

def get_team_by_id(tid):
    if not tid: return None
    with DB_LOCK, get_db() as conn:
        return conn.execute("SELECT * FROM teams WHERE id=?", (tid,)).fetchone()

def get_all_teams(paid_only=False):
    with DB_LOCK, get_db() as conn:
        if paid_only:
            return conn.execute("SELECT * FROM teams WHERE paid=1 ORDER BY id").fetchall()
        return conn.execute("SELECT * FROM teams ORDER BY id").fetchall()

def get_all_matches():
    with DB_LOCK, get_db() as conn:
        return conn.execute("SELECT * FROM matches ORDER BY round_num, position").fetchall()

# ─── Bracket logic ────────────────────────────────────────────────────────────

def generate_bracket():
    teams = get_all_teams(paid_only=True)
    if len(teams) < 2:
        return False, "Нужно минимум 2 команды с подтверждённой оплатой"

    team_list = list(teams)
    random.shuffle(team_list)

    # Дополнить до степени двойки (BYE-слоты)
    n = 1
    while n < len(team_list):
        n *= 2
    while len(team_list) < n:
        team_list.append(None)

    total_rounds = int(math.log2(n))

    with DB_LOCK, get_db() as conn:
        conn.execute("DELETE FROM matches")
        for i in range(0, len(team_list), 2):
            t1, t2 = team_list[i], team_list[i + 1]
            t1_id = t1["id"] if t1 else None
            t2_id = t2["id"] if t2 else None
            winner_id, played = None, 0
            if t1 is None:
                winner_id, played = t2_id, 1
            elif t2 is None:
                winner_id, played = t1_id, 1
            conn.execute(
                "INSERT INTO matches (round_num,position,team1_id,team2_id,winner_id,played) VALUES(?,?,?,?,?,?)",
                (1, i // 2 + 1, t1_id, t2_id, winner_id, played),
            )
        for r in range(2, total_rounds + 1):
            for pos in range(1, n // (2 ** r) + 1):
                conn.execute(
                    "INSERT INTO matches (round_num,position,team1_id,team2_id) VALUES(?,?,NULL,NULL)",
                    (r, pos),
                )

    _propagate_winners()
    real_teams = len([t for t in team_list if t])
    return True, f"Сетка сгенерирована! {real_teams} команд, {total_rounds} раундов."


def _propagate_winners():
    with DB_LOCK, get_db() as conn:
        all_m = conn.execute("SELECT * FROM matches ORDER BY round_num, position").fetchall()
    rounds = sorted(set(m["round_num"] for m in all_m))
    for r in rounds[:-1]:
        cur  = [m for m in all_m if m["round_num"] == r]
        nxt  = [m for m in all_m if m["round_num"] == r + 1]
        for i, match in enumerate(cur):
            if match["winner_id"]:
                ni = i // 2
                if ni < len(nxt):
                    slot = "team1_id" if i % 2 == 0 else "team2_id"
                    with DB_LOCK, get_db() as conn:
                        conn.execute(
                            f"UPDATE matches SET {slot}=? WHERE id=?",
                            (match["winner_id"], nxt[ni]["id"]),
                        )


def set_match_result(match_id, winner_id, score):
    with DB_LOCK, get_db() as conn:
        m = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
    if not m:
        return False, "Матч не найден"
    if m["played"]:
        return False, "Матч уже сыгран"
    if winner_id not in (m["team1_id"], m["team2_id"]):
        return False, "Эта команда не участвует в матче"
    with DB_LOCK, get_db() as conn:
        conn.execute(
            "UPDATE matches SET winner_id=?,score=?,played=1 WHERE id=?",
            (winner_id, score, match_id),
        )
    _propagate_winners()
    return True, "Результат записан ✅"


def round_name(r, max_r):
    if r == max_r:     return "🏆 ФИНАЛ"
    if r == max_r - 1: return "🥈 Полуфинал"
    if r == max_r - 2: return "⚔️ Четвертьфинал"
    return f"Раунд {r}"


def format_bracket_text():
    matches = get_all_matches()
    if not matches:
        return "Сетка ещё не сгенерирована. Ждём регистрации!"
    rounds = sorted(set(m["round_num"] for m in matches))
    max_r = max(rounds)
    lines = []
    for r in rounds:
        lines += [f"\n{'━'*32}", f"  {round_name(r, max_r)}", f"{'━'*32}"]
        for m in [x for x in matches if x["round_num"] == r]:
            t1 = get_team_by_id(m["team1_id"])
            t2 = get_team_by_id(m["team2_id"])
            t1n = t1["name"] if t1 else "BYE"
            t2n = t2["name"] if t2 else "BYE"
            if m["played"] and m["winner_id"]:
                w = get_team_by_id(m["winner_id"])
                sc = f" ({m['score']})" if m["score"] else ""
                lines += [f"  ✅ #{m['id']}: {t1n} vs {t2n}", f"     🏆 {w['name']}{sc}"]
            else:
                icon = "⏳" if (t1 and t2) else "⌛"
                lines.append(f"  {icon} #{m['id']}: {t1n} vs {t2n}")
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
#  TELEGRAM BOT
# ─────────────────────────────────────────────────────────────────────────────
router = Router()

class Reg(StatesGroup):
    name    = State()
    players = State()

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📝 Регистрация"), KeyboardButton(text="👤 Моя команда")],
        [KeyboardButton(text="📋 Команды"),      KeyboardButton(text="🏆 Сетка")],
        [KeyboardButton(text="ℹ️ О турнире")],
    ],
    resize_keyboard=True,
)

CANCEL_KB = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ Отмена")]],
    resize_keyboard=True,
)


@router.message(Command("start"))
async def cmd_start(msg: Message):
    await msg.answer(
        "🎮 *CS2 Школьный Турнир*\n\n"
        f"💰 Взнос: *{ENTRY_FEE}₽* → идёт в призовой фонд\n"
        f"👥 Состав: до *{MAX_PLAYERS}* игроков\n"
        "🏆 Формат: Single Elimination\n\n"
        "Используй кнопки внизу 👇",
        parse_mode="Markdown",
        reply_markup=MAIN_KB,
    )


@router.message(Command("help"))
@router.message(F.text == "ℹ️ О турнире")
async def cmd_help(msg: Message):
    await msg.answer(
        "📖 *Как участвовать:*\n\n"
        "1️⃣ Нажми «📝 Регистрация»\n"
        "2️⃣ Введи название команды\n"
        "3️⃣ Введи Steam-ники (каждый с новой строки)\n"
        f"4️⃣ Передай *{ENTRY_FEE}₽* организатору и назови команду\n"
        "5️⃣ После подтверждения — вы в сетке! ✅\n\n"
        "❓ Вопросы → пиши организатору напрямую",
        parse_mode="Markdown",
    )


# ── Регистрация ───────────────────────────────────────────────────────────────

@router.message(Command("register"))
@router.message(F.text == "📝 Регистрация")
async def cmd_register(msg: Message, state: FSMContext):
    if get_team_by_captain(msg.from_user.id):
        t = get_team_by_captain(msg.from_user.id)
        await msg.answer(f"❗ Ты уже в команде *{t['name']}*\nИспользуй «👤 Моя команда»", parse_mode="Markdown")
        return
    await state.set_state(Reg.name)
    await msg.answer("📝 *Регистрация*\n\nВведи название команды:", parse_mode="Markdown", reply_markup=CANCEL_KB)


@router.message(Reg.name)
async def proc_name(msg: Message, state: FSMContext):
    if msg.text == "❌ Отмена":
        await state.clear()
        await msg.answer("Отменено.", reply_markup=MAIN_KB)
        return
    name = msg.text.strip()
    if len(name) < 2 or len(name) > 30:
        await msg.answer("❗ Название: от 2 до 30 символов. Попробуй снова:")
        return
    if get_team_by_name(name):
        await msg.answer("❗ Такое название уже занято. Придумай другое:")
        return
    await state.update_data(team_name=name)
    await state.set_state(Reg.players)
    await msg.answer(
        f"✅ Название: *{name}*\n\n"
        f"Теперь введи Steam-ники игроков (1–{MAX_PLAYERS} человек).\n"
        f"Каждый ник с *новой строки*:\n\n"
        f"`ProPlayer1\nSlayer99\nCTking`",
        parse_mode="Markdown",
    )


@router.message(Reg.players)
async def proc_players(msg: Message, state: FSMContext):
    if msg.text == "❌ Отмена":
        await state.clear()
        await msg.answer("Отменено.", reply_markup=MAIN_KB)
        return
    players = [p.strip() for p in msg.text.strip().split("\n") if p.strip()]
    if not players:
        await msg.answer("❗ Укажи хотя бы одного игрока")
        return
    if len(players) > MAX_PLAYERS:
        await msg.answer(f"❗ Максимум {MAX_PLAYERS} игроков, у тебя {len(players)}")
        return
    data = await state.get_data()
    name = data["team_name"]
    uname = msg.from_user.username or msg.from_user.first_name
    try:
        with DB_LOCK, get_db() as conn:
            conn.execute(
                "INSERT INTO teams (name,captain_id,captain_name,players) VALUES(?,?,?,?)",
                (name, msg.from_user.id, uname, json.dumps(players, ensure_ascii=False)),
            )
    except Exception as e:
        await state.clear()
        await msg.answer(f"❗ Ошибка БД: {e}", reply_markup=MAIN_KB)
        return
    await state.clear()
    plist = "\n".join(f"  • {p}" for p in players)
    await msg.answer(
        f"🎉 *Команда зарегистрирована!*\n\n"
        f"🏷 *{name}*\n👥 Состав:\n{plist}\n\n"
        f"💰 Передай *{ENTRY_FEE}₽* организатору и скажи название команды.\n"
        f"После подтверждения оплаты вы попадёте в сетку! ✅",
        parse_mode="Markdown",
        reply_markup=MAIN_KB,
    )


@router.message(Command("cancel"))
async def cmd_cancel(msg: Message, state: FSMContext):
    await state.clear()
    await msg.answer("❌ Отменено", reply_markup=MAIN_KB)


# ── Просмотр ─────────────────────────────────────────────────────────────────

@router.message(Command("teams"))
@router.message(F.text == "📋 Команды")
async def cmd_teams(msg: Message):
    teams = get_all_teams()
    if not teams:
        await msg.answer("😔 Команд пока нет — будь первым!")
        return
    paid   = [t for t in teams if t["paid"]]
    unpaid = [t for t in teams if not t["paid"]]
    lines  = [f"*Команды ({len(teams)})*  |  Призовой фонд: *{len(paid)*ENTRY_FEE}₽*\n"]
    for t in paid:
        lines.append(f"✅ *{t['name']}*  @{t['captain_name']}")
    for t in unpaid:
        lines.append(f"⏳ *{t['name']}*  @{t['captain_name']}")
    lines.append("\n✅ оплата подтверждена  ·  ⏳ ожидает")
    await msg.answer("\n".join(lines), parse_mode="Markdown")


@router.message(Command("bracket"))
@router.message(F.text == "🏆 Сетка")
async def cmd_bracket(msg: Message):
    await msg.answer(format_bracket_text())


@router.message(Command("myteam"))
@router.message(F.text == "👤 Моя команда")
async def cmd_myteam(msg: Message):
    t = get_team_by_captain(msg.from_user.id)
    if not t:
        await msg.answer("У тебя нет команды. Нажми «📝 Регистрация»!")
        return
    players = json.loads(t["players"])
    plist = "\n".join(f"  • {p}" for p in players)
    status = "✅ Оплата подтверждена!" if t["paid"] else f"⏳ Ожидает оплаты *{ENTRY_FEE}₽*"
    await msg.answer(
        f"👤 *Твоя команда*\n\n"
        f"🏷 *{t['name']}*\n👥 Состав:\n{plist}\n\n💰 {status}",
        parse_mode="Markdown",
    )


# ── Админ-команды ─────────────────────────────────────────────────────────────

def admin_only(f):
    async def wrapper(msg: Message, *a, **kw):
        if msg.from_user.id != ADMIN_ID:
            await msg.answer("❌ Нет доступа")
            return
        return await f(msg, *a, **kw)
    wrapper.__name__ = f.__name__
    return wrapper


@router.message(Command("admin"))
@admin_only
async def cmd_admin(msg: Message):
    teams = get_all_teams()
    paid  = [t for t in teams if t["paid"]]
    await msg.answer(
        f"⚙️ *Админ*\n\n"
        f"👥 Команд: {len(teams)}  |  ✅ Оплатили: {len(paid)}\n"
        f"💰 Призовой фонд: *{len(paid)*ENTRY_FEE}₽*\n\n"
        f"*Команды:*\n"
        f"`/pay <название>` — подтвердить оплату\n"
        f"`/unpay <название>` — снять подтверждение\n"
        f"`/unpaid` — список неоплативших\n"
        f"`/delteam <название>` — удалить команду\n\n"
        f"*Турнир:*\n"
        f"`/draw` — сгенерировать сетку (только оплатившие)\n"
        f"`/result <id> <команда> <счёт>` — записать результат\n"
        f"Пример: `/result 3 ГигаЧады 16-10`",
        parse_mode="Markdown",
    )


@router.message(Command("pay"))
@admin_only
async def cmd_pay(msg: Message):
    args = msg.text.split(maxsplit=1)
    if len(args) < 2:
        await msg.answer("Использование: /pay <название>")
        return
    t = get_team_by_name(args[1].strip())
    if not t:
        await msg.answer(f"❗ Команда не найдена: {args[1]}")
        return
    with DB_LOCK, get_db() as conn:
        conn.execute("UPDATE teams SET paid=1 WHERE id=?", (t["id"],))
    await msg.answer(f"✅ Оплата *{t['name']}* подтверждена!", parse_mode="Markdown")
    try:
        await msg.bot.send_message(
            t["captain_id"],
            f"🎉 Оплата команды *{t['name']}* подтверждена!\nВы участвуете в турнире 🎮",
            parse_mode="Markdown",
        )
    except Exception:
        pass


@router.message(Command("unpay"))
@admin_only
async def cmd_unpay(msg: Message):
    args = msg.text.split(maxsplit=1)
    if len(args) < 2:
        await msg.answer("Использование: /unpay <название>")
        return
    t = get_team_by_name(args[1].strip())
    if not t:
        await msg.answer("Команда не найдена")
        return
    with DB_LOCK, get_db() as conn:
        conn.execute("UPDATE teams SET paid=0 WHERE id=?", (t["id"],))
    await msg.answer(f"⏳ Подтверждение снято с *{t['name']}*", parse_mode="Markdown")


@router.message(Command("unpaid"))
@admin_only
async def cmd_unpaid(msg: Message):
    teams  = get_all_teams()
    unpaid = [t for t in teams if not t["paid"]]
    if not unpaid:
        await msg.answer("✅ Все оплатили!")
        return
    lines = [f"⏳ *Не оплатили ({len(unpaid)}):*\n"]
    for t in unpaid:
        lines.append(f"  • *{t['name']}*  @{t['captain_name']}")
    await msg.answer("\n".join(lines), parse_mode="Markdown")


@router.message(Command("delteam"))
@admin_only
async def cmd_delteam(msg: Message):
    args = msg.text.split(maxsplit=1)
    if len(args) < 2:
        await msg.answer("Использование: /delteam <название>")
        return
    t = get_team_by_name(args[1].strip())
    if not t:
        await msg.answer("Команда не найдена")
        return
    with DB_LOCK, get_db() as conn:
        conn.execute("DELETE FROM teams WHERE id=?", (t["id"],))
    await msg.answer(f"🗑 Команда *{t['name']}* удалена", parse_mode="Markdown")


@router.message(Command("draw"))
@admin_only
async def cmd_draw(msg: Message):
    ok, text = generate_bracket()
    await msg.answer(("✅ " if ok else "❌ ") + text)
    if ok:
        await msg.answer(format_bracket_text())


@router.message(Command("result"))
@admin_only
async def cmd_result(msg: Message):
    parts = msg.text.split(maxsplit=3)
    if len(parts) < 4:
        await msg.answer("Использование: /result <match_id> <название победителя> <счёт>\nПример: /result 1 ГигаЧады 16-10")
        return
    try:
        match_id = int(parts[1])
    except ValueError:
        await msg.answer("❗ match_id должен быть числом")
        return
    t = get_team_by_name(parts[2].strip())
    if not t:
        await msg.answer(f"❗ Команда не найдена: {parts[2]}")
        return
    ok, text = set_match_result(match_id, t["id"], parts[3].strip())
    await msg.answer(text)
    if ok:
        await msg.answer(format_bracket_text())
        try:
            await msg.bot.send_message(
                t["captain_id"],
                f"🏆 *{t['name']}* побеждает в матче #{match_id}! Счёт: {parts[3].strip()} 💪",
                parse_mode="Markdown",
            )
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  FLASK WEB APP
# ─────────────────────────────────────────────────────────────────────────────
flask_app = Flask(__name__)

BASE_STYLE = """
@import url('https://fonts.googleapis.com/css2?family=Rajdhani:wght@400;600;700&family=Share+Tech+Mono&family=Exo+2:wght@300;400;600&display=swap');
*{box-sizing:border-box;margin:0;padding:0}
:root{
  --bg:#060b14;--bg2:#0c1422;--card:#0f1b2d;
  --accent:#f97316;--accent2:#fb923c;
  --border:#1e3a5f;--text:#cdd9e5;--muted:#607a96;
  --green:#22c55e;--yellow:#eab308;
}
body{font-family:'Exo 2',sans-serif;background:var(--bg);color:var(--text);min-height:100vh;
  background-image:radial-gradient(ellipse at 20% 50%,rgba(249,115,22,.04) 0%,transparent 60%),
  radial-gradient(ellipse at 80% 20%,rgba(249,115,22,.03) 0%,transparent 50%);
}
a{color:var(--accent);text-decoration:none}
header{border-bottom:1px solid var(--border);background:rgba(6,11,20,.9);backdrop-filter:blur(12px);
  position:sticky;top:0;z-index:100;padding:0 24px}
.header-inner{max-width:1000px;margin:0 auto;display:flex;align-items:center;justify-content:space-between;height:64px}
.logo{font-family:'Rajdhani',sans-serif;font-size:1.5rem;font-weight:700;color:var(--accent);letter-spacing:3px}
.logo span{color:var(--text);font-weight:400}
nav{display:flex;gap:4px}
nav a{padding:6px 14px;border-radius:6px;font-size:.875rem;font-weight:600;color:var(--muted);transition:.2s}
nav a:hover,nav a.active{color:var(--accent);background:rgba(249,115,22,.1)}
.container{max-width:1000px;margin:0 auto;padding:32px 24px}
.hero{text-align:center;padding:56px 0 40px}
.hero h1{font-family:'Rajdhani',sans-serif;font-size:3.5rem;font-weight:700;letter-spacing:4px;
  background:linear-gradient(135deg,#fff 30%,var(--accent));-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.hero p{color:var(--muted);margin-top:10px;font-size:1.1rem}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin:32px 0}
.stat{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:24px;text-align:center}
.stat-num{font-family:'Rajdhani',sans-serif;font-size:3rem;font-weight:700;color:var(--accent);line-height:1}
.stat-label{color:var(--muted);font-size:.8rem;letter-spacing:1px;text-transform:uppercase;margin-top:6px}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:24px;margin-bottom:20px}
.card h2{font-family:'Rajdhani',sans-serif;font-size:1.4rem;font-weight:700;letter-spacing:2px;color:var(--accent);margin-bottom:18px}
.team-row{display:flex;justify-content:space-between;align-items:center;
  padding:14px 16px;border-radius:8px;background:rgba(255,255,255,.03);
  border:1px solid var(--border);margin-bottom:8px;transition:.2s}
.team-row:hover{border-color:var(--accent);background:rgba(249,115,22,.04)}
.team-name{font-family:'Rajdhani',sans-serif;font-size:1.1rem;font-weight:600;letter-spacing:1px}
.team-nicks{font-family:'Share Tech Mono',monospace;font-size:.78rem;color:var(--muted);margin-top:3px}
.badge-paid{background:rgba(34,197,94,.15);color:var(--green);border:1px solid rgba(34,197,94,.3);
  padding:3px 12px;border-radius:20px;font-size:.78rem;font-weight:600;white-space:nowrap}
.badge-pending{background:rgba(234,179,8,.1);color:var(--yellow);border:1px solid rgba(234,179,8,.25);
  padding:3px 12px;border-radius:20px;font-size:.78rem;font-weight:600;white-space:nowrap}
.round-section{margin-bottom:28px}
.round-label{font-family:'Rajdhani',sans-serif;font-size:1rem;letter-spacing:3px;text-transform:uppercase;
  color:var(--muted);margin-bottom:12px;display:flex;align-items:center;gap:10px}
.round-label::after{content:'';flex:1;height:1px;background:var(--border)}
.match-card{background:rgba(255,255,255,.02);border:1px solid var(--border);border-radius:10px;
  padding:16px 20px;margin-bottom:10px;transition:.2s}
.match-card.played{border-color:rgba(249,115,22,.3);background:rgba(249,115,22,.03)}
.match-id{font-family:'Share Tech Mono',monospace;font-size:.7rem;color:var(--muted);margin-bottom:8px}
.match-teams{display:flex;align-items:center;gap:12px;font-size:1rem;font-weight:600}
.vs{color:var(--muted);font-size:.8rem;font-family:'Share Tech Mono',monospace}
.winner-line{margin-top:8px;font-size:.85rem;color:var(--accent);font-weight:600}
.tbd{color:var(--muted);font-style:italic}
.info-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.info-item{background:rgba(255,255,255,.03);border-radius:8px;padding:16px}
.info-item .label{color:var(--muted);font-size:.8rem;text-transform:uppercase;letter-spacing:1px;margin-bottom:4px}
.info-item .value{font-family:'Rajdhani',sans-serif;font-size:1.3rem;font-weight:600;color:var(--text)}
footer{text-align:center;padding:32px 0;color:var(--muted);font-size:.8rem;border-top:1px solid var(--border);margin-top:40px}
@media(max-width:600px){
  .stats{grid-template-columns:1fr 1fr}
  .stats .stat:last-child{grid-column:span 2}
  .info-grid{grid-template-columns:1fr}
  .hero h1{font-size:2.2rem}
}
"""

def base_page(content, active="home"):
    return f"""<!DOCTYPE html>
<html lang="ru">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CS2 School Tournament</title>
<style>{BASE_STYLE}</style></head>
<body>
<header>
  <div class="header-inner">
    <div class="logo">CS2<span> TOURNAMENT</span></div>
    <nav>
      <a href="/" class="{'active' if active=='home' else ''}">Главная</a>
      <a href="/teams" class="{'active' if active=='teams' else ''}">Команды</a>
      <a href="/bracket" class="{'active' if active=='bracket' else ''}">Сетка</a>
    </nav>
  </div>
</header>
{content}
<footer>CS2 School Tournament &bull; {ENTRY_FEE}₽ → Призовой фонд</footer>
</body></html>"""


@flask_app.route("/")
def index():
    teams    = get_all_teams()
    paid     = [t for t in teams if t["paid"]]
    matches  = get_all_matches()
    played   = [m for m in matches if m["played"]]
    prize    = len(paid) * ENTRY_FEE

    info = f"""
    <div class="info-grid">
      <div class="info-item"><div class="label">Взнос</div><div class="value">{ENTRY_FEE} ₽</div></div>
      <div class="info-item"><div class="label">Состав команды</div><div class="value">до {MAX_PLAYERS} человек</div></div>
      <div class="info-item"><div class="label">Формат</div><div class="value">Single Elimination</div></div>
      <div class="info-item"><div class="label">Игра</div><div class="value">Counter-Strike 2</div></div>
    </div>"""

    content = f"""
    <div class="container">
      <div class="hero">
        <h1>CS2 TOURNAMENT</h1>
        <p>Школьный турнир · Регистрируйся через Telegram-бота</p>
      </div>
      <div class="stats">
        <div class="stat"><div class="stat-num">{len(teams)}</div><div class="stat-label">Команд</div></div>
        <div class="stat"><div class="stat-num">{len(paid)}</div><div class="stat-label">Оплатили</div></div>
        <div class="stat"><div class="stat-num">{prize}₽</div><div class="stat-label">Призовой фонд</div></div>
      </div>
      <div class="card"><h2>О ТУРНИРЕ</h2>{info}</div>
    </div>"""
    return base_page(content, "home")


@flask_app.route("/teams")
def teams_page():
    teams = get_all_teams()
    rows  = ""
    for t in sorted(teams, key=lambda x: (-x["paid"], x["id"])):
        players = json.loads(t["players"])
        badge   = '<span class="badge-paid">✅ Оплачено</span>' if t["paid"] else '<span class="badge-pending">⏳ Ожидает</span>'
        nicks   = " · ".join(players)
        rows   += f'<div class="team-row"><div><div class="team-name">{t["name"]}</div><div class="team-nicks">{nicks}</div></div>{badge}</div>'

    paid_c = len([t for t in teams if t["paid"]])
    content = f"""
    <div class="container">
      <div class="stats">
        <div class="stat"><div class="stat-num">{len(teams)}</div><div class="stat-label">Всего команд</div></div>
        <div class="stat"><div class="stat-num">{paid_c}</div><div class="stat-label">Оплатили</div></div>
        <div class="stat"><div class="stat-num">{paid_c * ENTRY_FEE}₽</div><div class="stat-label">Призовой фонд</div></div>
      </div>
      <div class="card"><h2>КОМАНДЫ</h2>
        {''.join([rows]) if rows else '<p style="color:var(--muted)">Команд пока нет</p>'}
      </div>
    </div>"""
    return base_page(content, "teams")


@flask_app.route("/bracket")
def bracket_page():
    matches = get_all_matches()
    if not matches:
        inner = '<p style="color:var(--muted);padding:20px 0">Сетка ещё не сгенерирована. Скоро!</p>'
    else:
        rounds = sorted(set(m["round_num"] for m in matches))
        max_r  = max(rounds)
        inner  = ""
        for r in rounds:
            rname = round_name(r, max_r)
            inner += f'<div class="round-section"><div class="round-label">{rname}</div>'
            for m in [x for x in matches if x["round_num"] == r]:
                t1 = get_team_by_id(m["team1_id"])
                t2 = get_team_by_id(m["team2_id"])
                t1n = f'<span>{t1["name"]}</span>' if t1 else '<span class="tbd">TBD</span>'
                t2n = f'<span>{t2["name"]}</span>' if t2 else '<span class="tbd">TBD</span>'
                played_cls = "played" if m["played"] else ""
                winner_html = ""
                if m["played"] and m["winner_id"]:
                    w = get_team_by_id(m["winner_id"])
                    sc = f" · {m['score']}" if m["score"] else ""
                    winner_html = f'<div class="winner-line">🏆 {w["name"]}{sc}</div>'
                inner += f"""<div class="match-card {played_cls}">
                  <div class="match-id">Матч #{m["id"]}</div>
                  <div class="match-teams">{t1n}<span class="vs">vs</span>{t2n}</div>
                  {winner_html}
                </div>"""
            inner += "</div>"

    content = f'<div class="container"><div class="card"><h2>ТУРНИРНАЯ СЕТКА</h2>{inner}</div></div>'
    return base_page(content, "bracket")


@flask_app.route("/ping")
def ping():
    return jsonify({"ok": True, "time": datetime.utcnow().isoformat()})


@flask_app.route("/api/teams")
def api_teams():
    return jsonify([{
        "id": t["id"], "name": t["name"],
        "players": json.loads(t["players"]),
        "paid": bool(t["paid"]), "captain": t["captain_name"],
    } for t in get_all_teams()])


@flask_app.route("/api/bracket")
def api_bracket():
    matches = get_all_matches()
    result  = []
    for m in matches:
        t1 = get_team_by_id(m["team1_id"])
        t2 = get_team_by_id(m["team2_id"])
        w  = get_team_by_id(m["winner_id"])
        result.append({
            "id": m["id"], "round": m["round_num"], "position": m["position"],
            "team1": t1["name"] if t1 else None,
            "team2": t2["name"] if t2 else None,
            "winner": w["name"] if w else None,
            "score": m["score"], "played": bool(m["played"]),
        })
    return jsonify(result)


# ─────────────────────────────────────────────────────────────────────────────
#  KEEP-ALIVE (предотвращает сон на render.com free tier)
# ─────────────────────────────────────────────────────────────────────────────
def keep_alive():
    if not APP_URL:
        print("[keep-alive] APP_URL не задан, пинг отключён")
        return
    time.sleep(90)           # ждём пока приложение поднимется
    while True:
        try:
            r = requests.get(f"{APP_URL}/ping", timeout=10)
            print(f"[keep-alive] {r.status_code} — {datetime.now().strftime('%H:%M')}")
        except Exception as e:
            print(f"[keep-alive] ошибка: {e}")
        time.sleep(14 * 60)  # каждые 14 минут (render засыпает после 15)


# ─────────────────────────────────────────────────────────────────────────────
#  ЗАПУСК
# ─────────────────────────────────────────────────────────────────────────────
def run_flask():
    port = int(os.getenv("PORT", 10000))
    flask_app.run(host="0.0.0.0", port=port, use_reloader=False)


async def run_bot():
    if not BOT_TOKEN:
        print("❌ BOT_TOKEN не задан! Бот не запущен.")
        return
    bot = Bot(token=BOT_TOKEN)
    dp  = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    print("✅ Telegram bot started")
    await dp.start_polling(bot, allowed_updates=["message", "callback_query"])


def main():
    init_db()
    print(f"📦 DB инициализирована · ADMIN_ID={ADMIN_ID} · FEE={ENTRY_FEE}₽")

    threading.Thread(target=keep_alive, daemon=True).start()
    threading.Thread(target=run_flask,  daemon=True).start()

    asyncio.run(run_bot())


if __name__ == "__main__":
    main()
