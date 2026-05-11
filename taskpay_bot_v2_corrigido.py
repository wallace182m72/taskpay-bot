#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
TaskPay Bot V2 — Telegram + SQLite + Botões + Admin Panel

Funciona com:
    python-telegram-bot==13.15

Comandos principais:
Usuário:
    /start, /menu, /perfil, /saldo, /tarefas, /ranking, /convite, /sacar, /ajuda

Admin:
    /admin, /painel, /logout, /usuarios, /saques, /pendentes,
    /addpontos ID QTD, /removerpontos ID QTD, /banir ID, /desbanir ID,
    /avisar MENSAGEM, /manutencao on/off, /msg ID MENSAGEM,
    /criartarefa PONTOS | TÍTULO | DESCRIÇÃO
"""

import os
import random
import sqlite3
import string
import logging

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    ParseMode,
)

from telegram.ext import (
    Updater,
    CallbackContext,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    Filters,
    ConversationHandler,
)

# ===================== CONFIG =====================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "COLOQUE_SEU_TOKEN_AQUI")

ADMIN_USERNAME = "wallace"
ADMIN_PASSWORD = "325240"

DB_NAME = "taskpay_v2.db"

PIX_TAXA = "08216807147"
TAXA_SAQUE_REAIS = 2.00

# 20 pontos = R$0,50
POINTS_PER_UNIT = 20
REAIS_PER_UNIT = 0.50
MIN_WITHDRAW_REAIS = 3.00

INITIAL_POINTS = 10

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger("TaskPayBotV2")

# ===================== ESTADOS =====================

WAIT_ADMIN_USER, WAIT_ADMIN_PASS = range(2)
WAIT_TASK_PROOF = 10
WAIT_WITHDRAW_PIX, WAIT_WITHDRAW_TYPE, WAIT_WITHDRAW_PROOF = range(20, 23)
WAIT_SUPPORT_MESSAGE = 30

admin_sessions = set()
user_task_wait = {}
user_withdraw = {}
user_support_wait = set()

# ===================== BANCO =====================

def db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        telegram_id INTEGER UNIQUE NOT NULL,
        username TEXT,
        name TEXT,
        points INTEGER DEFAULT 10,
        xp INTEGER DEFAULT 0,
        level INTEGER DEFAULT 1,
        referral_code TEXT UNIQUE,
        referred_by TEXT,
        banned INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        points INTEGER NOT NULL,
        type TEXT DEFAULT 'manual',
        active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS task_submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        task_id INTEGER NOT NULL,
        status TEXT DEFAULT 'pending',
        proof TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TEXT,
        reviewed_by INTEGER,
        reason TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(task_id) REFERENCES tasks(id)
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS withdrawals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        points INTEGER NOT NULL,
        amount REAL NOT NULL,
        pix_key TEXT,
        pix_type TEXT,
        proof TEXT,
        status TEXT DEFAULT 'pending',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        reviewed_at TEXT,
        reviewed_by INTEGER,
        reason TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS admin_ids (
        telegram_id INTEGER PRIMARY KEY,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        action TEXT,
        details TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('maintenance', 'off')")
    cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('maintenance_msg', '🚧 Bot em manutenção. Volte mais tarde.')")

    conn.commit()
    conn.close()


def seed_tasks():
    conn = db()
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) AS c FROM tasks")
    if cur.fetchone()["c"] == 0:
        cur.executemany(
            "INSERT INTO tasks (title, description, points, type) VALUES (?, ?, ?, ?)",
            [
                ("Compartilhar o bot", "Compartilhe o bot com alguém e envie um print como prova.", 5, "manual"),
                ("Pedra, Papel e Tesoura", "Jogue o minigame e ganhe pontos se vencer.", 5, "rps"),
                ("Quiz rápido", "Responda uma pergunta simples para ganhar pontos.", 4, "quiz"),
            ],
        )
        conn.commit()

    conn.close()


def log_action(action, details=""):
    conn = db()
    conn.execute("INSERT INTO logs (action, details) VALUES (?, ?)", (action, details))
    conn.commit()
    conn.close()

# ===================== UTIL =====================

def ref_code():
    return "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(7))


def points_to_reais(points: int) -> float:
    return (points // POINTS_PER_UNIT) * REAIS_PER_UNIT


def min_withdraw_points() -> int:
    return int(MIN_WITHDRAW_REAIS / REAIS_PER_UNIT) * POINTS_PER_UNIT


def money(v):
    return f"R${v:.2f}".replace(".", ",")


def is_admin_chat(chat_id: int) -> bool:
    return chat_id in admin_sessions


def save_admin_id(telegram_id: int):
    conn = db()
    conn.execute("INSERT OR IGNORE INTO admin_ids (telegram_id) VALUES (?)", (telegram_id,))
    conn.commit()
    conn.close()


def admin_ids():
    conn = db()
    rows = conn.execute("SELECT telegram_id FROM admin_ids").fetchall()
    conn.close()
    return [r["telegram_id"] for r in rows]


def get_setting(key, default=""):
    conn = db()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = db()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


def maintenance_on():
    return get_setting("maintenance", "off") == "on"


def get_user(tg_id: int):
    conn = db()
    row = conn.execute("SELECT * FROM users WHERE telegram_id=?", (tg_id,)).fetchone()
    conn.close()
    return row


def get_user_by_id(uid: int):
    conn = db()
    row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return row


def create_user(tg_id: int, username: str, name: str, referral=None):
    conn = db()
    cur = conn.cursor()

    code = ref_code()
    while cur.execute("SELECT id FROM users WHERE referral_code=?", (code,)).fetchone():
        code = ref_code()

    cur.execute(
        """
        INSERT INTO users (telegram_id, username, name, points, referral_code, referred_by)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (tg_id, username or "", name or "Usuário", INITIAL_POINTS, code, referral),
    )

    new_id = cur.lastrowid

    if referral:
        inviter = cur.execute("SELECT id FROM users WHERE referral_code=?", (referral,)).fetchone()
        if inviter:
            cur.execute("UPDATE users SET points = points + 5 WHERE id=?", (inviter["id"],))
            log_action("referral_bonus", f"Novo usuário {new_id}; bônus para {inviter['id']}")

    conn.commit()
    conn.close()


