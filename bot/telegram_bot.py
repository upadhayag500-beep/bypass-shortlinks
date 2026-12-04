"""Telegram Bot handlers: Bypass + Video-to-Link + Dynamic Expiring QR VIP + /check + /dmca + /storage."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import html
import io
import logging
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Sequence, Set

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
    AIORateLimiter,
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from bot.config import BotConfig
from bot.database import BotDatabase, UserProfile, VideoRecord
from bot.domains import extract_urls, get_registry
from bot.engine import BypassEngine, BypassResult
from bot.formatter import RateLimiter, format_multi_results, format_single_result
from bot.http_bypasser import unwrap_url_params
from bot.payments import RazorpayQRManager, generate_qr_png_bytes
from bot.system_stats import collect_vps_stats, format_vps_stats_telegram
from bot.video_stream import VideoStreamManager

logger = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def _fmt_ts(ts: int) -> str:
    if ts <= 0:
        return "Never"
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    dt = datetime.datetime.fromtimestamp(ts, tz=ist)
    return dt.strftime("%d %b %Y, %I:%M %p IST")


def _extract_message_urls(msg: Message | None, bot_username: str | None = None) -> tuple[List[str], str]:
    """Extract URLs from both message text/caption AND hidden text_link entities."""
    if msg is None:
        return [], ""

    raw_text = msg.text or msg.caption or ""
    entities: Sequence[MessageEntity] = list(msg.entities or []) + list(msg.caption_entities or [])

    extra_urls: List[str] = []
    for ent in entities:
        if ent.type == MessageEntity.TEXT_LINK and ent.url:
            extra_urls.append(ent.url)
        elif ent.type == MessageEntity.URL and raw_text:
            try:
                extra_urls.append(msg.parse_entity(ent))
            except Exception:
                pass

    return extract_urls(raw_text, extra_entity_urls=extra_urls, bot_username=bot_username), raw_text


class TelegramBypassBot:
    """All-in-One Telegram Bot: Shortlink Bypass + Video-to-Link + Dynamic QR VIP + DMCA + Storage."""

    def __init__(
        self,
        config: BotConfig,
        engine: BypassEngine,
        db: Optional[BotDatabase] = None,
        stream_mgr: Optional[VideoStreamManager] = None,
        payment_mgr: Optional[RazorpayQRManager] = None,
    ) -> None:
        self.config = config
        self.engine = engine
        self.db = db or BotDatabase(config.database_path)
        self.stream_mgr = stream_mgr or VideoStreamManager(config, self.db)
        self.payment_mgr = payment_mgr or RazorpayQRManager(config, self.db)
        self.registry = get_registry()
        self.rate_limiter = RateLimiter(max_per_minute=config.rate_limit_per_minute)
        self.group_auto_enabled: Set[int] = set()
        self._retry_urls: OrderedDict[str, str] = OrderedDict()
        self._tg_app: Optional[Application] = None

        self.payment_mgr.set_callbacks(
            on_paid=self._notify_qr_paid,
            on_expired=self._notify_qr_expired,
        )

    def _public_base_url(self) -> str:
        if self.config.public_base_url:
            return self.config.public_base_url.rstrip("/")
        if self.config.webhook_url:
            return self.config.webhook_url.rstrip("/")
        return f"http://YOUR_VPS_IP:{self.config.port}"

    def _remember_retry_url(self, url: str) -> str:
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
        self._retry_urls[key] = url
        self._retry_urls.move_to_end(key)
        while len(self._retry_urls) > 1000:
            self._retry_urls.popitem(last=False)
        return key

    def _vip_upgrade_keyboard(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"💎 Buy VIP ₹{self.config.vip_price_inr} / {self.config.vip_duration_days} Days (Dynamic QR)",
                        callback_data="vip:buy",
                    )
                ],
                [
                    InlineKeyboardButton("👤 My Plan", callback_data="nav:myplan"),
                    InlineKeyboardButton("🖥️ VPS Storage", callback_data="nav:storage"),
                ],
            ]
        )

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

        builder = (
            Application.builder()
            .token(self.config.bot_token)
            .rate_limiter(AIORateLimiter(max_retries=3))
            .concurrent_updates(True)
            .post_init(self._post_init)
        )

        # Support Local Telegram Bot API Server for <= 2GB Video-to-Link
        if self.config.telegram_api_base_url != "https://api.telegram.org":
            base = self.config.telegram_api_base_url.rstrip("/")
            builder = builder.base_url(f"{base}/bot").base_file_url(f"{base}/file/bot")

        app = builder.build()
        self._tg_app = app

        # User Commands
        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler(["bypass", "b"], self.cmd_bypass))
        app.add_handler(CommandHandler(["plan", "buy", "vip"], self.cmd_plan))
        app.add_handler(CommandHandler("myplan", self.cmd_myplan))
        app.add_handler(CommandHandler("check", self.cmd_check_video))
        app.add_handler(CommandHandler(["dmca", "report"], self.cmd_dmca))
        app.add_handler(CommandHandler(["storage", "server"], self.cmd_storage))
        app.add_handler(CommandHandler("id", self.cmd_id))
        app.add_handler(CommandHandler("autobypass", self.cmd_autobypass))
        app.add_handler(CommandHandler("ping", self.cmd_ping))
        app.add_handler(CommandHandler("stats", self.cmd_stats))

        # Admin Commands
        app.add_handler(CommandHandler("addvip", self.cmd_addvip))
        app.add_handler(CommandHandler("removevip", self.cmd_removevip))
        app.add_handler(CommandHandler("takedown", self.cmd_takedown))
        app.add_handler(CommandHandler("ban", self.cmd_ban))
        app.add_handler(CommandHandler("unban", self.cmd_unban))
        app.add_handler(CommandHandler("clearcache", self.cmd_clearcache))

        app.add_handler(CallbackQueryHandler(self.on_callback))
        app.add_handler(InlineQueryHandler(self.on_inline_query))

        # Video-to-Link handler (Video, Animation, or Document)
        media_filter = (filters.VIDEO | filters.Document.ALL | filters.ANIMATION) & (~filters.COMMAND)
        app.add_handler(MessageHandler(media_filter, self.on_media_upload))

        # Text / Caption shortlink auto-detect
        msg_filter = (filters.TEXT | filters.CAPTION) & (~filters.COMMAND)
        app.add_handler(MessageHandler(msg_filter, self.on_message))

        app.add_error_handler(self.on_error)
        return app

    async def _post_init(self, app: Application) -> None:
        commands = [
            BotCommand("start", "Start bot & main menu"),
            BotCommand("bypass", "Bypass shortlink(s): /bypass <url> or reply /b"),
            BotCommand("check", "Check any Video ID status: /check VID-XXXX"),
            BotCommand("storage", "Check live VPS Disk Storage, RAM & CPU"),
            BotCommand("buy", "Buy ₹35 Monthly VIP via Dynamic Expiring QR"),
            BotCommand("myplan", "View your VIP validity & daily quota"),
            BotCommand("dmca", "Submit DMCA / copyright takedown: /dmca VID-XXXX <reason>"),
            BotCommand("stats", "View live bot & bypass statistics"),
            BotCommand("help", "Complete usage guide"),
        ]
        try:
            await app.bot.set_my_commands(commands)
            me = await app.bot.get_me()
            logger.info("Telegram Bot ready as @%s (id=%s)", me.username, me.id)
        except Exception as exc:
            logger.warning("Failed setting bot commands: %s", exc)

    async def notify_admins(self, html_text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
        if not self._tg_app or not self.config.admin_ids:
            return
        for admin_id in self.config.admin_ids:
            try:
                await self._tg_app.bot.send_message(
                    chat_id=admin_id,
                    text=html_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    link_preview_options=NO_PREVIEW,
                )
            except Exception as exc:
                logger.debug("Could not message admin %s: %s", admin_id, exc)

    async def _notify_qr_paid(self, order: Dict[str, Any], profile: UserProfile) -> None:
        """Triggered automatically when background poller or webhook confirms a captured payment."""
        if not self._tg_app:
            return
        chat_id = order.get("chat_id") or order.get("user_id")
        msg_id = order.get("message_id")
        pay_id = html.escape(str(order.get("provider_payment_id") or ""))
        oid = html.escape(str(order.get("order_id") or ""))
        amt = int(order.get("amount_paise", 0)) // 100
        exp_str = _fmt_ts(profile.vip_until)

        receipt_html = (
            "🎉 <b>Payment Verified! VIP Activated!</b>\n\n"
            f"🧾 <b>Order ID:</b> <code>{oid}</code>\n"
            f"💳 <b>Payment ID:</b> <code>{pay_id}</code>\n"
            f"💰 <b>Amount Paid:</b> <b>₹{amt}</b>\n"
            f"💎 <b>VIP Valid Until:</b> <b>{exp_str}</b>\n\n"
            "🚀 Enjoy high-speed Shortlink Bypassing &amp; Video-to-Link Streaming!"
        )

        if chat_id and msg_id:
            try:
                await self._tg_app.bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=msg_id,
                    caption=receipt_html,
                    parse_mode=ParseMode.HTML,
                )
                return
            except Exception:
                pass

        if chat_id:
            try:
                await self._tg_app.bot.send_message(
                    chat_id=chat_id,
                    text=receipt_html,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as exc:
                logger.debug("Could not send payment receipt to %s: %s", chat_id, exc)

    async def _notify_qr_expired(self, order: Dict[str, Any]) -> None:
        if not self._tg_app:
            return
        chat_id = order.get("chat_id")
        msg_id = order.get("message_id")
        if not chat_id or not msg_id:
            return
        oid = html.escape(str(order.get("order_id") or ""))
        expired_caption = (
            f"⏰ <b>Dynamic QR Expired (<code>{oid}</code>)</b>\n\n"
            "Yeh QR code safety ke liye 5 minute baad band ho chuka hai. "
            "Naya QR generate karne ke liye neeche button dabayein ya <code>/buy</code> bhejein."
        )
        try:
            await self._tg_app.bot.edit_message_caption(
                chat_id=chat_id,
                message_id=msg_id,
                caption=expired_caption,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔄 Generate Fresh ₹35 QR", callback_data="vip:buy")]]
                ),
            )
        except Exception:
            pass

    def _check_access(self, update: Update) -> bool:
        user = update.effective_user
        chat = update.effective_chat
        return self.config.is_user_allowed(
            user.id if user else None,
            chat.id if chat else None,
        )

    # ─── Core User Commands ──────────────────────────────────────────────────

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        user = update.effective_user
        if not msg:
            return
        if not self._check_access(update):
            await msg.reply_text("⛔ Private bot — access restricted.")
            return

        if user:
            self.db.upsert_user(user.id, user.username or "", user.first_name or "")

        user_name = html.escape(user.first_name if user else "Dost")
        bot_username = context.bot.username or ""

        text = (
            f"👋 <b>Namaste {user_name}! Welcome to All-in-One Bypass &amp; Stream Bot ⚡</b>\n\n"
            "🔗 <b>1. Instant Shortlink Bypass:</b>\n"
            f"Koi bhi shortlink ya post bhejo — {self.registry.total_rules_count}+ sites ke timers/ads skip karke seedha original link milega!\n\n"
            "🎬 <b>2. Video-to-Link (Stream + Direct Download):</b>\n"
            "Koi bhi Video/File bhejo — turant Unique <code>VID-...</code> ID ke saath <b>Online Player</b> &amp; <b>Fast Download Link</b> milega!\n\n"
            "🔍 <b>Public Transparency &amp; Safety:</b>\n"
            "• <code>/check VID-XXXX</code> — Kisi bhi video ki status check karein\n"
            "• <code>/storage</code> — Live VPS Disk Storage, RAM &amp; CPU check karein\n"
            "• <code>/dmca VID-XXXX &lt;reason&gt;</code> — Instant DMCA takedown report\n\n"
            f"🆓 <b>Free Plan:</b> {self.config.free_daily_bypass_limit} Bypasses/day + {self.config.free_daily_video_limit} Video/day\n"
            f"💎 <b>VIP Plan:</b> ₹{self.config.vip_price_inr} / {self.config.vip_duration_days} Days (Instant Dynamic Expiring QR)"
        )

        buttons: List[List[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(
                    f"💎 Get VIP (₹{self.config.vip_price_inr}/mo)",
                    callback_data="vip:buy",
                ),
                InlineKeyboardButton("👤 My Plan", callback_data="nav:myplan"),
            ],
            [
                InlineKeyboardButton("🖥️ Live VPS Storage", callback_data="nav:storage"),
                InlineKeyboardButton("📖 Help & DMCA", callback_data="nav:help"),
            ],
        ]
        if bot_username:
            buttons.append(
                [
                    InlineKeyboardButton(
                        "➕ Add Bot to Group",
                        url=f"https://t.me/{bot_username}?startgroup=true",
                    )
                ]
            )

        await msg.reply_text(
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
            "📖 <b>Complete Bot Commands &amp; Guide</b>\n\n"
            "🔗 <b>Shortlink Bypass:</b>\n"
            "• <b>DM:</b> Seedha link ya multi-link post bhejo\n"
            "• <b>Group:</b> <code>/bypass &lt;link&gt;</code> ya kisi message par reply karke <code>/b</code>\n"
            f"• <b>Inline:</b> <code>{html.escape(handle)} https://shortlink...</code>\n\n"
            "🎬 <b>Video-to-Link + ID Check:</b>\n"
            "• Bot ko DM mein koi bhi Video ya File forward/upload karo → Unique <code>VID-...</code> + Watch/Download links milenge\n"
            "• <code>/check VID-XXXX</code> — Koi bhi user video ki size, views aur active/DMCA status dekh sakta hai\n\n"
            "⚖️ <b>DMCA &amp; Copyright Policy:</b>\n"
            "• <code>/dmca VID-XXXX &lt;reason&gt;</code> — Copyright ya illegal content report karne ke liye\n\n"
            "🖥️ <b>Server &amp; Account:</b>\n"
            "• <code>/storage</code> — Live VPS SSD Storage, Hot-Cache, RAM &amp; CPU\n"
            "• <code>/buy</code> or <code>/plan</code> — ₹35 VIP Dynamic Expiring QR\n"
            "• <code>/myplan</code> — Check VIP expiry &amp; remaining daily quota\n"
            "• <code>/id</code> — Check your Telegram User ID"
        )

    async def cmd_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        user = update.effective_user
        chat = update.effective_chat
        if not msg:
            return
        uid = user.id if user else 0
        cid = chat.id if chat else 0
        await msg.reply_text(
            f"🪪 <b>Your Telegram ID:</b> <code>{uid}</code>\n"
            f"💬 <b>Current Chat ID:</b> <code>{cid}</code>",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_storage(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        stats = collect_vps_stats(
            video_cache_dir=self.config.video_cache_dir,
            max_video_cache_gb=self.config.max_video_cache_gb,
            started_at=self.engine.started_at,
        )
        await msg.reply_text(
            format_vps_stats_telegram(stats),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔄 Refresh Live Storage", callback_data="nav:storage_refresh")]]
            ),
        )

    # ─── Plans, Quotas & Dynamic Expiring QR Payment ─────────────────────────

    def _myplan_text(self, user_id: int, username: str = "", first_name: str = "") -> str:
        prof = self.db.upsert_user(user_id, username, first_name)
        is_adm = self.config.is_admin(user_id)
        if is_adm:
            tier_line = "👑 <b>Owner / Admin (Unlimited)</b>"
            b_lim = "∞"
            v_lim = "∞"
            exp_line = "♾️ Permanent"
        elif prof.is_vip:
            tier_line = "💎 <b>VIP Member (Active)</b>"
            b_lim = str(self.config.vip_daily_bypass_limit)
            v_lim = str(self.config.vip_daily_video_limit)
            exp_line = f"{_fmt_ts(prof.vip_until)} (<code>{prof.vip_days_remaining:.1f} days left</code>)"
        else:
            tier_line = "🆓 <b>Free Plan</b>"
            b_lim = str(self.config.free_daily_bypass_limit)
            v_lim = str(self.config.free_daily_video_limit)
            exp_line = "Not active"

        return (
            "👤 <b>Your Account &amp; Daily Quota</b>\n\n"
            f"🆔 <b>User ID:</b> <code>{prof.user_id}</code>\n"
            f"🏷️ <b>Current Plan:</b> {tier_line}\n"
            f"📅 <b>VIP Valid Till:</b> {exp_line}\n\n"
            f"🔗 <b>Today's Bypass Used:</b> <code>{prof.daily_bypass_used} / {b_lim}</code>\n"
            f"🎬 <b>Today's Video-to-Link Used:</b> <code>{prof.daily_video_used} / {v_lim}</code>\n"
            f"📊 <b>Lifetime Usage:</b> {prof.total_bypasses} bypasses • {prof.total_videos} videos"
        )

    async def cmd_myplan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        user = update.effective_user
        if not msg or not user:
            return
        prof = self.db.upsert_user(user.id, user.username or "", user.first_name or "")
        kb = None if prof.is_vip else self._vip_upgrade_keyboard()
        await msg.reply_text(
            self._myplan_text(user.id, user.username or "", user.first_name or ""),
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )

    async def cmd_plan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        user = update.effective_user
        if not msg or not user:
            return
        await self._send_vip_qr_or_plan(msg, user.id, user.username or "")

    async def _send_vip_qr_or_plan(self, target_msg: Message, user_id: int, username: str = "") -> None:
        price = self.config.vip_price_inr
        days = self.config.vip_duration_days
        exp_mins = max(3, self.config.qr_expiry_seconds // 60)

        if not self.payment_mgr.is_configured:
            # Gateway keys not yet added in .env — show clear plan info
            text = (
                f"💎 <b>VIP Membership — ₹{price} / {days} Days</b>\n\n"
                "✨ <b>VIP Benefits:</b>\n"
                f"• ⚡ High-Speed Shortlink Bypass (up to {self.config.vip_daily_bypass_limit}/day + Bulk Post Replacer)\n"
                f"• 🎬 Instant Video-to-Link Online Player &amp; Direct Download ({self.config.vip_daily_video_limit}/day)\n"
                "• 🚀 Priority Server Queue\n\n"
                "ℹ️ <i>Dynamic UPI QR Gateway abhi Owner dwara configure kiya ja raha hai "
                "(add <code>RAZORPAY_KEY_ID</code> &amp; <code>RAZORPAY_KEY_SECRET</code> in <code>.env</code>).</i>"
            )
            await target_msg.reply_text(text, parse_mode=ParseMode.HTML)
            return

        wait_msg = await target_msg.reply_text(
            f"⏳ <b>Generating your personal ₹{price} Dynamic UPI QR Code...</b>",
            parse_mode=ParseMode.HTML,
        )
        try:
            qr_order = await self.payment_mgr.create_vip_qr(user_id=user_id, username=username)
        except Exception as exc:
            await wait_msg.edit_text(
                f"⚠️ <b>Could not generate Dynamic QR right now:</b>\n<code>{html.escape(str(exc))}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        caption = (
            f"💎 <b>VIP Plan — ₹{qr_order.amount_inr} for {qr_order.duration_days} Days</b>\n\n"
            f"🧾 <b>Order ID:</b> <code>{qr_order.order_id}</code>\n"
            f"💰 <b>Fixed Amount:</b> <b>₹{qr_order.amount_inr}.00</b> (Single-Use UPI QR)\n"
            f"⏰ <b>Auto-Expires At:</b> <code>{_fmt_ts(qr_order.expires_at)}</code> (<i>{exp_mins} mins</i>)\n\n"
            "📲 <b>How to Pay Safely:</b>\n"
            "1. Scan this QR with <b>GPay / PhonePe / Paytm / Any UPI App</b>.\n"
            "2. Payment hote hi <b>5–10 seconds mein VIP automatic chalu</b> ho jayega (ya neeche <b>Verify Now</b> dabayein)!\n"
            "⚠️ <i>Expiry time ke baad yeh QR automatic band ho jaata hai taaki aapka paisa kabhi na phanse.</i>"
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✅ I Have Paid — Verify Now",
                        callback_data=f"verify_qr:{qr_order.order_id}",
                    )
                ]
            ]
        )

        photo_source: Any = (
            io.BytesIO(qr_order.qr_png_bytes)
            if qr_order.qr_png_bytes
            else (qr_order.image_url or io.BytesIO(generate_qr_png_bytes(qr_order.order_id)))
        )

        try:
            await wait_msg.delete()
        except Exception:
            pass

        sent_qr = await target_msg.reply_photo(
            photo=photo_source,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        self.db.attach_qr_message(
            order_id=qr_order.order_id,
            chat_id=sent_qr.chat_id,
            message_id=sent_qr.message_id,
        )

    # ─── Video-to-Link Upload, /check <VID>, and /dmca System ────────────────

    async def on_media_upload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        if not msg or not chat or not user:
            return
        if not self._check_access(update):
            return

        # In groups, only convert video-to-link if sent as reply/caption with /v2l or in Private DM
        if chat.type != ChatType.PRIVATE:
            cap = (msg.caption or "").lower()
            if "/v2l" not in cap and f"@{(context.bot.username or '').lower()}" not in cap:
                return

        file_id = ""
        file_unique_id = ""
        file_name = "video.mp4"
        mime_type = "video/mp4"
        file_size = 0
        duration_sec = 0

        if msg.video:
            file_id = msg.video.file_id
            file_unique_id = msg.video.file_unique_id
            file_name = msg.video.file_name or f"video_{int(time.time())}.mp4"
            mime_type = msg.video.mime_type or "video/mp4"
            file_size = msg.video.file_size or 0
            duration_sec = msg.video.duration or 0
        elif msg.animation:
            file_id = msg.animation.file_id
            file_unique_id = msg.animation.file_unique_id
            file_name = msg.animation.file_name or f"clip_{int(time.time())}.mp4"
            mime_type = msg.animation.mime_type or "video/mp4"
            file_size = msg.animation.file_size or 0
            duration_sec = msg.animation.duration or 0
        elif msg.document:
            file_id = msg.document.file_id
            file_unique_id = msg.document.file_unique_id
            file_name = msg.document.file_name or f"file_{int(time.time())}.bin"
            mime_type = msg.document.mime_type or "application/octet-stream"
            file_size = msg.document.file_size or 0
        else:
            return

        is_adm = self.config.is_admin(user.id)
        allowed, prof, rem_today = self.db.check_and_consume_video_quota(
            user_id=user.id,
            free_limit=self.config.free_daily_video_limit,
            vip_limit=self.config.vip_daily_video_limit,
            enforce=self.config.enforce_limits,
            is_admin=is_adm,
        )
        if not allowed:
            if prof.is_banned:
                await msg.reply_text("⛔ Your account has been suspended due to Terms/DMCA violations.")
                return
            await msg.reply_text(
                "⚠️ <b>Daily Free Video-to-Link Limit Reached!</b>\n\n"
                f"Free users can generate <b>{self.config.free_daily_video_limit}</b> video link per day.\n"
                f"Upgrade to <b>💎 VIP (₹{self.config.vip_price_inr} / {self.config.vip_duration_days} Days)</b> "
                "for high-speed Video-to-Link + Unlimited-feel Shortlink Bypassing!",
                parse_mode=ParseMode.HTML,
                reply_markup=self._vip_upgrade_keyboard(),
            )
            return

        storage_chat_id: Optional[int] = None
        storage_msg_id: Optional[int] = None
        if self.config.storage_channel_id:
            try:
                copied = await context.bot.copy_message(
                    chat_id=self.config.storage_channel_id,
                    from_chat_id=chat.id,
                    message_id=msg.message_id,
                )
                storage_chat_id = self.config.storage_channel_id
                storage_msg_id = copied.message_id
            except Exception as exc:
                logger.warning("Could not copy video to STORAGE_CHANNEL_ID: %s", exc)

        record = self.db.register_video(
            uploader_id=user.id,
            file_id=file_id,
            file_unique_id=file_unique_id,
            file_name=file_name,
            mime_type=mime_type,
            file_size=file_size,
            duration_sec=duration_sec,
            storage_chat_id=storage_chat_id,
            storage_message_id=storage_msg_id,
            expiry_hours=self.config.video_link_expiry_hours,
        )

        base = self._public_base_url()
        watch_url = f"{base}/watch/{record.video_id}"
        dl_url = f"{base}/dl/{record.video_id}"
        size_mb = round(record.file_size / (1024 * 1024), 2)

        reply_html = (
            "✅ <b>Video-to-Link Generated!</b>\n\n"
            f"🆔 <b>Video ID:</b> <code>{record.video_id}</code>\n"
            f"📁 <b>File:</b> <code>{html.escape(record.file_name)}</code> (<b>{size_mb} MB</b>)\n\n"
            f"▶️ <b>Stream Online (Player / VLC / MX):</b>\n{html.escape(watch_url)}\n\n"
            f"⬇️ <b>Direct Download Link:</b>\n{html.escape(dl_url)}\n\n"
            f"🔍 Anyone can verify status via <code>/check {record.video_id}</code>\n"
            f"⚖️ DMCA report: <code>/dmca {record.video_id} &lt;reason&gt;</code>"
        )

        kb_rows: List[List[InlineKeyboardButton]] = []
        if base.startswith(("http://", "https://")) and "YOUR_VPS_IP" not in base:
            kb_rows.append(
                [
                    InlineKeyboardButton("▶️ Watch Online", url=watch_url),
                    InlineKeyboardButton("⬇️ Direct Download", url=f"{dl_url}?download=1"),
                ]
            )
        kb_rows.append(
            [
                InlineKeyboardButton("🔍 Check Status", callback_data=f"vid_check:{record.video_id}"),
                InlineKeyboardButton("🚨 Report DMCA", callback_data=f"vid_dmca_prompt:{record.video_id}"),
            ]
        )

        await msg.reply_text(
            reply_html,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(kb_rows),
            link_preview_options=NO_PREVIEW,
            reply_to_message_id=msg.message_id,
        )

    def _format_video_check(self, video: VideoRecord) -> str:
        size_mb = round(video.file_size / (1024 * 1024), 2)
        if video.status == "dmca_removed":
            status_str = f"🔴 <b>Removed under DMCA</b>\n⚖️ <b>Reason:</b> <i>{html.escape(video.dmca_reason)}</i>"
        elif video.is_expired:
            status_str = "⏰ <b>Expired</b>"
        else:
            status_str = "🟢 <b>Active &amp; Available</b>"

        exp_str = _fmt_ts(video.expires_at) if video.expires_at > 0 else "No Expiry (Active until DMCA)"
        return (
            "🔍 <b>Public Video ID Verification</b>\n\n"
            f"🆔 <b>Video ID:</b> <code>{video.video_id}</code>\n"
            f"📄 <b>File Name:</b> <code>{html.escape(video.file_name)}</code>\n"
            f"📦 <b>Size:</b> <b>{size_mb} MB</b> (<code>{html.escape(video.mime_type)}</code>)\n"
            f"👁️ <b>Streams / Downloads:</b> <code>{video.views_count}</code>\n"
            f"🕒 <b>Uploaded:</b> <code>{_fmt_ts(video.created_at)}</code>\n"
            f"⏳ <b>Expires:</b> <code>{exp_str}</code>\n"
            f"📡 <b>Status:</b> {status_str}"
        )

    async def cmd_check_video(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        if not context.args:
            await msg.reply_text(
                "ℹ️ <b>Usage:</b> <code>/check VID-XXXXXXXX</code>\nKisi bhi video ki live status aur info dekhne ke liye ID daalein.",
                parse_mode=ParseMode.HTML,
            )
            return

        vid = context.args[0].strip().upper()
        video = self.db.get_video(vid)
        if not video:
            await msg.reply_text(
                f"❌ Video ID <code>{html.escape(vid)}</code> database mein nahi mili.",
                parse_mode=ParseMode.HTML,
            )
            return

        kb_rows: List[List[InlineKeyboardButton]] = []
        base = self._public_base_url()
        if video.is_accessible and base.startswith(("http://", "https://")) and "YOUR_VPS_IP" not in base:
            kb_rows.append([InlineKeyboardButton("▶️ Open Video", url=f"{base}/watch/{video.video_id}")])
        if video.status == "active":
            kb_rows.append(
                [InlineKeyboardButton("🚨 Report DMCA / Abuse", callback_data=f"vid_dmca_prompt:{video.video_id}")]
            )

        await msg.reply_text(
            self._format_video_check(video),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(kb_rows) if kb_rows else None,
        )

    async def cmd_dmca(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        user = update.effective_user
        if not msg or not user:
            return

        if len(context.args or []) < 2:
            await msg.reply_text(
                "⚖️ <b>DMCA / Copyright Takedown Notice</b>\n\n"
                "Format:\n<code>/dmca VID-XXXXXXXX Copyright owner / abuse details...</code>\n\n"
                "Example:\n<code>/dmca VID-8F29A4C1 Unauthorized copyrighted video owned by XYZ Studio</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        vid = context.args[0].strip().upper()
        reason = " ".join(context.args[1:]).strip()
        video = self.db.get_video(vid)
        if not video:
            await msg.reply_text(
                f"❌ Video ID <code>{html.escape(vid)}</code> exist nahi karti.",
                parse_mode=ParseMode.HTML,
            )
            return

        if video.status == "dmca_removed":
            await msg.reply_text(
                f"ℹ️ Video <code>{video.video_id}</code> pehle hi DMCA ke tahat hatayi ja chuki hai.",
                parse_mode=ParseMode.HTML,
            )
            return

        contact = f"@{user.username}" if user.username else f"tg_user_{user.id}"
        report_id = self.db.create_dmca_report(
            video_id=video.video_id,
            reason=reason,
            reporter_id=user.id,
            reporter_contact=contact,
        )

        await msg.reply_text(
            "✅ <b>DMCA Report Registered!</b>\n\n"
            f"🎫 <b>Ticket ID:</b> <code>{report_id}</code>\n"
            f"🆔 <b>Video ID:</b> <code>{video.video_id}</code>\n"
            "Admin ko turant alert bhej diya gaya hai — valid hone par file turant server se hata di jayegi.",
            parse_mode=ParseMode.HTML,
        )

        admin_alert = (
            f"🚨 <b>New DMCA Report ({report_id})</b>\n\n"
            f"🆔 <b>Video ID:</b> <code>{video.video_id}</code>\n"
            f"📁 <b>File:</b> <code>{html.escape(video.file_name)}</code>\n"
            f"👤 <b>Uploader ID:</b> <code>{video.uploader_id}</code>\n"
            f"📩 <b>Reporter:</b> {html.escape(contact)} (<code>{user.id}</code>)\n"
            f"📝 <b>Reason:</b> {html.escape(reason)}"
        )
        admin_kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"🗑️ Take Down {video.video_id} Now",
                        callback_data=f"adm_dmca_del:{video.video_id}",
                    ),
                    InlineKeyboardButton(
                        "✅ Dismiss",
                        callback_data=f"adm_dmca_ok:{report_id}",
                    ),
                ]
            ]
        )
        await self.notify_admins(admin_alert, reply_markup=admin_kb)

    # ─── Admin Management Commands ───────────────────────────────────────────

    def _require_admin(self, update: Update) -> bool:
        user = update.effective_user
        return bool(user and self.config.is_admin(user.id))

    async def cmd_addvip(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        if not self._require_admin(update):
            await msg.reply_text("⛔ Admin-only command. (Set your ID in `ADMIN_IDS` inside `.env` — check `/id`).")
            return
        if not context.args:
            await msg.reply_text("Usage: `/addvip <user_id> [days=30]`")
            return
        try:
            target_uid = int(context.args[0])
            days = int(context.args[1]) if len(context.args) > 1 else self.config.vip_duration_days
        except ValueError:
            await msg.reply_text("⚠️ Invalid user_id or days.")
            return

        prof = self.db.grant_vip_days(target_uid, days)
        await msg.reply_text(
            f"✅ Granted <b>+{days} days VIP</b> to <code>{target_uid}</code>!\n"
            f"Valid till: <b>{_fmt_ts(prof.vip_until)}</b>",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_removevip(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg or not self._require_admin(update):
            return
        if not context.args:
            await msg.reply_text("Usage: `/removevip <user_id>`")
            return
        try:
            target_uid = int(context.args[0])
        except ValueError:
            return
        self.db.revoke_vip(target_uid)
        await msg.reply_text(f"✅ VIP removed for <code>{target_uid}</code>.", parse_mode=ParseMode.HTML)

    async def cmd_takedown(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg or not self._require_admin(update):
            return
        if not context.args:
            await msg.reply_text("Usage: `/takedown VID-XXXXXXXX [reason]`")
            return
        vid = context.args[0].strip().upper()
        reason = " ".join(context.args[1:]).strip() or "Removed by Admin under DMCA / Terms policy."
        ok = self.db.takedown_video(vid, reason=reason)
        self.stream_mgr.evict_cached_video(vid)
        if ok:
            await msg.reply_text(
                f"🗑️ Video <code>{html.escape(vid)}</code> permanently disabled &amp; evicted from VPS cache.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await msg.reply_text(f"❌ Video <code>{html.escape(vid)}</code> not found.", parse_mode=ParseMode.HTML)

    async def cmd_ban(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg or not self._require_admin(update) or not context.args:
            return
        try:
            uid = int(context.args[0])
            self.db.set_ban(uid, True)
            await msg.reply_text(f"🚫 User <code>{uid}</code> banned.", parse_mode=ParseMode.HTML)
        except ValueError:
            pass

    async def cmd_unban(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg or not self._require_admin(update) or not context.args:
            return
        try:
            uid = int(context.args[0])
            self.db.set_ban(uid, False)
            await msg.reply_text(f"✅ User <code>{uid}</code> unbanned.", parse_mode=ParseMode.HTML)
        except ValueError:
            pass

    # ─── Existing Bypass, Ping, Stats, Group & Callback Handlers ─────────────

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
        db_sum = self.db.get_db_summary()
        uptime = int(h["uptime_seconds"])  # type: ignore[arg-type]
        hours, rem = divmod(uptime, 3600)
        mins, secs = divmod(rem, 60)
        browser_state = (
            "🟢 Active"
            if h["browser_available"] is True
            else ("🟡 Standby (Lazy Start)" if h["browser_available"] is None else "⚪ HTTP Mode")
        )
        return (
            "📊 <b>Bot Live Statistics</b>\n\n"
            f"⏱ <b>Uptime:</b> <code>{hours}h {mins}m {secs}s</code>\n"
            f"⚙️ <b>Engine:</b> <code>{h['engine_mode']}</code> ({browser_state})\n"
            f"🛡 <b>Shortener Rules:</b> <code>{h['supported_rules']}</code>\n\n"
            f"🔗 <b>Bypassed Links:</b> <code>{stats['successful']}</code> "
            f"(💾 Cache/Coalesced: <code>{stats['cache_hits'] + stats.get('inflight_coalesced', 0)}</code>)\n"
            f"🎬 <b>Active Videos:</b> <code>{db_sum['active_videos']}</code> "
            f"(⚖️ DMCA Removed: <code>{db_sum['dmca_removed_videos']}</code>)\n"
            f"👥 <b>Total Users:</b> <code>{db_sum['total_users']}</code> "
            f"(💎 Active VIPs: <code>{db_sum['active_vips']}</code>)"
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
                # Check if user typed a bare VID-XXXX ID directly!
                raw_up = (source_text or "").strip().upper()
                if raw_up.startswith("VID-") and len(raw_up) <= 20:
                    vid_rec = self.db.get_video(raw_up)
                    if vid_rec:
                        await msg.reply_text(self._format_video_check(vid_rec), parse_mode=ParseMode.HTML)
                        return
                await msg.reply_text(
                    "🔗 Koi <b>shortlink</b> bhejo bypass karne ke liye, ya koi <b>Video/File</b> bhejo stream link banane ke liye!",
                    parse_mode=ParseMode.HTML,
                )
            return

        if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
            mentioned = bool(bot_username and f"@{bot_username.lower()}" in (source_text or "").lower())
            auto_on = self.config.group_auto_bypass or (chat.id in self.group_auto_enabled)
            if not mentioned and not auto_on:
                return
            if not mentioned:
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

        is_adm = bool(user and self.config.is_admin(user.id))

        if user and not is_adm:
            allowed_rate, retry_after = self.rate_limiter.check(user.id)
            if not allowed_rate:
                await msg.reply_text(
                    f"⏳ Slow down bro! Rate limit reached — please wait <b>{retry_after}s</b>.",
                    parse_mode=ParseMode.HTML,
                )
                return

        truncated_count = 0
        if len(urls) > self.config.max_links_per_message:
            truncated_count = len(urls) - self.config.max_links_per_message
            urls = urls[: self.config.max_links_per_message]

        # Enforce Daily Free (3/day) vs VIP (250/day) Bypass Quota
        if user:
            allowed_quota, prof, _rem = self.db.check_and_consume_bypass_quota(
                user_id=user.id,
                count=len(urls),
                free_limit=self.config.free_daily_bypass_limit,
                vip_limit=self.config.vip_daily_bypass_limit,
                enforce=self.config.enforce_limits,
                is_admin=is_adm,
            )
            if not allowed_quota:
                if prof.is_banned:
                    await msg.reply_text("⛔ Your account is suspended.")
                    return
                if prof.is_vip:
                    await msg.reply_text(
                        f"⚠️ Daily VIP fair-use limit (<code>{self.config.vip_daily_bypass_limit}</code> links/day) reached. Resets at midnight IST!",
                        parse_mode=ParseMode.HTML,
                    )
                else:
                    rem_free = max(0, self.config.free_daily_bypass_limit - prof.daily_bypass_used)
                    extra_note = (
                        f"Aapke paas aaj sirf <b>{rem_free}</b> free bypass bacha hai (aapne {len(urls)} links bheje hain).\n\n"
                        if rem_free > 0
                        else f"Aapki aaj ki <b>{self.config.free_daily_bypass_limit}/{self.config.free_daily_bypass_limit} Free Shortlink Limit</b> poori ho gayi hai!\n\n"
                    )
                    await msg.reply_text(
                        "🔒 <b>Daily Free Limit Reached!</b>\n\n"
                        f"{extra_note}"
                        f"💎 <b>₹{self.config.vip_price_inr} / {self.config.vip_duration_days} Days VIP</b> lein — "
                        "instant Dynamic QR scan karein aur turant high-speed Bypass + Video-to-Link unlock karein!",
                        parse_mode=ParseMode.HTML,
                        reply_markup=self._vip_upgrade_keyboard(),
                    )
                return

        status_msg = await msg.reply_text(
            f"⏳ <b>Bypassing {len(urls)} link{'s' if len(urls) > 1 else ''}...</b>",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )

        last_edit_ts = time.monotonic()

        async def _progress(note: str) -> None:
            nonlocal last_edit_ts
            now = time.monotonic()
            if now - last_edit_ts < 1.8:
                return
            last_edit_ts = now
            try:
                await status_msg.edit_text(
                    f"⏳ <b>Bypassing...</b>\n<i>{html.escape(note)}</i>",
                    parse_mode=ParseMode.HTML,
                )
            except TelegramError:
                pass

        if len(urls) == 1:
            res = await self.engine.bypass_url(urls[0], use_cache=use_cache, on_progress=_progress)
            results = [res]
        else:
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
        except BadRequest:
            await status_msg.edit_text(final_html, link_preview_options=NO_PREVIEW)

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        user = update.effective_user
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
                await query.message.reply_text(self._stats_text(), parse_mode=ParseMode.HTML)
            return

        if data == "nav:myplan" and user:
            await query.answer()
            if query.message:
                prof = self.db.upsert_user(user.id, user.username or "", user.first_name or "")
                await query.message.reply_text(
                    self._myplan_text(user.id, user.username or "", user.first_name or ""),
                    parse_mode=ParseMode.HTML,
                    reply_markup=None if prof.is_vip else self._vip_upgrade_keyboard(),
                )
            return

        if data in {"nav:storage", "nav:storage_refresh"}:
            await query.answer("Refreshing live VPS telemetry...")
            stats = collect_vps_stats(
                video_cache_dir=self.config.video_cache_dir,
                max_video_cache_gb=self.config.max_video_cache_gb,
                started_at=self.engine.started_at,
            )
            txt = format_vps_stats_telegram(stats)
            kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔄 Refresh Live Storage", callback_data="nav:storage_refresh")]]
            )
            if query.message:
                if data == "nav:storage_refresh":
                    try:
                        await query.message.edit_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
                        return
                    except TelegramError:
                        pass
                await query.message.reply_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
            return

        if data == "vip:buy" and user:
            await query.answer()
            if query.message:
                await self._send_vip_qr_or_plan(query.message, user.id, user.username or "")
            return

        if data.startswith("verify_qr:"):
            order_id = data.split(":", 1)[1]
            status, order, prof = await self.payment_mgr.check_and_verify_order(order_id)
            if status in {"paid_new", "paid_already"} and order and prof:
                await query.answer("🎉 Payment Verified! VIP Activated!", show_alert=True)
                await self._notify_qr_paid(order, prof)
            elif status == "expired":
                await query.answer(
                    "⏰ Yeh QR expire ho chuka hai! Naya QR generate karne ke liye /buy bhejein.",
                    show_alert=True,
                )
                if order:
                    await self._notify_qr_expired(order)
            elif status == "pending":
                await query.answer(
                    "⏳ Payment abhi bank/UPI se confirm nahi hua hai. Pay karne ke 5-10 sec baad dobara dabayein!",
                    show_alert=True,
                )
            else:
                await query.answer("⚠️ Unable to verify right now — try again in a few seconds.", show_alert=True)
            return

        if data.startswith("vid_check:"):
            vid = data.split(":", 1)[1]
            video = self.db.get_video(vid)
            await query.answer()
            if query.message and video:
                await query.message.reply_text(self._format_video_check(video), parse_mode=ParseMode.HTML)
            return

        if data.startswith("vid_dmca_prompt:"):
            vid = data.split(":", 1)[1]
            await query.answer()
            if query.message:
                await query.message.reply_text(
                    f"⚖️ Video <code>{html.escape(vid)}</code> report karne ke liye yeh command bhejein:\n\n"
                    f"<code>/dmca {html.escape(vid)} Write your copyright/abuse reason here</code>",
                    parse_mode=ParseMode.HTML,
                )
            return

        if data.startswith("adm_dmca_del:"):
            if not user or not self.config.is_admin(user.id):
                await query.answer("⛔ Admin only!", show_alert=True)
                return
            vid = data.split(":", 1)[1]
            self.db.takedown_video(vid, reason="Removed by Admin following DMCA review.")
            self.stream_mgr.evict_cached_video(vid)
            await query.answer(f"🗑️ {vid} removed!", show_alert=True)
            if query.message:
                try:
                    await query.message.edit_text(
                        query.message.text_html + f"\n\n✅ <b>ACTION TAKEN:</b> <code>{html.escape(vid)}</code> removed &amp; cache deleted.",
                        parse_mode=ParseMode.HTML,
                    )
                except TelegramError:
                    pass
            return

        if data.startswith("adm_dmca_ok:"):
            if not user or not self.config.is_admin(user.id):
                await query.answer("⛔ Admin only!", show_alert=True)
                return
            rep_id = data.split(":", 1)[1]
            self.db.dismiss_dmca_report(rep_id)
            await query.answer("Report dismissed.")
            if query.message:
                try:
                    await query.message.edit_text(
                        query.message.text_html + f"\n\n☑️ <b>DISMISSED</b> ({html.escape(rep_id)})",
                        parse_mode=ParseMode.HTML,
                    )
                except TelegramError:
                    pass
            return

        if data.startswith("retry:"):
            key = data.split(":", 1)[1]
            orig_url = self._retry_urls.get(key)
            if not orig_url:
                await query.answer("Link expired from retry memory — send the link again!", show_alert=True)
                return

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
