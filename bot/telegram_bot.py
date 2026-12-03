"""Telegram Bot handlers (DM auto-bypass, Group commands, Captions, Inline mode & Callbacks)."""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import time
from collections import OrderedDict
from typing import Dict, List, Sequence, Set

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
    Message,
    MessageEntity,
    Update,
)
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from bot.config import BotConfig
from bot.domains import extract_urls, get_registry
from bot.engine import BypassEngine, BypassResult
from bot.formatter import RateLimiter, format_multi_results, format_single_result
from bot.http_bypasser import unwrap_url_params

logger = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def _extract_message_urls(msg: Message | None, bot_username: str | None = None) -> tuple[List[str], str]:
    """Extract URLs from both message text/caption AND hidden text_link entities."""
    if msg is None:
        return [], ""

    raw_text = msg.text or msg.caption or ""
    entities: Sequence[MessageEntity] = list(msg.entities or []) + list(msg.caption_entities or [])

    extra_urls: List[str] = []
    source_text = msg.text or msg.caption or ""
    for ent in entities:
        if ent.type == MessageEntity.TEXT_LINK and ent.url:
            extra_urls.append(ent.url)
        elif ent.type == MessageEntity.URL and source_text:
            try:
                extra_urls.append(msg.parse_entity(ent))
            except Exception:
                pass

    return extract_urls(raw_text, extra_entity_urls=extra_urls, bot_username=bot_username), raw_text


