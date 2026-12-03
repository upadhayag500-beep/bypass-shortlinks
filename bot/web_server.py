"""Lightweight aiohttp Healthcheck, Webhook, JSON API, and Status Dashboard server."""

from __future__ import annotations

import json
import logging
from typing import Optional

from aiohttp import web
from telegram import Update
from telegram.ext import Application

from bot.config import BotConfig
from bot.domains import extract_urls
from bot.engine import BypassEngine
from bot.formatter import RateLimiter

logger = logging.getLogger(__name__)

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Bypass Shortlinks — Telegram Bot Dashboard</title>
  <style>
    :root {
      --bg: #0b0f19;
      --card: #131a2a;
      --border: #23304d;
      --accent: #6366f1;
      --accent-hover: #4f46e5;
      --green: #22c55e;
      --amber: #f59e0b;
      --text: #e2e8f0;
      --muted: #94a3b8;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #172036 0%, var(--bg) 60%);
      color: var(--text);
      min-height: 100vh;
      padding: 28px 16px;
    }
    .wrap { max-width: 860px; margin: 0 auto; }
    .header {
      display: flex; align-items: center; justify-content: space-between;
      flex-wrap: wrap; gap: 12px; margin-bottom: 24px;
    }
    .title { display: flex; align-items: center; gap: 12px; }
    .title h1 { font-size: 1.55rem; font-weight: 700; }
    .badge {
      padding: 6px 13px; border-radius: 999px; font-size: 0.82rem; font-weight: 600;
      background: rgba(34,197,94,0.14); color: var(--green); border: 1px solid rgba(34,197,94,0.35);
    }
    .badge.warn {
      background: rgba(245,158,11,0.14); color: var(--amber); border-color: rgba(245,158,11,0.35);
    }
    .grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 14px; margin-bottom: 22px;
    }
    .stat {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 14px; padding: 16px;
    }
    .stat .label { font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }
    .stat .val { font-size: 1.45rem; font-weight: 700; margin-top: 6px; }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 22px; margin-bottom: 20px;
    }
    .card h2 { font-size: 1.1rem; margin-bottom: 8px; }
    .card p { color: var(--muted); font-size: 0.92rem; line-height: 1.5; margin-bottom: 14px; }
    .form-row { display: flex; gap: 10px; flex-wrap: wrap; }
    input[type="url"] {
      flex: 1; min-width: 220px; padding: 12px 14px; border-radius: 10px;
      border: 1px solid var(--border); background: #090d16; color: var(--text);
      font-size: 0.95rem; outline: none;
    }
    input[type="url"]:focus { border-color: var(--accent); }
    button {
      padding: 12px 22px; border-radius: 10px; border: none;
      background: var(--accent); color: #fff; font-weight: 600; font-size: 0.95rem;
      cursor: pointer; transition: background .15s;
    }
    button:hover { background: var(--accent-hover); }
    button:disabled { opacity: 0.6; cursor: wait; }
    .result {
      margin-top: 16px; padding: 14px; border-radius: 12px;
      background: #090d16; border: 1px solid var(--border); display: none;
      word-break: break-all; font-size: 0.92rem; line-height: 1.6;
    }
    .result a { color: #818cf8; font-weight: 600; text-decoration: none; }
    .result a:hover { text-decoration: underline; }
    code {
      background: rgba(99,102,241,0.14); color: #c7d2fe;
      padding: 2px 6px; border-radius: 5px; font-size: 0.86rem;
    }
    ol { padding-left: 20px; color: var(--muted); font-size: 0.92rem; line-height: 1.8; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <div class="title">
        <span style="font-size:1.8rem">⚡</span>
        <div>
          <h1>Bypass Shortlinks — Telegram Bot</h1>
          <div style="color:var(--muted);font-size:0.86rem">Hybrid HTTP + Userscript Engine</div>
        </div>
      </div>
      <div id="botBadge" class="badge">Checking status...</div>
    </div>

    <div class="grid">
      <div class="stat"><div class="label">Supported Rules</div><div class="val" id="stRules">—</div></div>
      <div class="stat"><div class="label">Engine Mode</div><div class="val" id="stMode">—</div></div>
      <div class="stat"><div class="label">Bypassed Links</div><div class="val" id="stSolved">0</div></div>
      <div class="stat"><div class="label">Cache Hits</div><div class="val" id="stCache">0</div></div>
    </div>

    <div class="card">
      <h2>🔗 Test Bypass Engine</h2>
      <p>Paste any shortlink (or redirect wrapper URL like <code>https://example.com/go?url=https://github.com</code> or base64 shortlink) to test the engine directly:</p>
      <form id="bypassForm" class="form-row">
        <input id="urlInput" type="url" placeholder="https://vplink.in/... or https://bit.ly/..." required />
        <button id="submitBtn" type="submit">Bypass Now ⚡</button>
      </form>
      <div id="resultBox" class="result"></div>
    </div>

    <div class="card" id="setupCard">
      <h2>🤖 Quick Telegram Setup (2 Minutes)</h2>
      <ol>
        <li>Open Telegram and message <b>@BotFather</b> → send <code>/newbot</code> → copy your <b>Bot Token</b>.</li>
        <li>Set <code>BOT_TOKEN=your_token_here</code> in <code>.env</code> (or Render / Koyeb / Railway Environment Variables).</li>
        <li>Start with <code>python -m bot</code> or <code>docker compose up -d</code> — send any shortlink in DM or <code>/b &lt;link&gt;</code> in groups!</li>
      </ol>
    </div>
  </div>

  <script>
    async function refreshHealth() {
      try {
        const res = await fetch('/health');
        const d = await res.json();
        document.getElementById('stRules').textContent = d.supported_rules + '+';
        document.getElementById('stMode').textContent = String(d.engine_mode || '').toUpperCase();
        document.getElementById('stSolved').textContent = d.stats ? d.stats.successful : 0;
        document.getElementById('stCache').textContent = d.stats ? d.stats.cache_hits : 0;
        const badge = document.getElementById('botBadge');
        if (d.telegram_connected) {
          badge.className = 'badge';
          badge.textContent = '🟢 Bot Live' + (d.bot_username ? ' (@' + d.bot_username + ')' : '');
        } else {
          badge.className = 'badge warn';
          badge.textContent = '🟡 Ready (Set BOT_TOKEN to connect Telegram)';
        }
      } catch (_) {}
    }

    document.getElementById('bypassForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = document.getElementById('urlInput');
      const btn = document.getElementById('submitBtn');
      const box = document.getElementById('resultBox');
      const url = input.value.trim();
      if (!url) return;

      btn.disabled = true;
      btn.textContent = 'Bypassing...';
      box.style.display = 'block';
      box.textContent = '⏳ Running Hybrid Bypass Engine...';

      try {
        const res = await fetch('/api/bypass', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url })
        });
        const data = await res.json();
        box.innerHTML = '';
        if (data.success) {
          const title = document.createElement('div');
          title.innerHTML = '✅ <b>Bypassed in ' + data.elapsed_sec + 's</b> <code>' + data.method + '</code>';
          const linkWrap = document.createElement('div');
          linkWrap.style.marginTop = '8px';
          const a = document.createElement('a');
          a.href = data.final_url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.textContent = data.final_url;
          linkWrap.appendChild(a);
          box.appendChild(title);
          box.appendChild(linkWrap);
        } else {
          box.textContent = '⚠️ ' + (data.error || 'Could not bypass link.');
        }
        refreshHealth();
      } catch (err) {
        box.textContent = '❌ Request error: ' + err.message;
      } finally {
        btn.disabled = false;
        btn.textContent = 'Bypass Now ⚡';
      }
    });

    refreshHealth();
    setInterval(refreshHealth, 10000);
  </script>