def ensure_user(update: Update):
    u = update.effective_user
    row = get_user(u.id)

    if not row:
        referral = None

        try:
            args = update.message.text.split()
            if len(args) > 1:
                referral = args[1].strip()
        except Exception:
            pass

        create_user(u.id, u.username or "", u.full_name or "Usuário", referral)
        row = get_user(u.id)

    return row


def blocked_by_maintenance(update: Update) -> bool:
    chat_id = update.effective_chat.id

    if is_admin_chat(chat_id):
        return False

    if maintenance_on():
        msg = get_setting("maintenance_msg", "🚧 Bot em manutenção. Volte mais tarde.")

        if update.message:
            update.message.reply_text(msg)
        elif update.callback_query:
            update.callback_query.answer("Bot em manutenção.", show_alert=True)
            update.callback_query.message.reply_text(msg)

        return True

    return False


def notify_admins(bot, text, photo_file_id=None, reply_markup=None):
    ids = admin_ids()

    for aid in ids:
        try:
            if photo_file_id:
                bot.send_photo(
                    chat_id=aid,
                    photo=photo_file_id,
                    caption=text,
                    reply_markup=reply_markup,
                    parse_mode=ParseMode.MARKDOWN,
                )
            else:
                bot.send_message(
                    chat_id=aid,
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=ParseMode.MARKDOWN,
                )
        except Exception as e:
            logger.warning("Falha ao notificar admin %s: %s", aid, e)

# ===================== TECLADOS =====================

def user_menu_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📝 Tarefas", callback_data="menu_tasks"),
            InlineKeyboardButton("💰 Saldo", callback_data="menu_balance"),
        ],
        [
            InlineKeyboardButton("👤 Perfil", callback_data="menu_profile"),
            InlineKeyboardButton("🏆 Ranking", callback_data="menu_ranking"),
        ],
        [
            InlineKeyboardButton("🎮 Minigames", callback_data="menu_games"),
            InlineKeyboardButton("📨 Convite", callback_data="menu_invite"),
        ],
        [
            InlineKeyboardButton("💸 Sacar", callback_data="menu_withdraw"),
            InlineKeyboardButton("🆘 Suporte", callback_data="menu_support"),
        ],
    ])


def admin_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥 Usuários", callback_data="admin_users"),
            InlineKeyboardButton("💸 Saques", callback_data="admin_withdrawals"),
        ],
        [
            InlineKeyboardButton("📥 Tarefas Pendentes", callback_data="admin_pending_tasks"),
            InlineKeyboardButton("📋 Tarefas", callback_data="admin_tasks"),
        ],
        [
            InlineKeyboardButton("🚧 Manutenção ON", callback_data="admin_maint_on"),
            InlineKeyboardButton("✅ Manutenção OFF", callback_data="admin_maint_off"),
        ],
        [
            InlineKeyboardButton("📊 Estatísticas", callback_data="admin_stats"),
            InlineKeyboardButton("🧾 Logs", callback_data="admin_logs"),
        ],
    ])

# ===================== USUÁRIO =====================

def start(update: Update, context: CallbackContext):
    user = ensure_user(update)

    if blocked_by_maintenance(update):
        return

    text = (
        "🤖 *Bem-vindo ao TaskPay Bot!*\n\n"
        "Ganhe pontos completando tarefas, jogando minigames e convidando amigos.\n\n"
        f"💵 Conversão: *20 pontos = {money(0.50)}*\n"
        f"💸 Saque mínimo: *{money(MIN_WITHDRAW_REAIS)}* ({min_withdraw_points()} pontos)\n\n"
        "Escolha uma opção:"
    )

    update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=user_menu_keyboard())


def menu(update: Update, context: CallbackContext):
    ensure_user(update)

    if blocked_by_maintenance(update):
        return

    update.message.reply_text("📌 *Menu principal*", parse_mode=ParseMode.MARKDOWN, reply_markup=user_menu_keyboard())


def perfil(update: Update, context: CallbackContext):
    user = ensure_user(update)

    if blocked_by_maintenance(update):
        return

    send_profile(update.message, user)


def send_profile(target, user):
    value = points_to_reais(user["points"])

    txt = (
        "👤 *Seu Perfil*\n\n"
        f"ID interno: `{user['id']}`\n"
        f"Nome: *{user['name']}*\n"
        f"Usuário: @{user['username'] or 'sem_username'}\n"
        f"Pontos: *{user['points']}*\n"
        f"Valor: *{money(value)}*\n"
        f"Nível: *{user['level']}*\n"
        f"XP: *{user['xp']}*\n"
        f"Código convite: `{user['referral_code']}`"
    )

    target.reply_text(txt, parse_mode=ParseMode.MARKDOWN)


def saldo(update: Update, context: CallbackContext):
    user = ensure_user(update)

    if blocked_by_maintenance(update):
        return

    update.message.reply_text(
        f"💰 Você tem *{user['points']} pontos*.\n"
        f"Valor convertido: *{money(points_to_reais(user['points']))}*.\n\n"
        f"Saque mínimo: *{money(MIN_WITHDRAW_REAIS)}* = *{min_withdraw_points()} pontos*.",
        parse_mode=ParseMode.MARKDOWN,
    )


