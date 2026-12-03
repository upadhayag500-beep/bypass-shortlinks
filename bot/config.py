"""Configuration loader for the Bypass Shortlinks Telegram Bot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Set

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


def _parse_bool(raw: str, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


@dataclass
class BotConfig:
    bot_token: str = ""
    engine_mode: str = "hybrid"  # "hybrid" | "http" | "browser"
    browser_concurrency: int = 2
    http_timeout: float = 15.0
    bypass_timeout: float = 45.0
    max_links_per_message: int = 10
    rate_limit_per_minute: int = 12
    cache_ttl_seconds: int = 3600
    cache_max_size: int = 2000
    group_auto_bypass: bool = False
    allowed_users: Set[int] = field(default_factory=set)
    admin_ids: Set[int] = field(default_factory=set)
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

        return cls(
            bot_token=token,
            engine_mode=engine_mode,
            browser_concurrency=max(1, int(os.getenv("BROWSER_CONCURRENCY", "2"))),
            http_timeout=max(3.0, float(os.getenv("HTTP_TIMEOUT", "15"))),
            bypass_timeout=max(8.0, float(os.getenv("BYPASS_TIMEOUT", "45"))),
            max_links_per_message=max(1, int(os.getenv("MAX_LINKS_PER_MESSAGE", "10"))),
            rate_limit_per_minute=max(1, int(os.getenv("RATE_LIMIT_PER_MINUTE", "12"))),
            cache_ttl_seconds=max(0, int(os.getenv("CACHE_TTL_SECONDS", "3600"))),
            cache_max_size=max(50, int(os.getenv("CACHE_MAX_SIZE", "2000"))),
            group_auto_bypass=_parse_bool(os.getenv("GROUP_AUTO_BYPASS"), default=False),
            allowed_users=_parse_int_set(os.getenv("ALLOWED_USERS", "")),
            admin_ids=_parse_int_set(os.getenv("ADMIN_IDS", "")),
            webhook_url=os.getenv("WEBHOOK_URL", "").strip().rstrip("/"),
            webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
            host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=int(os.getenv("PORT", "8080")),
            repo_root=REPO_ROOT,
        )

    def is_user_allowed(self, user_id: int | None, chat_id: int | None = None) -> bool:
        """If ALLOWED_USERS is empty, bot is public for everyone."""
        if not self.allowed_users:
            return True
        if user_id and user_id in self.allowed_users:
            return True
        if user_id and user_id in self.admin_ids:
            return True
        if chat_id and chat_id in self.allowed_users:
            return True
        return False

    def is_admin(self, user_id: int | None) -> bool:
        return bool(user_id and user_id in self.admin_ids)
