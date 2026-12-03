"""End-to-end and unit tests for the Bypass Shortlinks Telegram Bot & Engine."""

from __future__ import annotations

import base64
from aiohttp import web
from aiohttp.test_utils import TestServer
import httpx
import pytest

from bot.config import BotConfig
from bot.domains import (
    extract_urls,
    get_registry,
    is_safe_public_url,
)
from bot.engine import BypassEngine, BypassResult
from bot.formatter import RateLimiter, format_multi_results, format_single_result
from bot.http_bypasser import unwrap_url_params
from bot.web_server import BotWebServer


def test_domain_registry_and_shortlink_detection() -> None:
    reg = get_registry()
    assert reg.total_rules_count >= 500
    assert reg.is_known_shortlink("https://vplink.in/6jhx")
    assert reg.is_known_shortlink("https://gplinks.co/AbCdEf")
    assert reg.is_known_shortlink("https://shrinkme.io/test123")
    assert reg.is_known_shortlink("https://lksfy.in/xyz")
    assert reg.is_known_shortlink("https://ouo.io/abc123")
    assert reg.is_known_shortlink("https://modsfire.com/abc123")
    assert reg.is_known_shortlink("https://www.google.com/url?q=https://github.com")

    # Final destinations should NOT be classified as shorteners
    assert not reg.is_known_shortlink("https://drive.google.com/file/d/12345/view")
    assert not reg.is_known_shortlink("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert not reg.is_known_shortlink("https://mega.nz/file/abc#key")


def test_ssrf_protection() -> None:
    assert is_safe_public_url("https://vplink.in/6jhx")
    assert is_safe_public_url("https://github.com/user/repo")

    assert not is_safe_public_url("http://127.0.0.1:8080/health")
    assert not is_safe_public_url("http://localhost:3000/secret")
    assert not is_safe_public_url("http://169.254.169.254/latest/meta-data/")
    assert not is_safe_public_url("http://192.168.1.10/admin")
    assert not is_safe_public_url("http://10.0.0.5/internal")
    assert not is_safe_public_url("javascript:alert(1)")
    assert not is_safe_public_url("file:///etc/passwd")


def test_extract_urls_and_entities() -> None:
    msg = (
        "Download links:\n"
        "480p: (https://vplink.in/aaa).\n"
        "720p: https://gplinks.co/bbb,\n"
        "Bot: https://t.me/MyBypassBot"
    )
    urls = extract_urls(
        msg,
        extra_entity_urls=["https://shrinkme.io/hidden_entity"],
        bot_username="MyBypassBot",
    )
    assert urls == [
        "https://vplink.in/aaa",
        "https://gplinks.co/bbb",
        "https://shrinkme.io/hidden_entity",
    ]


def test_unwrap_url_params_and_base64() -> None:
    target = "https://drive.google.com/file/d/999/view"
    b64 = base64.b64encode(target.encode()).decode()
    double_b64 = base64.b64encode(b64.encode()).decode()

    res1 = unwrap_url_params(f"https://linkvertise.com/12345/test?r={b64}")
    assert res1 is not None and res1[0] == target

    res2 = unwrap_url_params(f"https://example.com/out?dest={double_b64}")
    assert res2 is not None and res2[0] == target

    res3 = unwrap_url_params("https://www.google.com/url?q=https%3A%2F%2Fmega.nz%2Ffile%2Fxyz")
    assert res3 is not None and res3[0] == "https://mega.nz/file/xyz"


def test_formatter_single_and_post_replacement() -> None:
    r1 = BypassResult(
        original_url="https://gplinks.co/480p",
        final_url="https://drive.google.com/480p.mkv",
        success=True,
        method="adlinkfly-ajax",
        elapsed_sec=0.75,
        hops=["https://drive.google.com/480p.mkv"],
    )
    r2 = BypassResult(
        original_url="https://gplinks.co/1080p",
        final_url="https://drive.google.com/1080p.mkv",
        success=True,
        method="adlinkfly-ajax",
        elapsed_sec=0.80,
        hops=["https://drive.google.com/1080p.mkv"],
    )

    single_txt = format_single_result(r1)
    assert "Link Bypassed!" in single_txt
    assert "https://drive.google.com/480p.mkv" in single_txt

    post = "🎬 Pushpa (2026)\n480p: https://gplinks.co/480p\n1080p: https://gplinks.co/1080p"
    multi_txt = format_multi_results([r1, r2], original_text=post)
    assert "Replaced Post:" in multi_txt
    assert "480p: <b>https://drive.google.com/480p.mkv</b>" in multi_txt
    assert "1080p: <b>https://drive.google.com/1080p.mkv</b>" in multi_txt


def test_rate_limiter() -> None:
    rl = RateLimiter(max_per_minute=3)
    assert rl.check(101)[0] is True
    assert rl.check(101)[0] is True
    assert rl.check(101)[0] is True
    allowed, retry = rl.check(101)
    assert allowed is False
    assert retry >= 1
    # Different user is unaffected
    assert rl.check(202)[0] is True


@pytest.mark.asyncio
async def test_hybrid_engine_against_mock_shorteners() -> None:
    """Spin up a local aiohttp mock shortener network and verify HTTP/AdLinkFly/Meta/JS/Cache solving."""
    app = web.Application()

    async def hop1(req: web.Request) -> web.Response:
        raise web.HTTPFound("/hop2")

    async def hop2(req: web.Request) -> web.Response:
        base = f"http://{req.host}"
        raise web.HTTPFound(f"{base}/final/video.mp4")

    async def final_page(_req: web.Request) -> web.Response:
        return web.Response(text="<html><body>Final Destination Page</body></html>", content_type="text/html")

    async def adlinkfly_page(_req: web.Request) -> web.Response:
        html_doc = """
        <html><body>
          <form id="go-link" action="/links/go" method="post">
            <input type="hidden" name="_csrfToken" value="tok123" />
            <input type="hidden" name="ad_form_data" value="enc_payload_xyz" />
          </form>
        </body></html>
        """
        resp = web.Response(text=html_doc, content_type="text/html")
        resp.set_cookie("AppSession", "sess_abc")
        return resp

    async def adlinkfly_go(req: web.Request) -> web.Response:
        post_data = await req.post()
        assert post_data.get("_csrfToken") == "tok123"
        assert req.headers.get("X-Requested-With") == "XMLHttpRequest"
        assert req.cookies.get("AppSession") == "sess_abc"
        return web.json_response(
            {"status": "success", "url": "https://drive.google.com/file/d/adlinkfly_unlocked/view"}
        )

    async def meta_page(_req: web.Request) -> web.Response:
        return web.Response(
            text='<html><head><meta http-equiv="refresh" content="5;url=https://mega.nz/file/meta123"></head></html>',
            content_type="text/html",
        )

    async def js_b64_page(_req: web.Request) -> web.Response:
        b64 = base64.b64encode(b"https://github.com/BypassSuccess").decode()
        return web.Response(
            text=f'<html><body><script>window.location.href = atob("{b64}");</script></body></html>',
            content_type="text/html",
        )

    app.router.add_get("/hop1", hop1)
    app.router.add_get("/hop2", hop2)
    app.router.add_get("/final/video.mp4", final_page)
    app.router.add_get("/adlink", adlinkfly_page)
    app.router.add_post("/links/go", adlinkfly_go)
    app.router.add_get("/meta", meta_page)
    app.router.add_get("/jsb64", js_b64_page)

    server = TestServer(app)
    await server.start_server()
    base_url = f"http://127.0.0.1:{server.port}"

    cfg = BotConfig(engine_mode="http", http_timeout=10.0)
    engine = BypassEngine(cfg, allow_local=True)

    try:
        # 1. Multi-hop 302 redirect
        r_hop = await engine.bypass_url(f"{base_url}/hop1")
        assert r_hop.success is True
        assert r_hop.final_url == f"{base_url}/final/video.mp4"
        assert len(r_hop.hops) == 2

        # 2. Cache hit check
        r_cached = await engine.bypass_url(f"{base_url}/hop1")
        assert r_cached.success is True
        assert r_cached.cached is True
        assert r_cached.final_url == f"{base_url}/final/video.mp4"

        # 3. AdLinkFly form#go-link AJAX solver
        r_adlink = await engine.bypass_url(f"{base_url}/adlink")
        assert r_adlink.success is True
        assert r_adlink.final_url == "https://drive.google.com/file/d/adlinkfly_unlocked/view"
        assert "adlinkfly-ajax" in r_adlink.method

        # 4. Meta refresh solver
        r_meta = await engine.bypass_url(f"{base_url}/meta")
        assert r_meta.success is True
        assert r_meta.final_url == "https://mega.nz/file/meta123"

        # 5. Inline JS atob(...) solver
        r_js = await engine.bypass_url(f"{base_url}/jsb64")
        assert r_js.success is True
        assert r_js.final_url == "https://github.com/BypassSuccess"
    finally:
        await engine.close()
        await server.close()


@pytest.mark.asyncio
async def test_web_dashboard_and_api_endpoints() -> None:
    cfg = BotConfig(engine_mode="http")
    engine = BypassEngine(cfg)
    ws = BotWebServer(cfg, engine)
    server = TestServer(ws.create_web_app())
    await server.start_server()
    base_url = f"http://127.0.0.1:{server.port}"

    try:
        async with httpx.AsyncClient() as client:
            # Dashboard HTML
            r_dash = await client.get(f"{base_url}/")
            assert r_dash.status_code == 200
            assert "Bypass Shortlinks" in r_dash.text

            # Health JSON
            r_health = await client.get(f"{base_url}/health")
            assert r_health.status_code == 200
            data = r_health.json()
            assert data["status"] == "ok"
            assert data["supported_rules"] >= 500

            # API Bypass endpoint
            b64 = base64.b64encode(b"https://drive.google.com/file/d/api_test/view").decode()
            r_api = await client.post(
                f"{base_url}/api/bypass",
                json={"url": f"https://linkvertise.com/999/item?r={b64}"},
            )
            assert r_api.status_code == 200
            res = r_api.json()
            assert res["success"] is True
            assert res["final_url"] == "https://drive.google.com/file/d/api_test/view"
    finally:
        await engine.close()
        await server.close()


@pytest.mark.asyncio
async def test_telegram_bot_dm_and_group_handlers() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from telegram.constants import ChatType
    from bot.telegram_bot import TelegramBypassBot

    cfg = BotConfig(bot_token="123456:FAKE_TOKEN_FOR_TESTS", engine_mode="http")
    engine = BypassEngine(cfg)
    bot_wrap = TelegramBypassBot(cfg, engine)

    target = "https://drive.google.com/file/d/tg_test_file/view"
    b64 = base64.b64encode(target.encode()).decode()
    short_url = f"https://linkvertise.com/555/item?r={b64}"

    ctx = MagicMock()
    ctx.bot.username = "ShortlinkBypasserBot"

    # 1. Test Private DM auto-bypass (no command needed)
    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()

    dm_msg = MagicMock()
    dm_msg.message_id = 42
    dm_msg.text = f"Bhai isko bypass kar de: {short_url}"
    dm_msg.caption = None
    dm_msg.entities = []
    dm_msg.caption_entities = []
    dm_msg.reply_to_message = None
    dm_msg.reply_text = AsyncMock(return_value=status_msg)

    dm_update = MagicMock()
    dm_update.effective_message = dm_msg
    dm_update.effective_chat.id = 1001
    dm_update.effective_chat.type = ChatType.PRIVATE
    dm_update.effective_user.id = 1001
    dm_update.effective_user.first_name = "Rahul"

    await bot_wrap.on_message(dm_update, ctx)
    dm_msg.reply_text.assert_awaited_once()
    status_msg.edit_text.assert_awaited()
    final_edited_text = status_msg.edit_text.await_args.args[0]
    assert target in final_edited_text

    # 2. Test Group Chat: normal message ignored when autobypass is OFF, /b reply works!
    grp_msg = MagicMock()
    grp_msg.message_id = 99
    grp_msg.text = f"Check link {short_url}"
    grp_msg.caption = None
    grp_msg.entities = []
    grp_msg.caption_entities = []
    grp_msg.reply_text = AsyncMock()

    grp_update = MagicMock()
    grp_update.effective_message = grp_msg
    grp_update.effective_chat.id = -100999
    grp_update.effective_chat.type = ChatType.SUPERGROUP
    grp_update.effective_user.id = 2002

    await bot_wrap.on_message(grp_update, ctx)
    grp_msg.reply_text.assert_not_awaited()

    # Now test /b replying to grp_msg in the group!
    grp_status_msg = MagicMock()
    grp_status_msg.edit_text = AsyncMock()

    cmd_reply_msg = MagicMock()
    cmd_reply_msg.message_id = 100
    cmd_reply_msg.text = "/b"
    cmd_reply_msg.caption = None
    cmd_reply_msg.entities = []
    cmd_reply_msg.caption_entities = []
    cmd_reply_msg.reply_to_message = grp_msg
    cmd_reply_msg.reply_text = AsyncMock(return_value=grp_status_msg)

    grp_cmd_update = MagicMock()
    grp_cmd_update.effective_message = cmd_reply_msg
    grp_cmd_update.effective_chat.id = -100999
    grp_cmd_update.effective_chat.type = ChatType.SUPERGROUP
    grp_cmd_update.effective_user.id = 2002

    await bot_wrap.cmd_bypass(grp_cmd_update, ctx)
    grp_status_msg.edit_text.assert_awaited()
    assert target in grp_status_msg.edit_text.await_args.args[0]

    await engine.close()