def convite(update: Update, context: CallbackContext):
    user = ensure_user(update)

    if blocked_by_maintenance(update):
        return

    bot_username = context.bot.username
    link = f"https://t.me/{bot_username}?start={user['referral_code']}"

    update.message.reply_text(
        "📨 *Seu convite*\n\n"
        f"Código: `{user['referral_code']}`\n"
        f"Link: {link}\n\n"
        "Quando alguém entrar pelo seu código, você ganha *5 pontos*.",
        parse_mode=ParseMode.MARKDOWN,
    )


def ranking(update: Update, context: CallbackContext):
    ensure_user(update)

    if blocked_by_maintenance(update):
        return

    send_ranking(update.message)


def send_ranking(target):
    conn = db()
    rows = conn.execute(
        "SELECT name, username, points FROM users WHERE banned=0 ORDER BY points DESC LIMIT 10"
    ).fetchall()
    conn.close()

    if not rows:
        target.reply_text("Ainda não tem ranking.")
        return

    txt = "🏆 *Ranking Global*\n\n"

    for i, r in enumerate(rows, 1):
        name = f"@{r['username']}" if r["username"] else r["name"]
        txt += f"{i}. {name} — *{r['points']} pts*\n"

    target.reply_text(txt, parse_mode=ParseMode.MARKDOWN)


def tarefas(update: Update, context: CallbackContext):
    ensure_user(update)

    if blocked_by_maintenance(update):
        return

    send_tasks(update.message)


def send_tasks(target):
    conn = db()
    rows = conn.execute("SELECT * FROM tasks WHERE active=1 ORDER BY id DESC").fetchall()
    conn.close()

    if not rows:
        target.reply_text("Nenhuma tarefa disponível agora.")
        return

    kb = []

    for t in rows:
        icon = "🎮" if t["type"] in ("rps", "quiz") else "📝"
        kb.append([
            InlineKeyboardButton(
                f"{icon} {t['title']} • {t['points']} pts",
                callback_data=f"task_{t['id']}",
            )
        ])

    target.reply_text(
        "📝 *Tarefas disponíveis:*",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(kb),
    )


def help_cmd(update: Update, context: CallbackContext):
    txt = (
        "📖 *Comandos do usuário*\n\n"
        "/start - iniciar/criar conta\n"
        "/menu - abrir botões principais\n"
        "/perfil - ver perfil\n"
        "/saldo - ver saldo\n"
        "/tarefas - ver tarefas\n"
        "/ranking - ranking global\n"
        "/convite - convite do bot\n"
        "/sacar - solicitar saque\n"
        "/ajuda - ajuda\n\n"
        "👑 *Admin*\n"
        "/admin - login admin\n"
        "/painel - painel com botões\n"
        "/usuarios - listar usuários\n"
        "/pendentes - tarefas enviadas\n"
        "/saques - saques pendentes\n"
        "/manutencao on/off - modo manutenção"
    )

    update.message.reply_text(txt, parse_mode=ParseMode.MARKDOWN)

# ===================== TAREFAS E MINIGAMES =====================

def task_button(update: Update, context: CallbackContext):
    query = update.callback_query
    query.answer()

    if blocked_by_maintenance(update):
        return ConversationHandler.END

    tg_id = query.from_user.id
    user = get_user(tg_id)

    if not user:
        query.message.reply_text("Use /start primeiro.")
        return ConversationHandler.END

    if user["banned"]:
        query.message.reply_text("Sua conta está bloqueada.")
        return ConversationHandler.END

    task_id = int(query.data.split("_")[1])

    conn = db()
    t = conn.execute("SELECT * FROM tasks WHERE id=? AND active=1", (task_id,)).fetchone()
    conn.close()

    if not t:
        query.message.reply_text("Tarefa não encontrada.")
        return ConversationHandler.END

    if t["type"] == "rps":
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🪨 Pedra", callback_data=f"rps_{task_id}_rock"),
                InlineKeyboardButton("📄 Papel", callback_data=f"rps_{task_id}_paper"),
                InlineKeyboardButton("✂️ Tesoura", callback_data=f"rps_{task_id}_scissors"),
            ]
        ])

        query.message.reply_text("🎮 Escolha:", reply_markup=kb)
        return ConversationHandler.END

    if t["type"] == "quiz":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Telegram", callback_data=f"quiz_{task_id}_ok")],
            [InlineKeyboardButton("Geladeira", callback_data=f"quiz_{task_id}_wrong")],
            [InlineKeyboardButton("Caderno", callback_data=f"quiz_{task_id}_wrong2")],
        ])

        query.message.reply_text("🧠 Quiz: este bot funciona em qual aplicativo?", reply_markup=kb)
        return ConversationHandler.END

    user_task_wait[tg_id] = task_id

    query.message.reply_text(
        f"📝 *{t['title']}*\n\n{t['description']}\n\n"
        "Envie o print ou texto comprovando que concluiu a tarefa.",
        parse_mode=ParseMode.MARKDOWN,
    )

    return WAIT_TASK_PROOF


