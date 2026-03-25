#!/usr/bin/env python3
"""
Telegram bot front-end for the music downloader.

Start with:
    python bot.py

Requires config.toml in the same directory with a valid bot_token and at least
one entry in allowed_user_ids.  Run setup_ollama.sh first if Ollama is not yet
installed.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        print(
            "tomllib / tomli not found. Install it with: pip install tomli",
            file=sys.stderr,
        )
        sys.exit(1)

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from music_parser import parse_order
from queue_worker import DownloadJob, DownloadQueue

CONFIG_PATH = Path(__file__).parent / "config.toml"


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config() -> dict:
    if not CONFIG_PATH.exists():
        print(
            f"config.toml not found at {CONFIG_PATH}\n"
            "Copy config.toml.example to config.toml and fill in your values.",
            file=sys.stderr,
        )
        sys.exit(1)
    with open(CONFIG_PATH, "rb") as fh:
        return tomllib.load(fh)


# ---------------------------------------------------------------------------
# Auth guard
# ---------------------------------------------------------------------------

def is_allowed(update: Update, allowed_ids: list[int]) -> bool:
    user = update.effective_user
    return user is not None and user.id in allowed_ids


# ---------------------------------------------------------------------------
# Handler factories
# ---------------------------------------------------------------------------

def build_app(config: dict, queue: DownloadQueue):
    allowed_ids: list[int] = config["telegram"]["allowed_user_ids"]
    output_dir = Path(config.get("downloader", {}).get("output_dir", "downloads"))
    default_quality: str = config.get("downloader", {}).get("quality", "HIGH")
    failed_log = Path(config.get("downloader", {}).get("failed_log", "failed.csv"))
    ollama_model: str = config.get("ollama", {}).get("model", "qwen2.5:3b")
    ollama_url: str = config.get("ollama", {}).get("url", "http://localhost:11434/api/chat")

    # --- /start -----------------------------------------------------------

    async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_allowed(update, allowed_ids):
            await update.message.reply_text("You are not authorised to use this bot.")
            return
        await update.message.reply_text(
            "Music downloader bot ready.\n\n"
            "Send a message like:\n"
            '  "Rosalía – Motomami"\n'
            '  "download Bad Bunny - Un Verano Sin Ti in lossless"\n'
            '  "Blinding Lights by The Weeknd"\n\n'
            "Commands:\n"
            "  /status  — show active and pending downloads\n"
            "  /failed  — list recently failed tracks\n"
            "  /help    — show this message"
        )

    # --- /help ------------------------------------------------------------

    async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await cmd_start(update, context)

    # --- /status ----------------------------------------------------------

    async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_allowed(update, allowed_ids):
            await update.message.reply_text("You are not authorised to use this bot.")
            return
        await update.message.reply_text(queue.status())

    # --- /failed ----------------------------------------------------------

    async def cmd_failed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_allowed(update, allowed_ids):
            await update.message.reply_text("You are not authorised to use this bot.")
            return
        if not failed_log.exists():
            await update.message.reply_text("No failed tracks recorded yet.")
            return
        lines = failed_log.read_text(encoding="utf-8").strip().splitlines()
        # Skip header row, show last 20 failures
        data_lines = lines[1:] if len(lines) > 1 else []
        if not data_lines:
            await update.message.reply_text("No failed tracks recorded yet.")
            return
        recent = data_lines[-20:]
        await update.message.reply_text(
            f"Last {len(recent)} failed track(s):\n\n" + "\n".join(recent)
        )

    # --- plain text orders ------------------------------------------------

    async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_allowed(update, allowed_ids):
            # Silent ignore for unknown users
            return

        text = (update.message.text or "").strip()
        if not text:
            return

        parsing_msg = await update.message.reply_text("Parsing your order…")

        intent = parse_order(text, model=ollama_model, ollama_url=ollama_url)

        if intent is None:
            await parsing_msg.edit_text(
                "Could not understand that order. Try something like:\n"
                '  "Artist – Album name"\n'
                '  "Song title by Artist"\n\n'
                "Make sure Ollama is running (systemctl status ollama)."
            )
            return

        order_type = intent.get("type", "track")
        artist = intent.get("artist", "").strip()
        title = intent.get("title", "").strip() if order_type == "track" else None
        album = intent.get("album", "").strip() if order_type == "album" else None
        quality = intent.get("quality", default_quality)

        if not artist or (order_type == "track" and not title) or (order_type == "album" and not album):
            await parsing_msg.edit_text(
                "Could not extract enough information. Please be more specific."
            )
            return

        label = f"{artist} – {album or title}"
        await parsing_msg.edit_text(f"Queued: {label} ({quality})")

        async def status_cb(msg: str) -> None:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=msg,
            )

        job = DownloadJob(
            artist=artist,
            title=title or None,
            album=album or None,
            quality=quality,
            output_dir=output_dir,
            status_cb=status_cb,
        )
        await queue.put(job)

    # --- Build and wire the Application -----------------------------------

    app = ApplicationBuilder().token(config["telegram"]["bot_token"]).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("failed", cmd_failed))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    return app


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main_async() -> None:
    config = load_config()
    output_dir = Path(config.get("downloader", {}).get("output_dir", "downloads"))
    queue = DownloadQueue(output_dir=output_dir)
    queue.start()
    app = build_app(config, queue)
    print("Bot started. Press Ctrl+C to stop.")
    await app.run_polling(allowed_updates=Update.ALL_TYPES)


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
