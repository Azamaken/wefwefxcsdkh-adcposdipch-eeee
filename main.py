import asyncio
import html
import logging
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ChosenInlineResult,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Message,
    User,
)

# =========================================================
# CONFIG
# =========================================================
BOT_TOKEN = "8762692640:AAFlqC9IJzSeusoiouU6cAsD4r1OaTmaAQU"
ADMIN_ID = 7528568061  # свой telegram id
DB_PATH = "shell_xo.db"

DEFAULT_WIN_POINTS = 3
DEFAULT_DRAW_POINTS = 1

logging.basicConfig(level=logging.INFO)

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher()

# =========================================================
# TEMP STATES
# =========================================================
broadcast_drafts: dict[int, dict] = {}
broadcast_waiting: dict[int, str] = {}

channel_waiting: dict[int, str] = {}
channel_drafts: dict[int, dict] = {}

pending_dm_actions: dict[int, str] = {}  # profile / top


# =========================================================
# DATABASE
# =========================================================
class Database:
    def __init__(self, path: str):
        self.path = path
        self._init_db()

    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with closing(self.connect()) as conn:
            cur = conn.cursor()

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    username TEXT,
                    points INTEGER NOT NULL DEFAULT 0,
                    wins INTEGER NOT NULL DEFAULT 0,
                    losses INTEGER NOT NULL DEFAULT 0,
                    draws INTEGER NOT NULL DEFAULT 0,
                    total_games INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS games_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id TEXT NOT NULL,
                    player_x_id INTEGER NOT NULL,
                    player_o_id INTEGER NOT NULL,
                    winner TEXT NOT NULL,
                    finished_at TEXT NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS required_channels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    channel_url TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )

            columns = [row["name"] for row in cur.execute("PRAGMA table_info(required_channels)").fetchall()]
            if "channel_url" not in columns:
                cur.execute("ALTER TABLE required_channels ADD COLUMN channel_url TEXT")

            defaults = {
                "win_points": str(DEFAULT_WIN_POINTS),
                "draw_points": str(DEFAULT_DRAW_POINTS),
                "bot_enabled": "1",
            }

            for key, value in defaults.items():
                cur.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

            conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with closing(self.connect()) as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str):
        with closing(self.connect()) as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
            conn.commit()

    def ensure_user(self, user: User):
        now = datetime.utcnow().isoformat()
        full_name = user.full_name or str(user.id)
        username = user.username

        with closing(self.connect()) as conn:
            row = conn.execute(
                "SELECT user_id FROM users WHERE user_id = ?",
                (user.id,),
            ).fetchone()

            if row:
                conn.execute(
                    """
                    UPDATE users
                    SET full_name = ?, username = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (full_name, username, now, user.id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, full_name, username,
                        points, wins, losses, draws, total_games,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?, ?)
                    """,
                    (user.id, full_name, username, now, now),
                )

            conn.commit()

    def get_user_stats(self, user_id: int):
        with closing(self.connect()) as conn:
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()

    def add_result(self, game_id: str, player_x_id: int, player_o_id: int, winner: str):
        now = datetime.utcnow().isoformat()
        win_points = int(self.get_setting("win_points", str(DEFAULT_WIN_POINTS)))
        draw_points = int(self.get_setting("draw_points", str(DEFAULT_DRAW_POINTS)))

        with closing(self.connect()) as conn:
            conn.execute(
                """
                INSERT INTO games_history (game_id, player_x_id, player_o_id, winner, finished_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (game_id, player_x_id, player_o_id, winner, now),
            )

            conn.execute(
                "UPDATE users SET total_games = total_games + 1, updated_at = ? WHERE user_id = ?",
                (now, player_x_id),
            )
            conn.execute(
                "UPDATE users SET total_games = total_games + 1, updated_at = ? WHERE user_id = ?",
                (now, player_o_id),
            )

            if winner == "draw":
                conn.execute(
                    """
                    UPDATE users
                    SET draws = draws + 1, points = points + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (draw_points, now, player_x_id),
                )
                conn.execute(
                    """
                    UPDATE users
                    SET draws = draws + 1, points = points + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (draw_points, now, player_o_id),
                )

            elif winner == "X":
                conn.execute(
                    """
                    UPDATE users
                    SET wins = wins + 1, points = points + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (win_points, now, player_x_id),
                )
                conn.execute(
                    """
                    UPDATE users
                    SET losses = losses + 1, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (now, player_o_id),
                )

            elif winner == "O":
                conn.execute(
                    """
                    UPDATE users
                    SET wins = wins + 1, points = points + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (win_points, now, player_o_id),
                )
                conn.execute(
                    """
                    UPDATE users
                    SET losses = losses + 1, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (now, player_x_id),
                )

            conn.commit()

    def top_players(self, limit: int = 10):
        with closing(self.connect()) as conn:
            return conn.execute(
                """
                SELECT * FROM users
                ORDER BY points DESC, wins DESC, draws DESC, total_games DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def global_stats(self):
        with closing(self.connect()) as conn:
            users_count = conn.execute(
                "SELECT COUNT(*) AS c FROM users"
            ).fetchone()["c"]
            games_count = conn.execute(
                "SELECT COUNT(*) AS c FROM games_history"
            ).fetchone()["c"]

            return {
                "users": users_count,
                "games": games_count,
            }

    def all_user_ids(self) -> list[int]:
        with closing(self.connect()) as conn:
            rows = conn.execute("SELECT user_id FROM users").fetchall()
            return [row["user_id"] for row in rows]

    def add_required_channel(self, channel_id: str, title: str, channel_url: str):
        with closing(self.connect()) as conn:
            conn.execute(
                """
                INSERT INTO required_channels (channel_id, title, channel_url, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (channel_id, title, channel_url, datetime.utcnow().isoformat()),
            )
            conn.commit()

    def get_required_channels(self):
        with closing(self.connect()) as conn:
            return conn.execute(
                "SELECT * FROM required_channels ORDER BY id DESC"
            ).fetchall()

    def delete_required_channel(self, channel_db_id: int):
        with closing(self.connect()) as conn:
            conn.execute(
                "DELETE FROM required_channels WHERE id = ?",
                (channel_db_id,),
            )
            conn.commit()


db = Database(DB_PATH)


# =========================================================
# GAME MODEL
# =========================================================
@dataclass
class Game:
    game_id: str
    creator_id: int
    creator_name: str
    player_x_id: int
    player_x_name: str
    player_o_id: Optional[int] = None
    player_o_name: Optional[str] = None
    board: list[str] = field(default_factory=lambda: [" "] * 9)
    turn: str = "X"
    status: str = "waiting"   # waiting / playing / finished
    winner: Optional[str] = None   # X / O / draw
    inline_message_id: Optional[str] = None
    result_saved: bool = False


games: dict[str, Game] = {}


# =========================================================
# HELPERS
# =========================================================
def esc(text: str) -> str:
    return html.escape(text or "")


def short_name(user: User) -> str:
    name = user.full_name.strip() if user.full_name else str(user.id)
    return esc(name)


def mention(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{esc(name)}</a>'


def btn(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def make_game_id() -> str:
    return secrets.token_hex(4)


def cell_text(value: str) -> str:
    if value == "X":
        return "❌"
    if value == "O":
        return "⭕"
    return "⬜"


def check_winner(board: list[str]) -> Optional[str]:
    lines = [
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6),
    ]

    for a, b, c in lines:
        if board[a] != " " and board[a] == board[b] == board[c]:
            return board[a]

    if all(cell != " " for cell in board):
        return "draw"

    return None


def current_player_id(game: Game) -> Optional[int]:
    return game.player_x_id if game.turn == "X" else game.player_o_id


def current_player_mention(game: Game) -> str:
    if game.turn == "X":
        return mention(game.player_x_id, game.player_x_name)
    return mention(game.player_o_id, game.player_o_name or "Игрок 2")


def status_text(game: Game) -> str:
    x_line = f"❌ <b>X</b> — {mention(game.player_x_id, game.player_x_name)}"

    if game.player_o_id and game.player_o_name:
        o_line = f"⭕ <b>O</b> — {mention(game.player_o_id, game.player_o_name)}"
    else:
        o_line = "⭕ <b>O</b> — <i>ожидаем игрока...</i>"

    if game.status == "waiting":
        return (
            "🎮 <b>Крестики-нолики</b>\n\n"
            f"{x_line}\n"
            f"{o_line}\n\n"
            "⏳ Нажмите кнопку ниже, чтобы присоединиться"
        )

    if game.status == "playing":
        return (
            "🎮 <b>Крестики-нолики</b>\n\n"
            f"{x_line}\n"
            f"{o_line}\n\n"
            f"🚀 Сейчас ходит: {current_player_mention(game)}"
        )

    if game.winner == "draw":
        draw_points = db.get_setting("draw_points", str(DEFAULT_DRAW_POINTS))
        result_line = f"🤝 <b>Ничья</b>\n🎁 Оба получили по <b>{draw_points}</b> очк."
    elif game.winner == "X":
        win_points = db.get_setting("win_points", str(DEFAULT_WIN_POINTS))
        result_line = (
            f"🏆 Победил: {mention(game.player_x_id, game.player_x_name)}\n"
            f"⭐ Начислено: <b>+{win_points}</b> очк."
        )
    else:
        win_points = db.get_setting("win_points", str(DEFAULT_WIN_POINTS))
        result_line = (
            f"🏆 Победил: {mention(game.player_o_id, game.player_o_name or 'Игрок 2')}\n"
            f"⭐ Начислено: <b>+{win_points}</b> очк."
        )

    return (
        "🎮 <b>Крестики-нолики</b>\n\n"
        f"{x_line}\n"
        f"{o_line}\n\n"
        f"{result_line}"
    )


def game_keyboard(game: Game) -> InlineKeyboardMarkup:
    rows = []

    if game.status == "waiting":
        rows.append([
            InlineKeyboardButton(
                text="➕ Присоединиться",
                callback_data=f"ttt:join:{game.game_id}",
            )
        ])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    for row in range(3):
        line = []
        for col in range(3):
            idx = row * 3 + col
            value = game.board[idx]

            if game.status == "playing" and value == " ":
                cb = f"ttt:move:{game.game_id}:{idx}"
            else:
                cb = f"ttt:noop:{game.game_id}"

            line.append(
                InlineKeyboardButton(
                    text=cell_text(value),
                    callback_data=cb,
                )
            )
        rows.append(line)

    if game.status == "finished":
        rows.append([
            InlineKeyboardButton(
                text="🔄 Реванш",
                callback_data=f"ttt:rematch:{game.game_id}",
            )
        ])
        rows.append([
            InlineKeyboardButton(
                text="👤 Профиль",
                callback_data=f"ttt:profile:{game.game_id}",
            ),
            InlineKeyboardButton(
                text="🏆 Топ",
                callback_data=f"ttt:top:{game.game_id}",
            ),
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_menu(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [
            btn("👤 Профиль", "menu:profile"),
            btn("🏆 Топ", "menu:top"),
        ],
        [
            btn("ℹ️ Как играть", "menu:help"),
        ],
    ]

    if user_id == ADMIN_ID:
        rows.append([btn("🛠 Админка", "menu:admin")])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn("📈 Статистика", "admin:stats"),
                btn("🏆 Топ", "admin:top"),
            ],
            [
                btn("➕ Победа +1", "admin:win_inc"),
                btn("➖ Победа -1", "admin:win_dec"),
            ],
            [
                btn("➕ Ничья +1", "admin:draw_inc"),
                btn("➖ Ничья -1", "admin:draw_dec"),
            ],
            [
                btn("🟢/🔴 Вкл/Выкл бота", "admin:toggle"),
            ],
            [
                btn("📢 Каналы", "admin:channels"),
            ],
            [
                btn("📨 Рассылка", "admin:broadcast"),
            ],
            [
                btn("🔁 Обновить", "admin:refresh"),
            ],
        ]
    )


def channels_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("➕ Добавить канал", "channels:add")],
            [btn("🗑 Удалить канал", "channels:delete_menu")],
            [btn("📋 Список каналов", "channels:list")],
            [btn("⬅️ Назад", "channels:back_admin")],
        ]
    )


def channels_delete_keyboard() -> InlineKeyboardMarkup:
    rows = db.get_required_channels()
    keyboard = []

    for row in rows:
        keyboard.append([
            InlineKeyboardButton(
                text=f"🗑 {row['title']}",
                callback_data=f"channels:del:{row['id']}",
            )
        ])

    keyboard.append([btn("⬅️ Назад", "channels:menu")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def channels_text() -> str:
    rows = db.get_required_channels()
    if not rows:
        return (
            "📢 <b>Обязательные каналы</b>\n\n"
            "Список пуст.\n"
            "Добавь канал для проверки подписки."
        )

    lines = ["📢 <b>Обязательные каналы</b>\n"]
    for row in rows:
        url_part = f"\n  🔗 {esc(row['channel_url'])}" if row["channel_url"] else ""
        lines.append(
            f"• <b>{esc(row['title'])}</b>\n"
            f"  <code>{esc(row['channel_id'])}</code>{url_part}"
        )
    return "\n".join(lines)


def subscribe_required_keyboard(channels) -> InlineKeyboardMarkup:
    rows = []

    for row in channels:
        url = row["channel_url"]
        title = row["title"]

        if url:
            rows.append([
                InlineKeyboardButton(text=f"📢 {title}", url=url)
            ])

    rows.append([btn("✅ Проверить подписку", "check_sub")])
    rows.append([btn("⬅️ В меню", "back_to_menu")])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_text(user_id: int) -> str:
    row = db.get_user_stats(user_id)
    if not row:
        return "👤 Профиль пока пуст"

    username = f"@{row['username']}" if row["username"] else "без username"

    return (
        "👤 <b>Профиль игрока</b>\n\n"
        f"🆔 <code>{row['user_id']}</code>\n"
        f"📛 {esc(row['full_name'])}\n"
        f"🔗 {esc(username)}\n\n"
        f"⭐ Очки: <b>{row['points']}</b>\n"
        f"🏆 Победы: <b>{row['wins']}</b>\n"
        f"💀 Поражения: <b>{row['losses']}</b>\n"
        f"🤝 Ничьи: <b>{row['draws']}</b>\n"
        f"🎮 Игр: <b>{row['total_games']}</b>"
    )


def top_text() -> str:
    rows = db.top_players(10)
    if not rows:
        return "🏆 Топ пока пуст"

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["🏆 <b>Топ игроков</b>\n"]

    for i, row in enumerate(rows, start=1):
        badge = medals.get(i, f"{i}.")
        username = f" (@{row['username']})" if row["username"] else ""
        lines.append(
            f"{badge} {esc(row['full_name'])}{esc(username)} — "
            f"<b>{row['points']}</b>⭐ | {row['wins']}🏆"
        )

    return "\n".join(lines)


def admin_text() -> str:
    stats = db.global_stats()
    bot_enabled = db.get_setting("bot_enabled", "1")
    status = "включен" if bot_enabled == "1" else "выключен"

    return (
        "🛠 <b>Админ-панель</b>\n\n"
        f"👥 Пользователей: <b>{stats['users']}</b>\n"
        f"🎮 Игр сыграно: <b>{stats['games']}</b>\n"
        f"⭐ Очки за победу: <b>{db.get_setting('win_points', str(DEFAULT_WIN_POINTS))}</b>\n"
        f"🤝 Очки за ничью: <b>{db.get_setting('draw_points', str(DEFAULT_DRAW_POINTS))}</b>\n"
        f"📡 Бот сейчас: <b>{status}</b>"
    )


def broadcast_builder_keyboard(state: dict) -> InlineKeyboardMarkup:
    text_status = "✅" if state.get("bc_text") else "❌"
    photo_status = "✅" if state.get("bc_photo_file_id") else "❌"
    button_status = "✅" if state.get("bc_button_text") and state.get("bc_button_url") else "❌"
    preview_status = "✅" if state.get("bc_preview", False) else "❌"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn(f"{text_status} 📝 Текст", "bc_edit_text")],
            [btn(f"{photo_status} 🖼 Фото", "bc_edit_photo")],
            [btn(f"{button_status} 🔘 Кнопка", "bc_edit_button")],
            [btn(f"{preview_status} 👁 Превью ссылок", "bc_toggle_preview")],
            [btn("👀 Предпросмотр", "bc_preview_post")],
            [btn("📨 Отправить рассылку", "bc_send_custom")],
            [btn("🗑 Очистить", "bc_clear")],
            [btn("⬅️ Назад", "bc_back_admin")],
        ]
    )


def broadcast_summary_text(state: dict) -> str:
    text_status = "✅ есть" if state.get("bc_text") else "❌ нет"
    photo_status = "✅ есть" if state.get("bc_photo_file_id") else "❌ нет"

    if state.get("bc_button_text") and state.get("bc_button_url"):
        button_status = f"✅ {esc(state['bc_button_text'])} → {esc(state['bc_button_url'])}"
    else:
        button_status = "❌ нет"

    preview_status = "вкл" if state.get("bc_preview", False) else "выкл"
    text_preview = esc(state.get("bc_text") or "не задан")

    return (
        "📨 <b>Конструктор рассылки</b>\n\n"
        f"📝 Текст: {text_status}\n"
        f"🖼 Фото: {photo_status}\n"
        f"🔘 Кнопка: {button_status}\n"
        f"👁 Превью ссылок: <b>{preview_status}</b>\n\n"
        "<b>Текущий текст:</b>\n"
        f"<blockquote>{text_preview}</blockquote>\n\n"
        "Для кнопки отправь:\n"
        "<code>Текст кнопки | https://example.com</code>"
    )


def broadcast_post_keyboard(state: dict) -> Optional[InlineKeyboardMarkup]:
    if state.get("bc_button_text") and state.get("bc_button_url"):
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=state["bc_button_text"],
                        url=state["bc_button_url"],
                    )
                ]
            ]
        )
    return None


async def safe_edit_text(message: Message, text: str, reply_markup=None):
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise


async def render_game(game: Game):
    if not game.inline_message_id:
        return

    try:
        await bot.edit_message_text(
            inline_message_id=game.inline_message_id,
            text=status_text(game),
            reply_markup=game_keyboard(game),
        )
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise


def reset_game(game: Game):
    game.board = [" "] * 9
    game.turn = "X"
    game.status = "playing"
    game.winner = None
    game.result_saved = False


def save_game_result_once(game: Game):
    if game.result_saved:
        return
    if game.status != "finished":
        return
    if not game.player_o_id:
        return

    db.add_result(
        game_id=game.game_id,
        player_x_id=game.player_x_id,
        player_o_id=game.player_o_id,
        winner=game.winner or "draw",
    )
    game.result_saved = True


async def get_unsubscribed_channels(user_id: int):
    channels = db.get_required_channels()
    missing = []

    for row in channels:
        try:
            member = await bot.get_chat_member(
                chat_id=row["channel_id"],
                user_id=user_id,
            )
            if member.status not in ("member", "administrator", "creator"):
                missing.append(row)
        except Exception:
            missing.append(row)

    return missing


async def open_dm_action(user_id: int, action: str):
    pending_dm_actions[user_id] = action
    missing = await get_unsubscribed_channels(user_id)

    if missing:
        await bot.send_message(
            user_id,
            "🔒 Для доступа подпишись на обязательные каналы, затем нажми «Проверить подписку».",
            reply_markup=subscribe_required_keyboard(missing),
        )
        return

    if action == "profile":
        await bot.send_message(
            user_id,
            profile_text(user_id),
            reply_markup=main_menu(user_id),
        )
    elif action == "top":
        await bot.send_message(
            user_id,
            top_text(),
            reply_markup=main_menu(user_id),
        )


# =========================================================
# COMMANDS
# =========================================================
@dp.message(Command("start"))
async def cmd_start(message: Message):
    db.ensure_user(message.from_user)

    text = (
        "<b>🎮 Shell XO</b>\n\n"
        "<blockquote>Крестики-нолики через inline режим Telegram</blockquote>\n\n"
        "<b>📌 Как начать игру:</b>\n\n"
        "1. Открой нужный чат\n"
        "2. Введи <code>@shellxobot</code>\n"
        "3. Выбери <b>«Создать игру»</b>\n"
        "4. Отправь сообщение\n"
        "5. Второй игрок нажимает <b>«Присоединиться»</b>\n\n"
        "<b>🎯 Всё управление — через кнопки под игрой</b>\n"
    )

    await message.answer(text, reply_markup=main_menu(message.from_user.id))


# =========================================================
# INLINE
# =========================================================
@dp.inline_query()
async def inline_query_handler(query: InlineQuery):
    db.ensure_user(query.from_user)

    if db.get_setting("bot_enabled", "1") != "1":
        await query.answer(
            [],
            cache_time=1,
            is_personal=True,
            switch_pm_text="Бот временно выключен",
            switch_pm_parameter="disabled",
        )
        return

    game_id = make_game_id()
    creator = query.from_user

    game = Game(
        game_id=game_id,
        creator_id=creator.id,
        creator_name=short_name(creator),
        player_x_id=creator.id,
        player_x_name=short_name(creator),
    )
    games[game_id] = game

    result = InlineQueryResultArticle(
        id=game_id,
        title="🎮 Создать игру",
        description="Крестики-нолики 1 на 1",
        input_message_content=InputTextMessageContent(
            message_text=status_text(game)
        ),
        reply_markup=game_keyboard(game),
    )

    await query.answer([result], cache_time=1, is_personal=True)


@dp.chosen_inline_result()
async def chosen_inline_result_handler(chosen: ChosenInlineResult):
    game = games.get(chosen.result_id)
    if not game:
        return
    game.inline_message_id = chosen.inline_message_id


# =========================================================
# MENU CALLBACKS
# =========================================================
@dp.callback_query(F.data.startswith("menu:"))
async def menu_callbacks(callback: CallbackQuery):
    db.ensure_user(callback.from_user)
    action = callback.data.split(":")[1]

    if action == "profile":
        missing = await get_unsubscribed_channels(callback.from_user.id)
        if missing:
            pending_dm_actions[callback.from_user.id] = "profile"
            await safe_edit_text(
                callback.message,
                "🔒 Для просмотра профиля нужна подписка на обязательные каналы.",
                reply_markup=subscribe_required_keyboard(missing),
            )
            await callback.answer()
            return

        await safe_edit_text(
            callback.message,
            profile_text(callback.from_user.id),
            reply_markup=main_menu(callback.from_user.id),
        )
        await callback.answer()
        return

    if action == "top":
        missing = await get_unsubscribed_channels(callback.from_user.id)
        if missing:
            pending_dm_actions[callback.from_user.id] = "top"
            await safe_edit_text(
                callback.message,
                "🔒 Для просмотра топа нужна подписка на обязательные каналы.",
                reply_markup=subscribe_required_keyboard(missing),
            )
            await callback.answer()
            return

        await safe_edit_text(
            callback.message,
            top_text(),
            reply_markup=main_menu(callback.from_user.id),
        )
        await callback.answer()
        return

    if action == "help":
        await safe_edit_text(
            callback.message,
            "<b>🎮 Как играть</b>\n\n"
            "• Открой любой чат\n"
            "• Введи <code>@username_bot</code>\n"
            "• Выбери <b>«Создать игру»</b>\n"
            "• Отправь сообщение\n"
            "• Жди второго игрока\n\n"
            "После подключения игра начнется автоматически.",
            reply_markup=main_menu(callback.from_user.id),
        )
        await callback.answer()
        return

    if action == "admin":
        if callback.from_user.id != ADMIN_ID:
            await callback.answer("Нет доступа", show_alert=True)
            return

        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer()
        return

    await callback.answer()


@dp.callback_query(F.data == "back_to_menu")
async def back_to_menu_callback(callback: CallbackQuery):
    await safe_edit_text(
        callback.message,
        "<b>🎮 Shell XO</b>\n\n"
        "Главное меню бота.",
        reply_markup=main_menu(callback.from_user.id),
    )
    await callback.answer()


@dp.callback_query(F.data == "check_sub")
async def check_sub_callback(callback: CallbackQuery):
    missing = await get_unsubscribed_channels(callback.from_user.id)

    if missing:
        await safe_edit_text(
            callback.message,
            "❌ Подписка подтверждена не на все каналы.\n\nПодпишись и нажми проверку снова.",
            reply_markup=subscribe_required_keyboard(missing),
        )
        await callback.answer()
        return

    action = pending_dm_actions.get(callback.from_user.id, "profile")

    if action == "profile":
        await safe_edit_text(
            callback.message,
            profile_text(callback.from_user.id),
            reply_markup=main_menu(callback.from_user.id),
        )
    else:
        await safe_edit_text(
            callback.message,
            top_text(),
            reply_markup=main_menu(callback.from_user.id),
        )

    await callback.answer("Подписка подтверждена ✅")


# =========================================================
# GAME CALLBACKS
# =========================================================
@dp.callback_query(F.data.startswith("ttt:"))
async def game_callbacks(callback: CallbackQuery):
    db.ensure_user(callback.from_user)

    parts = callback.data.split(":")
    action = parts[1]
    game_id = parts[2]

    game = games.get(game_id)

    if game and callback.inline_message_id and not game.inline_message_id:
        game.inline_message_id = callback.inline_message_id

    if not game:
        await callback.answer("Игра не найдена", show_alert=True)
        return

    if action == "noop":
        await callback.answer()
        return

    if action == "profile":
        try:
            await open_dm_action(callback.from_user.id, "profile")
            await callback.answer("Профиль отправлен в ЛС ✅")
        except Exception:
            await callback.answer("Сначала открой бота в личке", show_alert=True)
        return

    if action == "top":
        try:
            await open_dm_action(callback.from_user.id, "top")
            await callback.answer("Топ отправлен в ЛС ✅")
        except Exception:
            await callback.answer("Сначала открой бота в личке", show_alert=True)
        return

    if action == "join":
        if callback.from_user.id == game.player_x_id:
            await callback.answer("Нельзя играть самому с собой", show_alert=True)
            return

        if game.player_o_id is not None:
            await callback.answer("К этой игре уже подключились", show_alert=True)
            return

        if game.status != "waiting":
            await callback.answer("Игра уже началась", show_alert=True)
            return

        game.player_o_id = callback.from_user.id
        game.player_o_name = short_name(callback.from_user)
        game.status = "playing"
        game.turn = "X"

        await render_game(game)
        await callback.answer("Вы присоединились ✅")
        return

    if action == "move":
        if game.status != "playing":
            await callback.answer("Игра уже завершена", show_alert=True)
            return

        if not game.player_o_id:
            await callback.answer("Сначала нужен второй игрок", show_alert=True)
            return

        if callback.from_user.id not in (game.player_x_id, game.player_o_id):
            await callback.answer("Вы не участник этой игры", show_alert=True)
            return

        if callback.from_user.id != current_player_id(game):
            await callback.answer("Сейчас не ваш ход", show_alert=True)
            return

        idx = int(parts[3])

        if game.board[idx] != " ":
            await callback.answer("Клетка уже занята", show_alert=True)
            return

        game.board[idx] = game.turn
        result = check_winner(game.board)

        if result:
            game.status = "finished"
            game.winner = result
            save_game_result_once(game)
        else:
            game.turn = "O" if game.turn == "X" else "X"

        await render_game(game)
        await callback.answer()
        return

    if action == "rematch":
        if callback.from_user.id not in (game.player_x_id, game.player_o_id):
            await callback.answer("Вы не участник этой игры", show_alert=True)
            return

        if not game.player_o_id:
            await callback.answer("Для реванша нужен второй игрок", show_alert=True)
            return

        if game.status != "finished":
            await callback.answer("Игра еще не закончена", show_alert=True)
            return

        reset_game(game)
        await render_game(game)
        await callback.answer("Реванш начался 🔄")
        return

    await callback.answer()


# =========================================================
# ADMIN CALLBACKS
# =========================================================
@dp.callback_query(F.data.startswith("admin:"))
async def admin_callbacks(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return

    action = callback.data.split(":")[1]

    if action in {"stats", "refresh"}:
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer("Обновлено")
        return

    if action == "top":
        await callback.message.answer(top_text())
        await callback.answer()
        return

    if action == "toggle":
        current = db.get_setting("bot_enabled", "1")
        new_value = "0" if current == "1" else "1"
        db.set_setting("bot_enabled", new_value)

        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer("Статус изменен")
        return

    if action == "win_inc":
        current = int(db.get_setting("win_points", str(DEFAULT_WIN_POINTS)))
        db.set_setting("win_points", str(current + 1))
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer("Очки за победу увеличены")
        return

    if action == "win_dec":
        current = int(db.get_setting("win_points", str(DEFAULT_WIN_POINTS)))
        db.set_setting("win_points", str(max(0, current - 1)))
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer("Очки за победу уменьшены")
        return

    if action == "draw_inc":
        current = int(db.get_setting("draw_points", str(DEFAULT_DRAW_POINTS)))
        db.set_setting("draw_points", str(current + 1))
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer("Очки за ничью увеличены")
        return

    if action == "draw_dec":
        current = int(db.get_setting("draw_points", str(DEFAULT_DRAW_POINTS)))
        db.set_setting("draw_points", str(max(0, current - 1)))
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer("Очки за ничью уменьшены")
        return

    if action == "channels":
        await safe_edit_text(
            callback.message,
            channels_text(),
            reply_markup=channels_menu_keyboard(),
        )
        await callback.answer()
        return

    if action == "broadcast":
        state = broadcast_drafts.get(callback.from_user.id) or {
            "bc_text": "",
            "bc_photo_file_id": "",
            "bc_button_text": "",
            "bc_button_url": "",
            "bc_preview": False,
        }
        broadcast_drafts[callback.from_user.id] = state

        await safe_edit_text(
            callback.message,
            broadcast_summary_text(state),
            reply_markup=broadcast_builder_keyboard(state),
        )
        await callback.answer()
        return

    await callback.answer()


# =========================================================
# CHANNELS CALLBACKS
# =========================================================
@dp.callback_query(F.data.startswith("channels:"))
async def channels_callbacks(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return

    action = callback.data

    if action == "channels:menu":
        await safe_edit_text(
            callback.message,
            channels_text(),
            reply_markup=channels_menu_keyboard(),
        )
        await callback.answer()
        return

    if action == "channels:add":
        channel_waiting[callback.from_user.id] = "channel_id"
        channel_drafts[callback.from_user.id] = {}
        await callback.answer("Начинаем добавление канала")
        await callback.message.answer(
            "📢 <b>Шаг 1/3</b>\n\n"
            "Отправь <b>ID канала</b> для проверки подписки.\n\n"
            "Пример:\n"
            "<code>-1001234567890</code>\n"
            "или\n"
            "<code>@shellprojects</code>"
        )
        return

    if action == "channels:list":
        await safe_edit_text(
            callback.message,
            channels_text(),
            reply_markup=channels_menu_keyboard(),
        )
        await callback.answer()
        return

    if action == "channels:delete_menu":
        rows = db.get_required_channels()
        if not rows:
            await callback.answer("Список каналов пуст", show_alert=True)
            return

        await safe_edit_text(
            callback.message,
            "🗑 <b>Выбери канал для удаления</b>",
            reply_markup=channels_delete_keyboard(),
        )
        await callback.answer()
        return

    if action == "channels:back_admin":
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer()
        return

    if action.startswith("channels:del:"):
        channel_db_id = int(action.split(":")[2])
        db.delete_required_channel(channel_db_id)

        await safe_edit_text(
            callback.message,
            channels_text(),
            reply_markup=channels_menu_keyboard(),
        )
        await callback.answer("Канал удален")
        return

    await callback.answer()


# =========================================================
# BROADCAST CALLBACKS
# =========================================================
@dp.callback_query(F.data.startswith("bc_"))
async def broadcast_callbacks(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Нет доступа", show_alert=True)
        return

    state = broadcast_drafts.setdefault(
        callback.from_user.id,
        {
            "bc_text": "",
            "bc_photo_file_id": "",
            "bc_button_text": "",
            "bc_button_url": "",
            "bc_preview": False,
        },
    )

    action = callback.data

    if action == "bc_edit_text":
        broadcast_waiting[callback.from_user.id] = "text"
        await callback.answer("Отправь текст рассылки")
        await callback.message.answer("📝 Отправь новый текст для рассылки")
        return

    if action == "bc_edit_photo":
        broadcast_waiting[callback.from_user.id] = "photo"
        await callback.answer("Отправь фото")
        await callback.message.answer("🖼 Отправь фото для рассылки одним сообщением")
        return

    if action == "bc_edit_button":
        broadcast_waiting[callback.from_user.id] = "button"
        await callback.answer("Отправь кнопку")
        await callback.message.answer(
            "🔘 Отправь кнопку в формате:\n"
            "<code>Текст кнопки | https://example.com</code>"
        )
        return

    if action == "bc_toggle_preview":
        state["bc_preview"] = not state.get("bc_preview", False)
        await safe_edit_text(
            callback.message,
            broadcast_summary_text(state),
            reply_markup=broadcast_builder_keyboard(state),
        )
        await callback.answer("Настройка обновлена")
        return

    if action == "bc_preview_post":
        text = state.get("bc_text") or "Текст не задан"
        markup = broadcast_post_keyboard(state)

        try:
            if state.get("bc_photo_file_id"):
                await bot.send_photo(
                    chat_id=callback.from_user.id,
                    photo=state["bc_photo_file_id"],
                    caption=text,
                    reply_markup=markup,
                )
            else:
                await bot.send_message(
                    chat_id=callback.from_user.id,
                    text=text,
                    reply_markup=markup,
                    disable_web_page_preview=not state.get("bc_preview", False),
                )
            await callback.answer("Предпросмотр отправлен в личку ✅")
        except Exception:
            await callback.answer("Ошибка предпросмотра", show_alert=True)
        return

    if action == "bc_clear":
        broadcast_drafts[callback.from_user.id] = {
            "bc_text": "",
            "bc_photo_file_id": "",
            "bc_button_text": "",
            "bc_button_url": "",
            "bc_preview": False,
        }
        state = broadcast_drafts[callback.from_user.id]

        await safe_edit_text(
            callback.message,
            broadcast_summary_text(state),
            reply_markup=broadcast_builder_keyboard(state),
        )
        await callback.answer("Черновик очищен")
        return

    if action == "bc_back_admin":
        await safe_edit_text(
            callback.message,
            admin_text(),
            reply_markup=admin_keyboard(),
        )
        await callback.answer()
        return

    if action == "bc_send_custom":
        if not state.get("bc_text") and not state.get("bc_photo_file_id"):
            await callback.answer("Добавь текст или фото", show_alert=True)
            return

        user_ids = db.all_user_ids()
        sent_count = 0
        failed_count = 0
        markup = broadcast_post_keyboard(state)

        await callback.answer("Рассылка запущена")
        await callback.message.answer("📨 Рассылка началась...")

        for user_id in user_ids:
            try:
                if state.get("bc_photo_file_id"):
                    await bot.send_photo(
                        chat_id=user_id,
                        photo=state["bc_photo_file_id"],
                        caption=state.get("bc_text") or "",
                        reply_markup=markup,
                    )
                else:
                    await bot.send_message(
                        chat_id=user_id,
                        text=state.get("bc_text") or "",
                        reply_markup=markup,
                        disable_web_page_preview=not state.get("bc_preview", False),
                    )
                sent_count += 1
            except Exception:
                failed_count += 1

            await asyncio.sleep(0.04)

        await callback.message.answer(
            "✅ <b>Рассылка завершена</b>\n\n"
            f"📬 Отправлено: <b>{sent_count}</b>\n"
            f"❌ Ошибок: <b>{failed_count}</b>"
        )
        return

    await callback.answer()


# =========================================================
# ADMIN INPUT: CHANNELS
# =========================================================
@dp.message()
async def admin_channel_input(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    mode = channel_waiting.get(message.from_user.id)
    if not mode:
        return

    draft = channel_drafts.setdefault(message.from_user.id, {})

    if mode == "channel_id":
        if not message.text:
            await message.answer("❌ Отправь ID канала текстом")
            return

        channel_id = message.text.strip()
        draft["channel_id"] = channel_id
        channel_waiting[message.from_user.id] = "channel_title"

        await message.answer(
            "✅ ID сохранен\n\n"
            "Теперь отправь <b>название канала</b>.\n\n"
            "Пример:\n"
            "<code>Shell Projects</code>"
        )
        return

    if mode == "channel_title":
        if not message.text:
            await message.answer("❌ Отправь название канала текстом")
            return

        draft["title"] = message.text.strip()
        channel_waiting[message.from_user.id] = "channel_url"

        await message.answer(
            "✅ Название сохранено\n\n"
            "Теперь отправь <b>ссылку на канал</b>.\n\n"
            "Пример:\n"
            "<code>https://t.me/shellprojects</code>\n"
            "или\n"
            "<code>https://t.me/+abcdef123456</code>"
        )
        return

    if mode == "channel_url":
        if not message.text:
            await message.answer("❌ Отправь ссылку текстом")
            return

        channel_url = message.text.strip()

        if not (
            channel_url.startswith("https://t.me/")
            or channel_url.startswith("http://t.me/")
        ):
            await message.answer(
                "❌ Неверная ссылка\n\n"
                "Отправь так:\n"
                "<code>https://t.me/shellprojects</code>"
            )
            return

        channel_id = draft.get("channel_id")
        title = draft.get("title")

        try:
            db.add_required_channel(
                channel_id=channel_id,
                title=title,
                channel_url=channel_url,
            )
        except sqlite3.IntegrityError:
            await message.answer("❌ Такой канал уже добавлен")
            channel_waiting.pop(message.from_user.id, None)
            channel_drafts.pop(message.from_user.id, None)
            return

        channel_waiting.pop(message.from_user.id, None)
        channel_drafts.pop(message.from_user.id, None)

        await message.answer(
            "✅ Канал добавлен\n\n"
            f"📢 <b>{esc(title)}</b>\n"
            f"🆔 <code>{esc(channel_id)}</code>\n"
            f"🔗 {esc(channel_url)}"
        )
        await message.answer(
            channels_text(),
            reply_markup=channels_menu_keyboard(),
        )
        return


# =========================================================
# ADMIN INPUT: BROADCAST
# =========================================================
@dp.message()
async def admin_broadcast_input(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    mode = broadcast_waiting.get(message.from_user.id)
    if not mode:
        return

    state = broadcast_drafts.setdefault(
        message.from_user.id,
        {
            "bc_text": "",
            "bc_photo_file_id": "",
            "bc_button_text": "",
            "bc_button_url": "",
            "bc_preview": False,
        },
    )

    if mode == "text":
        if not message.text and not message.html_text:
            await message.answer("❌ Отправь именно текст")
            return

        state["bc_text"] = message.html_text or message.text
        broadcast_waiting.pop(message.from_user.id, None)

        await message.answer("✅ Текст сохранен")
        await message.answer(
            broadcast_summary_text(state),
            reply_markup=broadcast_builder_keyboard(state),
        )
        return

    if mode == "photo":
        if not message.photo:
            await message.answer("❌ Отправь фото")
            return

        state["bc_photo_file_id"] = message.photo[-1].file_id
        broadcast_waiting.pop(message.from_user.id, None)

        await message.answer("✅ Фото сохранено")
        await message.answer(
            broadcast_summary_text(state),
            reply_markup=broadcast_builder_keyboard(state),
        )
        return

    if mode == "button":
        if not message.text or "|" not in message.text:
            await message.answer(
                "❌ Неверный формат\n\n"
                "Отправь так:\n"
                "<code>Текст кнопки | https://example.com</code>"
            )
            return

        left, right = message.text.split("|", 1)
        button_text = left.strip()
        button_url = right.strip()

        if not button_text or not button_url.startswith(("http://", "https://")):
            await message.answer(
                "❌ Неверные данные\n\n"
                "Пример:\n"
                "<code>Открыть канал | https://t.me/shellprojects</code>"
            )
            return

        state["bc_button_text"] = button_text
        state["bc_button_url"] = button_url
        broadcast_waiting.pop(message.from_user.id, None)

        await message.answer("✅ Кнопка сохранена")
        await message.answer(
            broadcast_summary_text(state),
            reply_markup=broadcast_builder_keyboard(state),
        )
        return


# =========================================================
# MAIN
# =========================================================
async def main():
    logging.info("Bot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())