def receive_task_proof(update: Update, context: CallbackContext):
    tg_id = update.effective_user.id
    user = get_user(tg_id)

    if not user:
        update.message.reply_text("Use /start primeiro.")
        return ConversationHandler.END

    task_id = user_task_wait.pop(tg_id, None)

    if not task_id:
        update.message.reply_text("Nenhuma tarefa aguardando print.")
        return ConversationHandler.END

    proof = ""
    photo_id = None

    if update.message.photo:
        photo_id = update.message.photo[-1].file_id
        proof = f"PHOTO:{photo_id}"
    else:
        proof = update.message.text or ""

    conn = db()
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO task_submissions (user_id, task_id, proof, status) VALUES (?, ?, ?, 'pending')",
        (user["id"], task_id, proof),
    )

    submission_id = cur.lastrowid
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    conn.commit()
    conn.close()

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Aprovar", callback_data=f"approve_task_{submission_id}"),
            InlineKeyboardButton("❌ Recusar", callback_data=f"reject_task_{submission_id}"),
        ]
    ])

    caption = (
        "📥 *Nova tarefa enviada*\n\n"
        f"Envio ID: `{submission_id}`\n"
        f"Usuário: *{user['name']}* (@{user['username'] or 'sem_username'})\n"
        f"ID usuário: `{user['id']}`\n"
        f"Tarefa: *{task['title']}*\n"
        f"Recompensa: *{task['points']} pontos*"
    )

    notify_admins(context.bot, caption, photo_file_id=photo_id, reply_markup=kb)

    update.message.reply_text("✅ Prova enviada. Aguarde a confirmação do admin.")
    return ConversationHandler.END


def rps_result(update: Update, context: CallbackContext):
    query = update.callback_query
    query.answer()

    if blocked_by_maintenance(update):
        return

    _, task_id, choice = query.data.split("_")
    task_id = int(task_id)

    user = get_user(query.from_user.id)

    if not user:
        query.message.reply_text("Use /start primeiro.")
        return

    bot_choice = random.choice(["rock", "paper", "scissors"])
    names = {"rock": "Pedra", "paper": "Papel", "scissors": "Tesoura"}

    win = (
        (choice == "rock" and bot_choice == "scissors")
        or (choice == "paper" and bot_choice == "rock")
        or (choice == "scissors" and bot_choice == "paper")
    )

    conn = db()
    t = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    points = 0
    result = "😐 Empate."

    if choice == bot_choice:
        points = 1
    elif win:
        points = t["points"]
        result = "🎉 Você venceu."
    else:
        result = "😢 Você perdeu."

    conn.execute("UPDATE users SET points = points + ?, xp = xp + ? WHERE id=?", (points, points, user["id"]))
    conn.commit()
    conn.close()

    query.message.reply_text(
        f"{result}\nVocê: {names[choice]}\nBot: {names[bot_choice]}\n\n+{points} pontos"
    )


def quiz_result(update: Update, context: CallbackContext):
    query = update.callback_query
    query.answer()

    if blocked_by_maintenance(update):
        return

    _, task_id, answer = query.data.split("_")
    task_id = int(task_id)

    user = get_user(query.from_user.id)

    if not user:
        query.message.reply_text("Use /start primeiro.")
        return

    conn = db()
    t = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    points = t["points"] if answer == "ok" else 0

    conn.execute("UPDATE users SET points = points + ?, xp = xp + ? WHERE id=?", (points, points, user["id"]))
    conn.commit()
    conn.close()

    if answer == "ok":
        query.message.reply_text(f"✅ Resposta certa. +{points} pontos.")
    else:
        query.message.reply_text("❌ Resposta errada. +0 pontos.")

# ===================== SAQUE =====================

def sacar(update: Update, context: CallbackContext):
    user = ensure_user(update)

    if blocked_by_maintenance(update):
        return ConversationHandler.END

    if user["banned"]:
        update.message.reply_text("Sua conta está bloqueada.")
        return ConversationHandler.END

    value = points_to_reais(user["points"])

    if value < MIN_WITHDRAW_REAIS:
        update.message.reply_text(
            f"Você tem {user['points']} pontos = {money(value)}.\n"
            f"O mínimo para saque é {money(MIN_WITHDRAW_REAIS)} = {min_withdraw_points()} pontos."
        )
        return ConversationHandler.END

    user_withdraw[user["telegram_id"]] = {
        "points": user["points"],
        "amount": value,
    }

    update.message.reply_text(
        f"💸 Você pode solicitar saque de até *{money(value)}*.\n\n"
        f"Taxa administrativa: *{money(TAXA_SAQUE_REAIS)}*\n"
        f"Chave Pix da taxa: `{PIX_TAXA}`\n\n"
        "Agora envie sua chave Pix para receber o saque.",
        parse_mode=ParseMode.MARKDOWN,
    )

    return WAIT_WITHDRAW_PIX


def withdraw_pix(update: Update, context: CallbackContext):
    tg_id = update.effective_user.id

    if tg_id not in user_withdraw:
        update.message.reply_text("Solicitação perdida. Use /sacar de novo.")
        return ConversationHandler.END

    user_withdraw[tg_id]["pix_key"] = update.message.text.strip()

    kb = ReplyKeyboardMarkup(
        [["CPF", "Telefone"], ["E-mail", "Aleatória"]],
        one_time_keyboard=True,
        resize_keyboard=True,
    )

    update.message.reply_text("Qual é o tipo da chave Pix?", reply_markup=kb)
    return WAIT_WITHDRAW_TYPE


def withdraw_type(update: Update, context: CallbackContext):
    tg_id = update.effective_user.id
    user_withdraw[tg_id]["pix_type"] = update.message.text.strip()

    update.message.reply_text(
        f"Agora envie o comprovante da taxa de {money(TAXA_SAQUE_REAIS)} para a chave `{PIX_TAXA}`.\n\n"
        "Pode ser print/foto ou digite: Já paguei",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=ReplyKeyboardRemove(),
    )

    return WAIT_WITHDRAW_PROOF


