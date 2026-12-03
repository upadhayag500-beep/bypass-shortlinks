"""Entrypoint for the Bypass Shortlinks Telegram Bot (`python -m bot`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from typing import Optional

from telegram import Update

from bot.config import BotConfig
from bot.engine import BypassEngine
from bot.telegram_bot import TelegramBypassBot
from bot.web_server import BotWebServer


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def _run_cli_single(url: str, config: BotConfig) -> int:
    engine = BypassEngine(config)
    try:
        res = await engine.bypass_url(url, use_cache=False)
        print(json.dumps(res.to_dict(), indent=2))
        return 0 if res.success else 1
    finally:
        await engine.close()


async def _run_service(config: BotConfig, web_only: bool = False) -> None:
    logger = logging.getLogger("bot.main")
    engine = BypassEngine(config)
    tg_wrapper: Optional[TelegramBypassBot] = None
    tg_app = None

    if config.bot_token and not web_only:
        tg_wrapper = TelegramBypassBot(config, engine)
        tg_app = tg_wrapper.build_application()
    else:
        logger.warning(
            "BOT_TOKEN is not set yet. Running Web Dashboard & Health Server only on %s:%d. "
            "Add BOT_TOKEN to .env to connect Telegram!",
            config.host,
            config.port,
        )

    web_server = BotWebServer(config, engine, tg_app=tg_app)
    await web_server.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        if tg_app is not None:
            await tg_app.initialize()
            await tg_app.post_init(tg_app)  # Ensure commands & bot metadata are loaded
            await tg_app.start()
            web_server.telegram_connected = True
            web_server.bot_username = tg_app.bot.username

            if config.webhook_url:
                hook_endpoint = f"{config.webhook_url}/telegram/webhook"
                await tg_app.bot.set_webhook(
                    url=hook_endpoint,
                    secret_token=config.webhook_secret or None,
                    allowed_updates=Update.ALL_TYPES,
                    drop_pending_updates=True,
                )
                logger.info("Telegram Webhook registered at %s", hook_endpoint)
            elif tg_app.updater is not None:
                await tg_app.bot.delete_webhook(drop_pending_updates=True)
                await tg_app.updater.start_polling(
                    allowed_updates=Update.ALL_TYPES,
                    drop_pending_updates=True,
                )
                logger.info("Telegram Bot Long-Polling started!")

        await stop_event.wait()
    finally:
        logger.info("Shutting down Bypass Shortlinks Bot...")
        if tg_app is not None:
            try:
                if tg_app.updater is not None and tg_app.updater.running:
                    await tg_app.updater.stop()
                await tg_app.stop()
                await tg_app.shutdown()
            except Exception as exc:
                logger.debug("Telegram shutdown warning: %s", exc)
        await web_server.stop()
        await engine.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Bypass Shortlinks — Hybrid Telegram Bot")
    parser.add_argument("--url", help="Bypass a single URL from the CLI and print JSON output")
    parser.add_argument("--web-only", action="store_true", help="Run only the web dashboard / API server")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    _setup_logging(verbose=args.verbose)
    config = BotConfig.from_env()

    if args.url:
        code = asyncio.run(_run_cli_single(args.url, config))
        sys.exit(code)

    asyncio.run(_run_service(config, web_only=args.web_only))


if __name__ == "__main__":
    main()
