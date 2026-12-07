import asyncio
import html
import logging
import os
import time
import uuid
from pathlib import Path

from aiohttp import web
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from downloader import (
    cleanup_job,
    download_media,
    extract_youtube_url,
    fetch_video_info,
    format_duration,
)

load_dotenv()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# In-memory map of short token -> YouTube URL (callback_data has a 64-byte limit)
URL_CACHE: dict[str, tuple[str, float]] = {}
CACHE_TTL_SECONDS = 3600


def _prune_cache() -> None:
    now = time.time()
    expired = [k for k, (_, ts) in URL_CACHE.items() if now - ts > CACHE_TTL_SECONDS]
    for k in expired:
        URL_CACHE.pop(k, None)


def _setup_cookies_from_env() -> None:
    raw_cookies = os.getenv("YOUTUBE_COOKIES")
    if raw_cookies and not Path("cookies.txt").exists():
        Path("cookies.txt").write_text(raw_cookies, encoding="utf-8")
        logger.info("Wrote cookies.txt from YOUTUBE_COOKIES env var.")


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text(
        "👋 *YouTube Downloader Bot*\n\n"
        "Send me any YouTube link (video or Shorts), and choose your format:\n"
        "• MP4 Video (1080p / 720p / 480p / 360p / Auto ≤50MB)\n"
        "• MP3 Audio (192 kbps)\n\n"
        "_Note: Telegram bots can upload files up to 50 MB. Larger videos are automatically compressed with ffmpeg._",
        parse_mode="Markdown",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text(
        "📌 *How to use:*\n"
        "1. Paste a YouTube URL (e.g. `https://youtu.be/...`).\n"
        "2. Tap a quality button.\n"
        "3. Wait for yt-dlp + ffmpeg to prepare and send your file.",
        parse_mode="Markdown",
    )


def _build_quality_keyboard(token: str, available_heights: list[int]) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("⚡ Auto Best (≤50 MB)", callback_data=f"dl|{token}|best_50mb")]
    ]

    standard_heights = [1080, 720, 480, 360]
    chosen = [h for h in standard_heights if h in available_heights]
    if not chosen:
        chosen = [720, 480, 360]

    row: list[InlineKeyboardButton] = []
    for h in chosen:
        row.append(InlineKeyboardButton(f"🎬 {h}p", callback_data=f"dl|{token}|{h}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton("🎵 Audio (MP3)", callback_data=f"dl|{token}|audio")])
    return InlineKeyboardMarkup(buttons)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return

    url = extract_youtube_url(update.message.text)
    if not url:
        await update.message.reply_text("Please send a valid YouTube link.")
        return

    status_msg = await update.message.reply_text("🔍 Fetching video info...")
    try:
        info = await fetch_video_info(url)
    except Exception as exc:
        logger.exception("Failed to fetch info for %s", url)
        await status_msg.edit_text(
            f"❌ Could not fetch video info:\n<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    _prune_cache()
    token = uuid.uuid4().hex[:10]
    URL_CACHE[token] = (info.url, time.time())

    keyboard = _build_quality_keyboard(token, info.available_heights)
    caption = (
        f"🎬 <b>{html.escape(info.title)}</b>\n"
        f"👤 {html.escape(info.uploader)}\n"
        f"⏱ Duration: <code>{format_duration(info.duration)}</code>\n\n"
        "Choose a format to download:"
    )
    await status_msg.edit_text(caption, reply_markup=keyboard, parse_mode="HTML")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    parts = query.data.split("|")
    if len(parts) != 3 or parts[0] != "dl":
        return

    _, token, quality = parts
    entry = URL_CACHE.get(token)
    if not entry:
        await query.edit_message_text("⚠️ This link expired. Please send the YouTube URL again.")
        return

    url, _ = entry
    loop = asyncio.get_running_loop()
    last_text = {"val": ""}

    def on_progress(text: str) -> None:
        if text == last_text["val"]:
            return
        last_text["val"] = text

        async def _edit() -> None:
            try:
                await query.edit_message_text(text)
            except Exception:
                pass

        asyncio.run_coroutine_threadsafe(_edit(), loop)

    await query.edit_message_text("⏳ Starting download...")

    result = None
    try:
        result = await download_media(url, quality, progress_cb=on_progress)
        await query.edit_message_text("📤 Uploading to Telegram...")

        chat_id = query.message.chat_id
        if result.is_audio:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_VOICE)
            with result.file_path.open("rb") as f:
                await context.bot.send_audio(
                    chat_id=chat_id,
                    audio=f,
                    title=result.title,
                    performer=result.uploader,
                    duration=result.duration or None,
                    caption=f"🎵 {result.title}",
                )
        else:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_VIDEO)
            note = " (compressed for 50 MB limit)" if result.compressed else ""
            with result.file_path.open("rb") as f:
                await context.bot.send_video(
                    chat_id=chat_id,
                    video=f,
                    duration=result.duration or None,
                    supports_streaming=True,
                    caption=f"🎬 {result.title}{note}",
                )

        await query.delete_message()
    except Exception as exc:
        logger.exception("Download/upload failed for %s (%s)", url, quality)
        await query.edit_message_text(f"❌ Failed:\n{exc}")
    finally:
        if result is not None:
            cleanup_job(result.job_dir)


async def _health_handler(_request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def start_health_server() -> web.AppRunner:
    port = int(os.getenv("PORT", "7860"))
    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health server listening on 0.0.0.0:%s", port)
    return runner


async def main() -> None:
    _setup_cookies_from_env()

    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("BOT_TOKEN environment variable is required.")

    runner = await start_health_server()

    application = Application.builder().token(token).build()
    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(CallbackQueryHandler(handle_callback))

    logger.info("Starting Telegram bot polling...")
    await application.initialize()
    await application.start()
    await application.updater.start_polling(drop_pending_updates=True)

    try:
        await asyncio.Event().wait()
    finally:
        await application.updater.stop()
        await application.stop()
        await application.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