def withdraw_proof(update: Update, context: CallbackContext):
    tg_id = update.effective_user.id
    user = get_user(tg_id)
    data = user_withdraw.pop(tg_id, None)

    if not data or not user:
        update.message.reply_text("Erro na solicitação. Use /sacar de novo.")
        return ConversationHandler.END

    photo_id = None

    if update.message.photo:
        photo_id = update.message.photo[-1].file_id
        proof = f"PHOTO:{photo_id}"
    else:
        proof = update.message.text or ""

    conn = db()
    cur = conn.cursor()

    cur.execute(
        """
        INSERT INTO withdrawals (user_id, points, amount, pix_key, pix_type, proof, status)
        VALUES (?, ?, ?, ?, ?, ?, 'pending')
        """,
        (user["id"], data["points"], data["amount"], data["pix_key"], data["pix_type"], proof),
    )

    wid = cur.lastrowid

    conn.execute("UPDATE users SET points = 0 WHERE id=?", (user["id"],))
    conn.commit()
    conn.close()

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Aprovar saque", callback_data=f"approve_withdraw_{wid}"),
            InlineKeyboardButton("❌ Recusar saque", callback_data=f"reject_withdraw_{wid}"),
        ]
    ])

    caption = (
        "💸 *Novo saque solicitado*\n\n"
        f"Saque ID: `{wid}`\n"
        f"Usuário: *{user['name']}* (@{user['username'] or 'sem_username'})\n"
        f"ID usuário: `{user['id']}`\n"
        f"Pontos: *{data['points']}*\n"
        f"Valor: *{money(data['amount'])}*\n"
        f"Pix: `{data['pix_key']}` ({data['pix_type']})"
    )

    notify_admins(context.bot, caption, photo_file_id=photo_id, reply_markup=kb)

    update.message.reply_text("✅ Pedido de saque enviado. Aguarde análise do admin.")
    return ConversationHandler.END

# ===================== ADMIN =====================

def admin(update: Update, context: CallbackContext):
    update.message.reply_text("👑 Usuário admin:")
    return WAIT_ADMIN_USER


def admin_user(update: Update, context: CallbackContext):
    context.user_data["admin_user"] = update.message.text.strip()
    update.message.reply_text("🔐 Senha admin:")
    return WAIT_ADMIN_PASS


def admin_pass(update: Update, context: CallbackContext):
    username = context.user_data.get("admin_user")
    password = update.message.text.strip()

    if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
        chat_id = update.effective_chat.id
        admin_sessions.add(chat_id)
        save_admin_id(chat_id)
        log_action("admin_login", f"telegram_id={chat_id}")

        update.message.reply_text("✅ Login admin confirmado.", reply_markup=admin_keyboard())
        return ConversationHandler.END

    update.message.reply_text("❌ Login ou senha incorretos.")
    return ConversationHandler.END


def logout(update: Update, context: CallbackContext):
    admin_sessions.discard(update.effective_chat.id)
    update.message.reply_text("Você saiu do painel admin.")


def require_admin(update: Update) -> bool:
    if not is_admin_chat(update.effective_chat.id):
        if update.message:
            update.message.reply_text("Acesso negado. Use /admin primeiro.")
        elif update.callback_query:
            update.callback_query.answer("Acesso negado.", show_alert=True)

        return False

    return True