class TelegramBypassBot:
    """Encapsulates Telegram Application handlers backed by BypassEngine."""

    def __init__(self, config: BotConfig, engine: BypassEngine) -> None:
        self.config = config
        self.engine = engine
        self.registry = get_registry()
        self.rate_limiter = RateLimiter(max_per_minute=config.rate_limit_per_minute)
        self.group_auto_enabled: Set[int] = set()
        # Map short 10-char hash -> original URL for the [Retry Fresh] inline button
        self._retry_urls: OrderedDict[str, str] = OrderedDict()

    def _remember_retry_url(self, url: str) -> str:
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
        self._retry_urls[key] = url
        self._retry_urls.move_to_end(key)
        while len(self._retry_urls) > 1000:
            self._retry_urls.popitem(last=False)
        return key

    def _build_result_keyboard(self, results: List[BypassResult]) -> InlineKeyboardMarkup | None:
        rows: List[List[InlineKeyboardButton]] = []

        if len(results) == 1:
            r = results[0]
            btn_row: List[InlineKeyboardButton] = []
            if r.success and r.final_url.startswith(("http://", "https://")):
                btn_row.append(InlineKeyboardButton("🚀 Open Bypassed Link", url=r.final_url))
            retry_key = self._remember_retry_url(r.original_url)
            btn_row.append(InlineKeyboardButton("🔄 Retry Fresh", callback_data=f"retry:{retry_key}"))
            rows.append(btn_row)
            return InlineKeyboardMarkup(rows)

        # Multi-link buttons (2 per row, up to 8 buttons)
        url_buttons: List[InlineKeyboardButton] = []
        for idx, r in enumerate(results, start=1):
            if r.success and r.final_url.startswith(("http://", "https://")):
                url_buttons.append(InlineKeyboardButton(f"🚀 Open Link #{idx}", url=r.final_url))
            if len(url_buttons) >= 8:
                break

        for i in range(0, len(url_buttons), 2):
            rows.append(url_buttons[i : i + 2])

        return InlineKeyboardMarkup(rows) if rows else None

    def build_application(self) -> Application:
        if not self.config.bot_token:
            raise ValueError("BOT_TOKEN is required to start the Telegram bot.")

        app = (
            Application.builder()
            .token(self.config.bot_token)
            .concurrent_updates(True)
            .post_init(self._post_init)
            .build()
        )

        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler(["bypass", "b"], self.cmd_bypass))
        app.add_handler(CommandHandler("autobypass", self.cmd_autobypass))
        app.add_handler(CommandHandler("ping", self.cmd_ping))
        app.add_handler(CommandHandler("stats", self.cmd_stats))
        app.add_handler(CommandHandler("clearcache", self.cmd_clearcache))
        app.add_handler(CallbackQueryHandler(self.on_callback))
        app.add_handler(InlineQueryHandler(self.on_inline_query))

        # Auto-detect links in text OR photo/video/document captions
        msg_filter = (filters.TEXT | filters.CAPTION) & (~filters.COMMAND)
        app.add_handler(MessageHandler(msg_filter, self.on_message))

        app.add_error_handler(self.on_error)
        return app

    async def _post_init(self, app: Application) -> None:
        commands = [
            BotCommand("start", "Start the bot & quick info"),
            BotCommand("bypass", "Bypass shortlink(s): /bypass <url> or reply to a message"),
            BotCommand("b", "Shortcut for /bypass"),
            BotCommand("autobypass", "(Group Admin) Toggle auto shortlink bypass in group"),
            BotCommand("stats", "View bypass stats & supported sites"),
            BotCommand("ping", "Check bot speed & engine health"),
            BotCommand("help", "How to use the bot"),
        ]
        try:
            await app.bot.set_my_commands(commands)
            me = await app.bot.get_me()
            logger.info("Telegram Bot ready as @%s (id=%s)", me.username, me.id)
        except Exception as exc:
            logger.warning("Failed setting bot commands: %s", exc)

    def _check_access(self, update: Update) -> bool:
        user = update.effective_user
        chat = update.effective_chat
        return self.config.is_user_allowed(
            user.id if user else None,
            chat.id if chat else None,
        )

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_message:
            return
        if not self._check_access(update):
            await update.effective_message.reply_text("⛔ Private bot — access restricted.")
            return

        user_name = html.escape(update.effective_user.first_name if update.effective_user else "Dost")
        bot_username = context.bot.username or ""

        text = (
            f"👋 <b>Namaste {user_name}! Welcome to Bypass Shortlinks Bot ⚡</b>\n\n"
            "Bas koi bhi <b>shortlink</b> (ya poora post jisme links hon) yahan send ya forward karo — "
            "main countdown timers aur ad-walls skip karke seedha <b>original destination link</b> bhej dunga! 🚀\n\n"
            "✨ <b>Features:</b>\n"
            f"• 🌐 <b>{self.registry.total_rules_count}+ Shortener & Filehost Rules</b> "
            "(GPLinks, ShrinkMe, VPLink, LKSFY, Droplink, Rocklinks, OUO, Linkvertise, ModsFire, MediaFire, Bitly & more)\n"
            "• 📩 <b>DM Auto-Bypass:</b> Bina kisi command ke seedha link ya post bhejo\n"
            "• 📋 <b>Multi-Link Post Replacer:</b> Movie/Course post forward karo — saare links ek saath replace ho jayenge\n"
            "• 👥 <b>Group Support:</b> <code>/bypass &lt;link&gt;</code>, <code>/b</code> (reply), ya <code>/autobypass</code>"
        )

        buttons: List[List[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton("📖 Help", callback_data="nav:help"),
                InlineKeyboardButton("📊 Bot Stats", callback_data="nav:stats"),
            ]
        ]
        if bot_username:
            buttons.append(
                [
                    InlineKeyboardButton(
                        "➕ Add Me to Your Group",
                        url=f"https://t.me/{bot_username}?startgroup=true",
                    )
                ]
            )

        await update.effective_message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
            link_preview_options=NO_PREVIEW,
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_message:
            return
        await update.effective_message.reply_text(
            self._help_text(context.bot.username),
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW,
        )

    def _help_text(self, bot_username: str | None = None) -> str:
        handle = f"@{bot_username}" if bot_username else "@YourBot"
        return (
            "📖 <b>How to Use Bypass Shortlinks Bot</b>\n\n"
            "1️⃣ <b>In Private Chat (DM):</b>\n"
            "Seedha koi bhi link bhejo ya channel post forward karo (photo caption ke links bhi chalte hain!).\n\n"
            "2️⃣ <b>In Telegram Groups:</b>\n"
            "• Send <code>/bypass https://shortlink...</code> or <code>/b https://shortlink...</code>\n"
            "• Kisi bhi link wale message par reply karke sirf <code>/b</code> likho\n"
            "• Group Admins <code>/autobypass</code> chala kar automatic shortlink detection ON/OFF kar sakte hain\n\n"
            "3️⃣ <b>Inline Mode (Any Chat):</b>\n"
            f"Type <code>{html.escape(handle)} https://shortlink...</code> kisi bhi chat box mein!\n\n"
            "⚙️ <b>Other Commands:</b>\n"
            "• <code>/ping</code> — Speed & engine check\n"
            "• <code>/stats</code> — Total bypassed links & cache info"
        )

    async def cmd_ping(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_message:
            return
        t0 = time.perf_counter()
        sent = await update.effective_message.reply_text("🏓 Pinging...")
        rtt_ms = (time.perf_counter() - t0) * 1000
        health = self.engine.get_health_summary()
        await sent.edit_text(
            f"🏓 <b>Pong!</b> <code>{rtt_ms:.0f} ms</code>\n"
            f"⚙️ <b>Engine:</b> <code>{health['engine_mode']}</code>\n"
            f"🧩 <b>Rules Loaded:</b> <code>{health['supported_rules']}</code>\n"
            f"📜 <b>Userscript Modules:</b> <code>{health['userscript_modules_loaded']}</code>",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_message:
            return
        await update.effective_message.reply_text(
            self._stats_text(),
            parse_mode=ParseMode.HTML,
        )

    def _stats_text(self) -> str:
        h = self.engine.get_health_summary()
        stats = h["stats"]
        uptime = int(h["uptime_seconds"])  # type: ignore[arg-type]
        hours, rem = divmod(uptime, 3600)
        mins, secs = divmod(rem, 60)
        browser_state = (
            "🟢 Active"
            if h["browser_available"] is True
            else ("🟡 Standby (Lazy Start)" if h["browser_available"] is None else "⚪ HTTP Fallback Mode")
        )
        return (
            "📊 <b>Bypass Bot Live Statistics</b>\n\n"
            f"⏱ <b>Uptime:</b> <code>{hours}h {mins}m {secs}s</code>\n"
            f"⚙️ <b>Mode:</b> <code>{h['engine_mode']}</code>\n"
            f"🌐 <b>Browser Userscript Engine:</b> {browser_state}\n"
            f"🛡 <b>Domain/Regex Rules:</b> <code>{h['supported_rules']}</code>\n\n"
            f"🔢 <b>Total Requests:</b> <code>{stats['total_requests']}</code>\n"
            f"✅ <b>Bypassed:</b> <code>{stats['successful']}</code> "
            f"(⚡ HTTP: <code>{stats['http_solves']}</code> | 🌐 Browser: <code>{stats['browser_solves']}</code>)\n"
            f"💾 <b>Cache Hits:</b> <code>{stats['cache_hits']}</code> (Cached URLs: <code>{h['cache_entries']}</code>)"
        )

    async def cmd_clearcache(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_message:
            return
        user_id = update.effective_user.id if update.effective_user else None
        if self.config.admin_ids and not self.config.is_admin(user_id):
            await update.effective_message.reply_text("⛔ Sirf bot admin cache clear kar sakta hai.")
            return
        cleared = self.engine.cache.clear()
        await update.effective_message.reply_text(f"🧹 Cleared {cleared} cached bypass entries.")

    async def cmd_autobypass(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        if not msg or not chat or not user:
            return

        if chat.type == ChatType.PRIVATE:
            await msg.reply_text("✅ Private DM mein Auto-Bypass hamesha ON rehta hai! Bas seedha link bhejo.")
            return

        # Verify caller is group admin or bot admin
        is_allowed_admin = self.config.is_admin(user.id)
        if not is_allowed_admin:
            try:
                member = await chat.get_member(user.id)
                is_allowed_admin = member.status in {
                    ChatMemberStatus.ADMINISTRATOR,
                    ChatMemberStatus.OWNER,
                }
            except TelegramError:
                is_allowed_admin = False

        if not is_allowed_admin:
            await msg.reply_text("⛔ Sirf Group Admins `/autobypass` toggle kar sakte hain.")
            return

        if chat.id in self.group_auto_enabled:
            self.group_auto_enabled.remove(chat.id)
            await msg.reply_text(
                "🔴 <b>Group Auto-Bypass: OFF</b>\nAb group mein bypass karne ke liye <code>/bypass</code> ya <code>/b</code> use karein.",
                parse_mode=ParseMode.HTML,
            )
        else:
            self.group_auto_enabled.add(chat.id)
            await msg.reply_text(
                "🟢 <b>Group Auto-Bypass: ON</b>\nAb is group mein koi bhi shortlink aayega toh bot automatically bypass kar dega!",
                parse_mode=ParseMode.HTML,
            )

    async def cmd_bypass(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        if not self._check_access(update):
            await msg.reply_text("⛔ Access denied.")
            return

        bot_username = context.bot.username
        urls, source_text = _extract_message_urls(msg, bot_username=bot_username)

        # If no URLs in the command message itself, check replied-to message!
        if not urls and msg.reply_to_message:
            urls, source_text = _extract_message_urls(msg.reply_to_message, bot_username=bot_username)

        if not urls:
            await msg.reply_text(
                "ℹ️ <b>Usage:</b>\n"
                "• <code>/bypass https://shortlink...</code>\n"
                "• Ya kisi link wale message par reply karke <code>/b</code> bhejo!",
                parse_mode=ParseMode.HTML,
            )
            return

        await self._process_urls(update, urls, original_text=source_text)

    async def on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        chat = update.effective_chat
        if not msg or not chat:
            return
        if not self._check_access(update):
            return

        bot_username = context.bot.username
        urls, source_text = _extract_message_urls(msg, bot_username=bot_username)
        if not urls:
            if chat.type == ChatType.PRIVATE:
                await msg.reply_text(
                    "🔗 Koi valid <code>http://</code> ya <code>https://</code> shortlink bhejo — main turant bypass karke dunga!",
                    parse_mode=ParseMode.HTML,
                )
            return

        # In groups, only auto-bypass if enabled or bot is explicitly @mentioned
        if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
            mentioned = bool(bot_username and f"@{bot_username.lower()}" in (source_text or "").lower())
            auto_on = self.config.group_auto_bypass or (chat.id in self.group_auto_enabled)
            if not mentioned and not auto_on:
                return
            if not mentioned:
                # Filter strictly to known shorteners / redirect wrappers so normal links in group chats aren't spammed
                urls = [
                    u
                    for u in urls
                    if self.registry.is_known_shortlink(u) or unwrap_url_params(u) is not None
                ]
                if not urls:
                    return

        await self._process_urls(update, urls, original_text=source_text)

    async def _process_urls(
        self,
        update: Update,
        urls: List[str],
        original_text: str = "",
        use_cache: bool = True,
    ) -> None:
        msg = update.effective_message
        user = update.effective_user
        if not msg:
            return

        if user and not self.config.is_admin(user.id):
            allowed, retry_after = self.rate_limiter.check(user.id)
            if not allowed:
                await msg.reply_text(
                    f"⏳ Slow down bro! Rate limit reached — please wait <b>{retry_after}s</b> and try again.",
                    parse_mode=ParseMode.HTML,
                )
                return

        truncated_count = 0
        if len(urls) > self.config.max_links_per_message:
            truncated_count = len(urls) - self.config.max_links_per_message
            urls = urls[: self.config.max_links_per_message]

        status_msg = await msg.reply_text(
            f"⏳ <b>Bypassing {len(urls)} link{'s' if len(urls) > 1 else ''}...</b>",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )

        last_edit_ts = time.monotonic()

        async def _progress(note: str) -> None:
            nonlocal last_edit_ts
            now = time.monotonic()
            # Throttle Telegram edit_message_text calls to avoid FloodWait
            if now - last_edit_ts < 1.8:
                return
            last_edit_ts = now
            try:
                await status_msg.edit_text(
                    f"⏳ <b>Bypassing...</b>\n<i>{html.escape(note)}</i>",
                    parse_mode=ParseMode.HTML,
                )
            except BadRequest:
                pass
            except TelegramError:
                pass

        if len(urls) == 1:
            res = await self.engine.bypass_url(urls[0], use_cache=use_cache, on_progress=_progress)
            results = [res]
        else:
            # Process up to 3 links concurrently for multi-link posts
            sem = asyncio.Semaphore(3)

            async def _one(idx: int, u: str) -> BypassResult:
                async with sem:
                    await _progress(f"Solving link {idx}/{len(urls)}...")
                    return await self.engine.bypass_url(u, use_cache=use_cache)

            results = list(await asyncio.gather(*(_one(i + 1, u) for i, u in enumerate(urls))))

        final_html = (
            format_multi_results(results, original_text=original_text, truncated_count=truncated_count)
            if (len(results) > 1 or truncated_count > 0 or original_text)
            else format_single_result(results[0])
        )
        keyboard = self._build_result_keyboard(results)

        try:
            await status_msg.edit_text(
                final_html,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                link_preview_options=NO_PREVIEW,
            )
        except BadRequest as exc:
            logger.warning("HTML edit fallback triggered: %s", exc)
            await status_msg.edit_text(
                final_html,
                link_preview_options=NO_PREVIEW,
            )

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data:
            return

        data = query.data
        if data == "nav:help":
            await query.answer()
            if query.message:
                await query.message.reply_text(
                    self._help_text(context.bot.username),
                    parse_mode=ParseMode.HTML,
                    link_preview_options=NO_PREVIEW,
                )
            return

        if data == "nav:stats":
            await query.answer()
            if query.message:
                await query.message.reply_text(
                    self._stats_text(),
                    parse_mode=ParseMode.HTML,
                )
            return

        if data.startswith("retry:"):
            key = data.split(":", 1)[1]
            orig_url = self._retry_urls.get(key)
            if not orig_url:
                await query.answer("Link expired from retry memory — send the link again!", show_alert=True)
                return

            user = query.from_user
            if user and not self.config.is_admin(user.id):
                allowed, retry_after = self.rate_limiter.check(user.id)
                if not allowed:
                    await query.answer(f"Please wait {retry_after}s before retrying.", show_alert=True)
                    return

            await query.answer("🔄 Re-bypassing without cache...")
            if query.message:
                try:
                    await query.message.edit_text(
                        f"🔄 <b>Re-bypassing fresh...</b>\n<code>{html.escape(orig_url)}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                except TelegramError:
                    pass
                res = await self.engine.bypass_url(orig_url, use_cache=False)
                await query.message.edit_text(
                    format_single_result(res),
                    parse_mode=ParseMode.HTML,
                    reply_markup=self._build_result_keyboard([res]),
                    link_preview_options=NO_PREVIEW,
                )

    async def on_inline_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        iq = update.inline_query
        if not iq:
            return
        q = (iq.query or "").strip()
        urls = extract_urls(q)
        if not urls:
            return

        target_url = urls[0]
        res = await self.engine.bypass_url(target_url, use_cache=True)
        title = "✅ Bypassed Destination Ready" if res.success else "⚠️ Could Not Bypass Link"
        desc = res.final_url if res.success else (res.error or target_url)
        article = InlineQueryResultArticle(
            id=hashlib.md5(target_url.encode("utf-8")).hexdigest(),
            title=title,
            description=desc[:120],
            input_message_content=InputTextMessageContent(
                message_text=format_single_result(res),
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
            ),
            reply_markup=(
                InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Open Bypassed Link", url=res.final_url)]])
                if res.success
                else None
            ),
        )
        try:
            await iq.answer([article], cache_time=60, is_personal=False)
        except TelegramError as exc:
            logger.debug("Inline query answer failed: %s", exc)

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error("Unhandled Telegram update error: %s", context.error, exc_info=context.error)