</body>
</html>
"""


class BotWebServer:
    """Serves /, /health, /api/bypass, and optional /telegram/webhook on 0.0.0.0:$PORT."""

    def __init__(
        self,
        config: BotConfig,
        engine: BypassEngine,
        tg_app: Optional[Application] = None,
    ) -> None:
        self.config = config
        self.engine = engine
        self.tg_app = tg_app
        self.bot_username: Optional[str] = None
        self.telegram_connected: bool = False
        self.api_limiter = RateLimiter(max_per_minute=config.rate_limit_per_minute * 2)
        self._runner: Optional[web.AppRunner] = None

    def create_web_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.handle_dashboard)
        app.router.add_get("/health", self.handle_health)
        app.router.add_get("/api/bypass", self.handle_api_bypass)
        app.router.add_post("/api/bypass", self.handle_api_bypass)
        if self.config.webhook_url and self.tg_app is not None:
            app.router.add_post("/telegram/webhook", self.handle_webhook)
        return app

    async def handle_dashboard(self, _request: web.Request) -> web.Response:
        return web.Response(text=DASHBOARD_HTML, content_type="text/html")

    async def handle_health(self, _request: web.Request) -> web.Response:
        payload = self.engine.get_health_summary()
        payload["telegram_connected"] = self.telegram_connected
        payload["bot_username"] = self.bot_username
        return web.json_response(payload)

    async def handle_api_bypass(self, request: web.Request) -> web.Response:
        url = ""
        if request.method == "GET":
            url = request.query.get("url", "").strip()
        else:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    url = str(body.get("url", "")).strip()
            except Exception:
                pass

        extracted = extract_urls(url)
        if not extracted:
            return web.json_response(
                {"success": False, "error": "Provide a valid http:// or https:// URL."},
                status=400,
            )

        res = await self.engine.bypass_url(extracted[0])
        return web.json_response(res.to_dict())

    async def handle_webhook(self, request: web.Request) -> web.Response:
        if self.tg_app is None:
            return web.Response(status=503, text="Telegram app not configured")
        if self.config.webhook_secret:
            header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if header_secret != self.config.webhook_secret:
                return web.Response(status=403, text="Forbidden")

        try:
            data = await request.json()
            update = Update.de_json(data, self.tg_app.bot)
            await self.tg_app.update_queue.put(update)
            return web.json_response({"ok": True})
        except Exception as exc:
            logger.error("Webhook parse error: %s", exc)
            return web.Response(status=400, text="Bad Request")

    async def start(self) -> None:
        app = self.create_web_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host=self.config.host, port=self.config.port)
        await site.start()
        logger.info("Web status & health server listening on http://%s:%d", self.config.host, self.config.port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