def painel(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    update.message.reply_text("👑 *Painel Admin*", parse_mode=ParseMode.MARKDOWN, reply_markup=admin_keyboard())


def usuarios(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    send_users(update.message)


def send_users(target):
    conn = db()
    rows = conn.execute("SELECT * FROM users ORDER BY id DESC LIMIT 30").fetchall()
    conn.close()

    if not rows:
        target.reply_text("Nenhum usuário.")
        return

    txt = "👥 *Usuários*\n\n"

    for u in rows:
        status = "🚫" if u["banned"] else "✅"
        txt += f"{status} `{u['id']}` • {u['name']} • {u['points']} pts • @{u['username'] or 'sem'}\n"

    target.reply_text(txt, parse_mode=ParseMode.MARKDOWN)


def addpontos(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    if len(context.args) != 2 or not context.args[0].isdigit() or not context.args[1].lstrip("-").isdigit():
        update.message.reply_text("Uso: /addpontos ID QUANTIDADE")
        return

    uid = int(context.args[0])
    qtd = int(context.args[1])

    conn = db()
    user = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    if not user:
        conn.close()
        update.message.reply_text("Usuário não encontrado.")
        return

    conn.execute("UPDATE users SET points = points + ? WHERE id=?", (qtd, uid))
    conn.commit()
    conn.close()

    try:
        context.bot.send_message(user["telegram_id"], f"✅ Admin adicionou {qtd} pontos na sua conta.")
    except Exception:
        pass

    log_action("add_points", f"admin={update.effective_chat.id}; user={uid}; qtd={qtd}")
    update.message.reply_text(f"✅ {qtd} pontos adicionados ao usuário {uid}.")


def removerpontos(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    if len(context.args) != 2 or not context.args[0].isdigit() or not context.args[1].isdigit():
        update.message.reply_text("Uso: /removerpontos ID QUANTIDADE")
        return

    uid = int(context.args[0])
    qtd = int(context.args[1])

    conn = db()
    user = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    if not user:
        conn.close()
        update.message.reply_text("Usuário não encontrado.")
        return

    conn.execute("UPDATE users SET points = MAX(points - ?, 0) WHERE id=?", (qtd, uid))
    conn.commit()
    conn.close()

    log_action("remove_points", f"admin={update.effective_chat.id}; user={uid}; qtd={qtd}")
    update.message.reply_text(f"✅ {qtd} pontos removidos do usuário {uid}.")


def banir(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    if len(context.args) != 1 or not context.args[0].isdigit():
        update.message.reply_text("Uso: /banir ID")
        return

    uid = int(context.args[0])

    conn = db()
    conn.execute("UPDATE users SET banned=1 WHERE id=?", (uid,))
    conn.commit()
    conn.close()

    update.message.reply_text(f"🚫 Usuário {uid} banido.")


def desbanir(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    if len(context.args) != 1 or not context.args[0].isdigit():
        update.message.reply_text("Uso: /desbanir ID")
        return

    uid = int(context.args[0])

    conn = db()
    conn.execute("UPDATE users SET banned=0 WHERE id=?", (uid,))
    conn.commit()
    conn.close()

    update.message.reply_text(f"✅ Usuário {uid} desbloqueado.")


def avisar(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    text = " ".join(context.args).strip()

    if not text:
        update.message.reply_text("Uso: /avisar mensagem")
        return

    conn = db()
    rows = conn.execute("SELECT telegram_id FROM users WHERE banned=0").fetchall()
    conn.close()

    sent = 0

    for r in rows:
        try:
            context.bot.send_message(
                r["telegram_id"],
                f"📢 *Aviso do admin*\n\n{text}",
                parse_mode=ParseMode.MARKDOWN,
            )
            sent += 1
        except Exception:
            pass

    update.message.reply_text(f"✅ Aviso enviado para {sent} usuários.")


def msg_user(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    if len(context.args) < 2 or not context.args[0].isdigit():
        update.message.reply_text("Uso: /msg ID mensagem")
        return

    uid = int(context.args[0])
    text = " ".join(context.args[1:])

    user = get_user_by_id(uid)

    if not user:
        update.message.reply_text("Usuário não encontrado.")
        return

    try:
        context.bot.send_message(
            user["telegram_id"],
            f"📩 *Mensagem do admin*\n\n{text}",
            parse_mode=ParseMode.MARKDOWN,
        )
        update.message.reply_text("✅ Mensagem enviada.")
    except Exception as e:
        update.message.reply_text(f"Erro ao enviar: {e}")


def manutencao(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    if not context.args:
        status = get_setting("maintenance", "off")
        update.message.reply_text(f"Modo manutenção: {status}\nUso: /manutencao on ou /manutencao off")
        return

    arg = context.args[0].lower()

    if arg in ("on", "ligar", "ativo"):
        set_setting("maintenance", "on")
        update.message.reply_text("🚧 Modo manutenção ativado.")
    elif arg in ("off", "desligar", "desativo"):
        set_setting("maintenance", "off")
        update.message.reply_text("✅ Modo manutenção desativado.")
    else:
        update.message.reply_text("Uso: /manutencao on ou /manutencao off")


def pendentes(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    send_pending_tasks(update.message)


def send_pending_tasks(target):
    conn = db()
    rows = conn.execute("""
        SELECT s.*, u.name, u.username, t.title, t.points
        FROM task_submissions s
        JOIN users u ON u.id=s.user_id
        JOIN tasks t ON t.id=s.task_id
        WHERE s.status='pending'
        ORDER BY s.id DESC
        LIMIT 20
    """).fetchall()
    conn.close()

    if not rows:
        target.reply_text("Nenhuma tarefa pendente.")
        return

    for r in rows:
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Aprovar", callback_data=f"approve_task_{r['id']}"),
            InlineKeyboardButton("❌ Recusar", callback_data=f"reject_task_{r['id']}"),
        ]])

        txt = (
            "📥 *Tarefa pendente*\n\n"
            f"Envio ID: `{r['id']}`\n"
            f"Usuário: *{r['name']}* (@{r['username'] or 'sem_username'})\n"
            f"Tarefa: *{r['title']}*\n"
            f"Recompensa: *{r['points']} pontos*\n"
            f"Prova: `{r['proof'][:80] if r['proof'] else 'sem prova'}`"
        )

        target.reply_text(txt, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)


def saques(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    send_withdrawals(update.message)


def send_withdrawals(target):
    conn = db()
    rows = conn.execute("""
        SELECT w.*, u.name, u.username
        FROM withdrawals w
        JOIN users u ON u.id=w.user_id
        WHERE w.status='pending'
        ORDER BY w.id DESC
        LIMIT 20
    """).fetchall()
    conn.close()

    if not rows:
        target.reply_text("Nenhum saque pendente.")
        return

    for r in rows:
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Aprovar", callback_data=f"approve_withdraw_{r['id']}"),
            InlineKeyboardButton("❌ Recusar", callback_data=f"reject_withdraw_{r['id']}"),
        ]])

        txt = (
            "💸 *Saque pendente*\n\n"
            f"Saque ID: `{r['id']}`\n"
            f"Usuário: *{r['name']}* (@{r['username'] or 'sem_username'})\n"
            f"Valor: *{money(r['amount'])}*\n"
            f"Pontos: *{r['points']}*\n"
            f"Pix: `{r['pix_key']}` ({r['pix_type']})\n"
            f"Prova: `{r['proof'][:80] if r['proof'] else 'sem prova'}`"
        )

        target.reply_text(txt, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)


def criartarefa(update: Update, context: CallbackContext):
    if not require_admin(update):
        return

    raw = " ".join(context.args)
    parts = [p.strip() for p in raw.split("|")]

    if len(parts) != 3 or not parts[0].isdigit():
        update.message.reply_text("Uso:\n/criartarefa PONTOS | TÍTULO | DESCRIÇÃO")
        return

    points = int(parts[0])
    title = parts[1]
    desc = parts[2]

    conn = db()
    conn.execute(
        "INSERT INTO tasks (title, description, points, type, active) VALUES (?, ?, ?, 'manual', 1)",
        (title, desc, points),
    )
    conn.commit()
    conn.close()

    update.message.reply_text(f"✅ Tarefa criada: {title} ({points} pts)")

# ===================== CALLBACKS =====================

def callback_router(update: Update, context: CallbackContext):
    query = update.callback_query
    data = query.data
    query.answer()

    if data == "menu_profile":
        user = get_user(query.from_user.id)
        if user:
            send_profile(query.message, user)
        return

    if data == "menu_balance":
        user = get_user(query.from_user.id)
        if user:
            query.message.reply_text(f"💰 {user['points']} pontos = {money(points_to_reais(user['points']))}")
        return

    if data == "menu_tasks":
        send_tasks(query.message)
        return

    if data == "menu_ranking":
        send_ranking(query.message)
        return

    if data == "menu_invite":
        user = get_user(query.from_user.id)
        if user:
            bot_username = context.bot.username
            link = f"https://t.me/{bot_username}?start={user['referral_code']}"
            query.message.reply_text(
                f"📨 Código: `{user['referral_code']}`\nLink: {link}",
                parse_mode=ParseMode.MARKDOWN,
            )
        return

    if data == "menu_games":
        query.message.reply_text("🎮 Abra /tarefas e escolha Pedra, Papel e Tesoura ou Quiz.")
        return

    if data == "menu_withdraw":
        query.message.reply_text("Digite /sacar para começar o saque.")
        return

    if data == "menu_support":
        user_support_wait.add(query.from_user.id)
        query.message.reply_text("🆘 Escreva sua dúvida em uma mensagem.")
        return

    if data.startswith("admin_"):
        if not is_admin_chat(query.message.chat_id):
            query.message.reply_text("Acesso negado. Use /admin.")
            return

        if data == "admin_users":
            send_users(query.message)
        elif data == "admin_withdrawals":
            send_withdrawals(query.message)
        elif data == "admin_pending_tasks":
            send_pending_tasks(query.message)
        elif data == "admin_tasks":
            conn = db()
            rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT 20").fetchall()
            conn.close()

            txt = "📋 *Tarefas*\n\n"

            for t in rows:
                status = "✅" if t["active"] else "❌"
                txt += f"{status} `{t['id']}` • {t['title']} • {t['points']} pts • {t['type']}\n"

            query.message.reply_text(txt, parse_mode=ParseMode.MARKDOWN)
        elif data == "admin_maint_on":
            set_setting("maintenance", "on")
            query.message.reply_text("🚧 Manutenção ativada.")
        elif data == "admin_maint_off":
            set_setting("maintenance", "off")
            query.message.reply_text("✅ Manutenção desativada.")
        elif data == "admin_stats":
            send_stats(query.message)
        elif data == "admin_logs":
            send_logs(query.message)

        return

    if data.startswith("approve_task_") or data.startswith("reject_task_"):
        if not is_admin_chat(query.message.chat_id):
            query.message.reply_text("Acesso negado. Use /admin.")
            return

        sid = int(data.split("_")[-1])
        approve = data.startswith("approve")

        conn = db()
        row = conn.execute("""
            SELECT s.*, u.telegram_id, u.name, t.points, t.title
            FROM task_submissions s
            JOIN users u ON u.id=s.user_id
            JOIN tasks t ON t.id=s.task_id
            WHERE s.id=?
        """, (sid,)).fetchone()

        if not row or row["status"] != "pending":
            conn.close()
            query.message.reply_text("Essa tarefa já foi analisada ou não existe.")
            return

        if approve:
            conn.execute(
                "UPDATE users SET points = points + ?, xp = xp + ? WHERE id=?",
                (row["points"], row["points"], row["user_id"]),
            )
            conn.execute(
                "UPDATE task_submissions SET status='approved', reviewed_at=CURRENT_TIMESTAMP, reviewed_by=? WHERE id=?",
                (query.message.chat_id, sid),
            )
            conn.commit()
            conn.close()

            try:
                context.bot.send_message(
                    row["telegram_id"],
                    f"✅ Sua tarefa '{row['title']}' foi aprovada. +{row['points']} pontos.",
                )
            except Exception:
                pass

            query.message.reply_text(f"✅ Tarefa {sid} aprovada.")
        else:
            conn.execute(
                "UPDATE task_submissions SET status='rejected', reviewed_at=CURRENT_TIMESTAMP, reviewed_by=? WHERE id=?",
                (query.message.chat_id, sid),
            )
            conn.commit()
            conn.close()

            try:
                context.bot.send_message(row["telegram_id"], f"❌ Sua tarefa '{row['title']}' foi recusada.")
            except Exception:
                pass

            query.message.reply_text(f"❌ Tarefa {sid} recusada.")

        return

    if data.startswith("approve_withdraw_") or data.startswith("reject_withdraw_"):
        if not is_admin_chat(query.message.chat_id):
            query.message.reply_text("Acesso negado. Use /admin.")
            return

        wid = int(data.split("_")[-1])
        approve = data.startswith("approve")

        conn = db()
        row = conn.execute("""
            SELECT w.*, u.telegram_id, u.name
            FROM withdrawals w
            JOIN users u ON u.id=w.user_id
            WHERE w.id=?
        """, (wid,)).fetchone()

        if not row or row["status"] != "pending":
            conn.close()
            query.message.reply_text("Esse saque já foi analisado ou não existe.")
            return

        if approve:
            conn.execute(
                "UPDATE withdrawals SET status='approved', reviewed_at=CURRENT_TIMESTAMP, reviewed_by=? WHERE id=?",
                (query.message.chat_id, wid),
            )
            conn.commit()
            conn.close()

            try:
                context.bot.send_message(row["telegram_id"], f"✅ Seu saque de {money(row['amount'])} foi aprovado.")
            except Exception:
                pass

            query.message.reply_text(f"✅ Saque {wid} aprovado.")
        else:
            conn.execute(
                "UPDATE withdrawals SET status='rejected', reviewed_at=CURRENT_TIMESTAMP, reviewed_by=? WHERE id=?",
                (query.message.chat_id, wid),
            )
            conn.execute("UPDATE users SET points = points + ? WHERE id=?", (row["points"], row["user_id"]))
            conn.commit()
            conn.close()

            try:
                context.bot.send_message(
                    row["telegram_id"],
                    f"❌ Seu saque foi recusado. Seus {row['points']} pontos foram devolvidos.",
                )
            except Exception:
                pass

            query.message.reply_text(f"❌ Saque {wid} recusado e pontos devolvidos.")

        return


def send_stats(target):
    conn = db()
    users = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    tasks = conn.execute("SELECT COUNT(*) c FROM task_submissions").fetchone()["c"]
    pending_tasks = conn.execute("SELECT COUNT(*) c FROM task_submissions WHERE status='pending'").fetchone()["c"]
    pending_withdraw = conn.execute("SELECT COUNT(*) c FROM withdrawals WHERE status='pending'").fetchone()["c"]
    total_points = conn.execute("SELECT COALESCE(SUM(points), 0) s FROM users").fetchone()["s"]
    conn.close()

    target.reply_text(
        "📊 *Estatísticas*\n\n"
        f"Usuários: *{users}*\n"
        f"Envios de tarefas: *{tasks}*\n"
        f"Tarefas pendentes: *{pending_tasks}*\n"
        f"Saques pendentes: *{pending_withdraw}*\n"
        f"Pontos em contas: *{total_points}*",
        parse_mode=ParseMode.MARKDOWN,
    )


def send_logs(target):
    conn = db()
    rows = conn.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 10").fetchall()
    conn.close()

    if not rows:
        target.reply_text("Sem logs.")
        return

    txt = "🧾 *Últimos logs*\n\n"

    for r in rows:
        txt += f"`{r['id']}` • {r['action']} • {r['created_at']}\n"

    target.reply_text(txt, parse_mode=ParseMode.MARKDOWN)

# ===================== SUPORTE =====================

def support_message(update: Update, context: CallbackContext):
    if update.effective_user.id not in user_support_wait:
        return

    user_support_wait.discard(update.effective_user.id)
    user = ensure_user(update)
    text = update.message.text or ""

    notify_admins(
        context.bot,
        "🆘 *Novo suporte*\n\n"
        f"Usuário: *{user['name']}* (@{user['username'] or 'sem_username'})\n"
        f"ID: `{user['id']}`\n\n"
        f"Mensagem:\n{text}",
    )

    update.message.reply_text("✅ Sua mensagem foi enviada ao suporte.")

# ===================== MAIN =====================

def main():
    if BOT_TOKEN == "COLOQUE_SEU_TOKEN_AQUI":
        print("ERRO: coloque seu token em BOT_TOKEN ou variável TELEGRAM_BOT_TOKEN.")
        return

    init_db()
    seed_tasks()

    updater = Updater(BOT_TOKEN, use_context=True)
    dp = updater.dispatcher

    admin_conv = ConversationHandler(
        entry_points=[CommandHandler("admin", admin)],
        states={
            WAIT_ADMIN_USER: [MessageHandler(Filters.text & ~Filters.command, admin_user)],
            WAIT_ADMIN_PASS: [MessageHandler(Filters.text & ~Filters.command, admin_pass)],
        },
        fallbacks=[],
    )

    task_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(task_button, pattern=r"^task_\d+$")],
        states={
            WAIT_TASK_PROOF: [MessageHandler(Filters.text | Filters.photo, receive_task_proof)],
        },
        fallbacks=[],
        allow_reentry=True,
    )

    withdraw_conv = ConversationHandler(
        entry_points=[CommandHandler("sacar", sacar)],
        states={
            WAIT_WITHDRAW_PIX: [MessageHandler(Filters.text & ~Filters.command, withdraw_pix)],
            WAIT_WITHDRAW_TYPE: [MessageHandler(Filters.text & ~Filters.command, withdraw_type)],
            WAIT_WITHDRAW_PROOF: [MessageHandler(Filters.text | Filters.photo, withdraw_proof)],
        },
        fallbacks=[],
        allow_reentry=True,
    )

    dp.add_handler(CommandHandler("start", start))
    dp.add_handler(CommandHandler("menu", menu))
    dp.add_handler(CommandHandler("perfil", perfil))
    dp.add_handler(CommandHandler("saldo", saldo))
    dp.add_handler(CommandHandler("tarefas", tarefas))
    dp.add_handler(CommandHandler("ranking", ranking))
    dp.add_handler(CommandHandler("convite", convite))
    dp.add_handler(CommandHandler("ajuda", help_cmd))

    dp.add_handler(admin_conv)
    dp.add_handler(task_conv)
    dp.add_handler(withdraw_conv)

    dp.add_handler(CommandHandler("painel", painel))
    dp.add_handler(CommandHandler("logout", logout))
    dp.add_handler(CommandHandler("usuarios", usuarios))
    dp.add_handler(CommandHandler("addpontos", addpontos))
    dp.add_handler(CommandHandler("removerpontos", removerpontos))
    dp.add_handler(CommandHandler("banir", banir))
    dp.add_handler(CommandHandler("desbanir", desbanir))
    dp.add_handler(CommandHandler("avisar", avisar))
    dp.add_handler(CommandHandler("msg", msg_user))
    dp.add_handler(CommandHandler("manutencao", manutencao))
    dp.add_handler(CommandHandler("pendentes", pendentes))
    dp.add_handler(CommandHandler("saques", saques))
    dp.add_handler(CommandHandler("criartarefa", criartarefa))

    dp.add_handler(CallbackQueryHandler(rps_result, pattern=r"^rps_\d+_(rock|paper|scissors)$"))
    dp.add_handler(CallbackQueryHandler(quiz_result, pattern=r"^quiz_\d+_"))
    dp.add_handler(CallbackQueryHandler(callback_router))

    dp.add_handler(MessageHandler(Filters.text & ~Filters.command, support_message))

    updater.start_polling()
    print("Bot TaskPay V2 iniciado.")
    updater.idle()


if __name__ == "__main__":
    main()
