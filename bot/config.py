"""Configuration loader for the Bypass Shortlinks + Video-to-Link + VIP Telegram Bot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Set

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")


def _parse_int_set(raw: str) -> Set[int]:
    result: Set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.add(int(part))
        except ValueError:
            pass
    return result


def _parse_str_list(raw: str) -> List[str]:
    return [p.strip() for p in (raw or "").split(",") if p.strip()]


def _parse_optional_int(raw: str) -> Optional[int]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


@dataclass
class BotConfig:
    bot_token: str = ""
    public_base_url: str = ""
    telegram_api_base_url: str = "https://api.telegram.org"

    # Bypass Engine
    engine_mode: str = "hybrid"  # "hybrid" | "http" | "browser"
    browser_concurrency: int = 4
    http_timeout: float = 15.0
    bypass_timeout: float = 45.0
    max_links_per_message: int = 10
    rate_limit_per_minute: int = 15
    cache_ttl_seconds: int = 3600
    cache_max_size: int = 5000
    group_auto_bypass: bool = False

    # Video-to-Link + Hot-Cache + Multi-Bot Worker Pool
    storage_channel_id: Optional[int] = None
    worker_bot_tokens: List[str] = field(default_factory=list)
    video_cache_dir: Path = REPO_ROOT / "data" / "video_cache"
    max_video_cache_gb: float = 120.0
    max_concurrent_streams: int = 200
    video_link_expiry_hours: int = 0

    # Plans, Quotas & Dynamic Expiring QR Payment
    enforce_limits: bool = True
    free_daily_bypass_limit: int = 3
    free_daily_video_limit: int = 1
    vip_daily_bypass_limit: int = 250
    vip_daily_video_limit: int = 60
    vip_price_inr: int = 35
    vip_duration_days: int = 30
    qr_expiry_seconds: int = 300
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""

    # Access, DB & Server
    allowed_users: Set[int] = field(default_factory=set)
    admin_ids: Set[int] = field(default_factory=set)
    database_path: Path = REPO_ROOT / "data" / "bot.db"
    webhook_url: str = ""
    webhook_secret: str = ""
    host: str = "0.0.0.0"
    port: int = 8080
    repo_root: Path = REPO_ROOT

    @classmethod
    def from_env(cls) -> "BotConfig":
        engine_mode = os.getenv("ENGINE_MODE", "hybrid").strip().lower()
        if engine_mode not in {"hybrid", "http", "browser"}:
            engine_mode = "hybrid"

        token = os.getenv("BOT_TOKEN", "").strip()
        if token == "your_telegram_bot_token_here":
            token = ""

        db_raw = os.getenv("DATABASE_PATH", "data/bot.db").strip() or "data/bot.db"
        db_path = Path(db_raw) if Path(db_raw).is_absolute() else (REPO_ROOT / db_raw)

        cache_raw = os.getenv("VIDEO_CACHE_DIR", "data/video_cache").strip() or "data/video_cache"
        cache_dir = Path(cache_raw) if Path(cache_raw).is_absolute() else (REPO_ROOT / cache_raw)

        return cls(
            bot_token=token,
            public_base_url=os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
            telegram_api_base_url=(
                os.getenv("TELEGRAM_API_BASE_URL", "https://api.telegram.org").strip().rstrip("/")
                or "https://api.telegram.org"
            ),
            engine_mode=engine_mode,
            browser_concurrency=max(1, int(os.getenv("BROWSER_CONCURRENCY", "4"))),
            http_timeout=max(3.0, float(os.getenv("HTTP_TIMEOUT", "15"))),
            bypass_timeout=max(8.0, float(os.getenv("BYPASS_TIMEOUT", "45"))),
            max_links_per_message=max(1, int(os.getenv("MAX_LINKS_PER_MESSAGE", "10"))),
            rate_limit_per_minute=max(1, int(os.getenv("RATE_LIMIT_PER_MINUTE", "15"))),
            cache_ttl_seconds=max(0, int(os.getenv("CACHE_TTL_SECONDS", "3600"))),
            cache_max_size=max(50, int(os.getenv("CACHE_MAX_SIZE", "5000"))),
            group_auto_bypass=_parse_bool(os.getenv("GROUP_AUTO_BYPASS"), default=False),
            storage_channel_id=_parse_optional_int(os.getenv("STORAGE_CHANNEL_ID", "")),
            worker_bot_tokens=_parse_str_list(os.getenv("WORKER_BOT_TOKENS", "")),
            video_cache_dir=cache_dir,
            max_video_cache_gb=max(0.5, float(os.getenv("MAX_VIDEO_CACHE_GB", "120"))),
            max_concurrent_streams=max(5, int(os.getenv("MAX_CONCURRENT_STREAMS", "200"))),
            video_link_expiry_hours=max(0, int(os.getenv("VIDEO_LINK_EXPIRY_HOURS", "0"))),
            enforce_limits=_parse_bool(os.getenv("ENFORCE_LIMITS"), default=True),
            free_daily_bypass_limit=max(0, int(os.getenv("FREE_DAILY_BYPASS_LIMIT", "3"))),
            free_daily_video_limit=max(0, int(os.getenv("FREE_DAILY_VIDEO_LIMIT", "1"))),
            vip_daily_bypass_limit=max(1, int(os.getenv("VIP_DAILY_BYPASS_LIMIT", "250"))),
            vip_daily_video_limit=max(1, int(os.getenv("VIP_DAILY_VIDEO_LIMIT", "60"))),
            vip_price_inr=max(1, int(os.getenv("VIP_PRICE_INR", "35"))),
            vip_duration_days=max(1, int(os.getenv("VIP_DURATION_DAYS", "30"))),
            qr_expiry_seconds=max(180, int(os.getenv("QR_EXPIRY_SECONDS", "300"))),
            razorpay_key_id=os.getenv("RAZORPAY_KEY_ID", "").strip(),
            razorpay_key_secret=os.getenv("RAZORPAY_KEY_SECRET", "").strip(),
            razorpay_webhook_secret=os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip(),
            allowed_users=_parse_int_set(os.getenv("ALLOWED_USERS", "")),
            admin_ids=_parse_int_set(os.getenv("ADMIN_IDS", "")),
            database_path=db_path,
            webhook_url=os.getenv("WEBHOOK_URL", "").strip().rstrip("/"),
            webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
            host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=int(os.getenv("PORT", "8080")),
            repo_root=REPO_ROOT,
        )

    @property
    def razorpay_configured(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret)

    def is_user_allowed(self, user_id: int | None, chat_id: int | None = None) -> bool:
        if not self.allowed_users:
            return True
        if user_id and (user_id in self.allowed_users or user_id in self.admin_ids):
            return True
        if chat_id and chat_id in self.allowed_users:
            return True
        return False

    def is_admin(self, user_id: int | None) -> bool:
        return bool(user_id and user_id in self.admin_ids)
