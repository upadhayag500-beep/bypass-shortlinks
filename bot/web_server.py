"""Web Dashboard, Video Streamer (/watch & /dl), Public Storage & Video ID Check, DMCA & Webhooks."""

from __future__ import annotations

import html
import logging
from typing import Any, Awaitable, Callable, Optional

from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application

from bot.config import BotConfig
from bot.database import BotDatabase
from bot.domains import extract_urls
from bot.engine import BypassEngine
from bot.formatter import RateLimiter
from bot.payments import RazorpayQRManager
from bot.system_stats import collect_vps_stats
from bot.video_stream import VideoStreamManager

logger = logging.getLogger(__name__)

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Bypass &amp; Stream Hub — Live VPS Status, Video ID Check &amp; DMCA</title>
  <style>
    :root {
      --bg: #090d16;
      --card: #131a2a;
      --border: #23304d;
      --accent: #6366f1;
      --accent-hover: #4f46e5;
      --green: #22c55e;
      --amber: #f59e0b;
      --red: #ef4444;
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
    .wrap { max-width: 960px; margin: 0 auto; }
    .header {
      display: flex; align-items: center; justify-content: space-between;
      flex-wrap: wrap; gap: 12px; margin-bottom: 24px;
    }
    .title { display: flex; align-items: center; gap: 12px; }
    .title h1 { font-size: 1.5rem; font-weight: 700; }
    .badge {
      padding: 6px 13px; border-radius: 999px; font-size: 0.82rem; font-weight: 600;
      background: rgba(34,197,94,0.14); color: var(--green); border: 1px solid rgba(34,197,94,0.35);
    }
    .badge.warn {
      background: rgba(245,158,11,0.14); color: var(--amber); border-color: rgba(245,158,11,0.35);
    }
    .grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 14px; margin-bottom: 22px;
    }
    .stat {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 14px; padding: 16px;
    }
    .stat .label { font-size: 0.76rem; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }
    .stat .val { font-size: 1.32rem; font-weight: 700; margin-top: 6px; }
    .stat .sub { font-size: 0.8rem; color: var(--muted); margin-top: 4px; }
    .bar-bg {
      height: 7px; border-radius: 999px; background: #090d16; overflow: hidden; margin-top: 9px;
      border: 1px solid var(--border);
    }
    .bar-fill { height: 100%; background: linear-gradient(90deg, #6366f1, #22c55e); width: 0%; transition: width .4s; }
    .two-col {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 18px;
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 22px; margin-bottom: 18px;
    }
    .card h2 { font-size: 1.08rem; margin-bottom: 8px; }
    .card p { color: var(--muted); font-size: 0.9rem; line-height: 1.5; margin-bottom: 14px; }
    .form-row { display: flex; gap: 10px; flex-wrap: wrap; }
    input[type="url"], input[type="text"], textarea {
      flex: 1; min-width: 180px; padding: 11px 14px; border-radius: 10px;
      border: 1px solid var(--border); background: #090d16; color: var(--text);
      font-size: 0.93rem; outline: none; width: 100%;
    }
    input:focus, textarea:focus { border-color: var(--accent); }
    button {
      padding: 11px 20px; border-radius: 10px; border: none;
      background: var(--accent); color: #fff; font-weight: 600; font-size: 0.92rem;
      cursor: pointer; transition: background .15s;
    }
    button:hover { background: var(--accent-hover); }
    button.danger { background: #b91c1c; }
    button.danger:hover { background: #991b1b; }
    button:disabled { opacity: 0.6; cursor: wait; }
    .result {
      margin-top: 14px; padding: 13px; border-radius: 12px;
      background: #090d16; border: 1px solid var(--border); display: none;
      word-break: break-word; font-size: 0.9rem; line-height: 1.6;
    }
    .result a { color: #818cf8; font-weight: 600; text-decoration: none; }
    code {
      background: rgba(99,102,241,0.14); color: #c7d2fe;
      padding: 2px 6px; border-radius: 5px; font-size: 0.85rem;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <div class="title">
        <span style="font-size:1.85rem">⚡</span>
        <div>
          <h1>Bypass Shortlinks &amp; Video-to-Link Hub</h1>
          <div style="color:var(--muted);font-size:0.85rem">Public VPS Telemetry • Video ID Verification • DMCA Portal</div>
        </div>
      </div>
      <div id="botBadge" class="badge">Checking status...</div>
    </div>

    <!-- Live Public VPS Hardware & Storage Cards -->
    <div class="grid">
      <div class="stat">
        <div class="label">💾 VPS SSD Storage</div>
        <div class="val" id="diskVal">—</div>
        <div class="sub" id="diskSub">Loading...</div>
        <div class="bar-bg"><div class="bar-fill" id="diskBar"></div></div>
      </div>
      <div class="stat">
        <div class="label">🎬 Video Hot-Cache</div>
        <div class="val" id="cacheVal">—</div>
        <div class="sub" id="cacheSub">Auto-clean active</div>
        <div class="bar-bg"><div class="bar-fill" id="cacheBar"></div></div>
      </div>
      <div class="stat">
        <div class="label">🧠 VPS RAM Usage</div>
        <div class="val" id="ramVal">—</div>
        <div class="sub" id="ramSub">Loading...</div>
        <div class="bar-bg"><div class="bar-fill" id="ramBar"></div></div>
      </div>
      <div class="stat">
        <div class="label">⚙️ CPU &amp; Bypass Stats</div>
        <div class="val" id="cpuVal">—</div>
        <div class="sub" id="bypassSub">0 bypassed • 0 active videos</div>
        <div class="bar-bg"><div class="bar-fill" id="cpuBar"></div></div>
      </div>
    </div>

    <div class="two-col">
      <!-- Public Video ID Checker -->
      <div class="card">
        <h2>🔍 Public Video ID Checker</h2>
        <p>Anyone can verify any <code>VID-XXXXXXXX</code> file's status, size, views, or DMCA takedown state:</p>
        <form id="vidCheckForm" class="form-row">
          <input id="vidInput" type="text" placeholder="Enter Video ID (e.g. VID-8F29A4C1)" required />
          <button type="submit">Check ID</button>
        </form>
        <div id="vidResult" class="result"></div>
      </div>

      <!-- Public DMCA Takedown Form -->
      <div class="card">
        <h2>⚖️ DMCA / Abuse Takedown</h2>
        <p>Report copyrighted or unauthorized content by Video ID for rapid removal:</p>
        <form id="dmcaForm" style="display:flex;flex-direction:column;gap:9px;">
          <input id="dmcaVid" type="text" placeholder="Video ID (e.g. VID-8F29A4C1)" required />
          <input id="dmcaContact" type="text" placeholder="Your Email / @Telegram" />
          <textarea id="dmcaReason" rows="2" placeholder="Copyright owner &amp; infringement details..." required></textarea>
          <button class="danger" type="submit">🚨 Submit DMCA Takedown</button>
        </form>
        <div id="dmcaResult" class="result"></div>
      </div>
    </div>

    <!-- Shortlink Bypass Tester -->
    <div class="card">
      <h2>🔗 Live Shortlink Bypass Tester</h2>
      <p>Test the 600+ rule Hybrid Bypass Engine directly:</p>
      <form id="bypassForm" class="form-row">
        <input id="urlInput" type="url" placeholder="https://vplink.in/... or https://bit.ly/..." required />
        <button id="submitBtn" type="submit">Bypass Link ⚡</button>
      </form>
      <div id="resultBox" class="result"></div>
    </div>
  </div>

  <script>
    async function refreshTelemetry() {
      try {
        const [hRes, sRes] = await Promise.all([fetch('/health'), fetch('/api/storage')]);
        const h = await hRes.json();
        const s = await sRes.json();

        const badge = document.getElementById('botBadge');
        if (h.telegram_connected) {
          badge.className = 'badge';
          badge.textContent = '🟢 Bot Live' + (h.bot_username ? ' (@' + h.bot_username + ')' : '');
        } else {
          badge.className = 'badge warn';
          badge.textContent = '🟡 Ready (Set BOT_TOKEN in .env)';
        }

        document.getElementById('diskVal').textContent = s.disk.free_gb + ' GB Free';
        document.getElementById('diskSub').textContent = s.disk.used_gb + ' / ' + s.disk.total_gb + ' GB (' + s.disk.percent + '%)';
        document.getElementById('diskBar').style.width = s.disk.percent + '%';

        document.getElementById('cacheVal').textContent = s.video_cache.used_gb + ' / ' + s.video_cache.limit_gb + ' GB';
        document.getElementById('cacheSub').textContent = s.video_cache.files_count + ' cached video(s)';
        document.getElementById('cacheBar').style.width = Math.min(100, s.video_cache.percent) + '%';

        document.getElementById('ramVal').textContent = s.ram.used_gb + ' / ' + s.ram.total_gb + ' GB';
        document.getElementById('ramSub').textContent = s.ram.free_gb + ' GB Available (' + s.ram.percent + '%)';
        document.getElementById('ramBar').style.width = s.ram.percent + '%';

        document.getElementById('cpuVal').textContent = s.cpu.cores + ' vCPU (~' + s.cpu.percent_est + '%)';
        const solved = h.stats ? h.stats.successful : 0;
        const vids = h.db ? h.db.active_videos : 0;
        document.getElementById('bypassSub').textContent = solved + ' bypassed • ' + vids + ' active videos';
        document.getElementById('cpuBar').style.width = s.cpu.percent_est + '%';
      } catch (_) {}
    }

    document.getElementById('vidCheckForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const vid = document.getElementById('vidInput').value.trim();
      const box = document.getElementById('vidResult');
      box.style.display = 'block';
      box.textContent = 'Checking...';
      try {
        const res = await fetch('/api/video/' + encodeURIComponent(vid));
        const d = await res.json();
        if (!res.ok) {
          box.textContent = '❌ ' + (d.error || 'Video ID not found.');
          return;
        }
        const stBadge = d.status === 'active'
          ? '🟢 Active'
          : (d.status === 'dmca_removed' ? '🔴 Removed under DMCA (' + (d.dmca_reason || '') + ')' : '⏰ Expired');
        box.innerHTML = '';
        const lines = [
          '🆔 ID: ' + d.video_id,
          '📄 File: ' + d.file_name + ' (' + d.file_size_mb + ' MB)',
          '👁️ Views: ' + d.views_count,
          '📡 Status: ' + stBadge
        ];
        lines.forEach((l) => {
          const div = document.createElement('div');
          div.textContent = l;
          box.appendChild(div);
        });
        if (d.status === 'active') {
          const a = document.createElement('a');
          a.href = '/watch/' + encodeURIComponent(d.video_id);
          a.target = '_blank';
          a.textContent = '▶️ Open Stream Player →';
          box.appendChild(a);
        }
      } catch (err) {
        box.textContent = '❌ Error: ' + err.message;
      }
    });

    document.getElementById('dmcaForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const video_id = document.getElementById('dmcaVid').value.trim();
      const contact = document.getElementById('dmcaContact').value.trim();
      const reason = document.getElementById('dmcaReason').value.trim();
      const box = document.getElementById('dmcaResult');
      box.style.display = 'block';
      box.textContent = 'Submitting DMCA notice...';
      try {
        const res = await fetch('/api/dmca', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ video_id, contact, reason })
        });
        const d = await res.json();
        if (d.success) {
          box.textContent = '✅ DMCA Ticket Registered: ' + d.report_id + '. Admin notified for immediate review.';
          document.getElementById('dmcaReason').value = '';
        } else {
          box.textContent = '⚠️ ' + (d.error || 'Failed to submit.');
        }
      } catch (err) {
        box.textContent = '❌ Error: ' + err.message;
      }
    });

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
          title.textContent = '✅ Bypassed in ' + data.elapsed_sec + 's (' + data.method + ')';
          const linkWrap = document.createElement('div');
          linkWrap.style.marginTop = '6px';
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
        refreshTelemetry();
      } catch (err) {
        box.textContent = '❌ Request error: ' + err.message;
      } finally {
        btn.disabled = false;
        btn.textContent = 'Bypass Link ⚡';
      }
    });

    refreshTelemetry();
    setInterval(refreshTelemetry, 8000);
  </script>
</body>
</html>
"""


class BotWebServer:
    """Serves Dashboard, /health, /api/storage, /api/video/{id}, /api/dmca, /watch/{id}, /dl/{id}, & Webhooks."""

    def __init__(
        self,
        config: BotConfig,
        engine: BypassEngine,
        db: Optional[BotDatabase] = None,
        stream_mgr: Optional[VideoStreamManager] = None,
        payment_mgr: Optional[RazorpayQRManager] = None,
        tg_app: Optional[Application] = None,
        notify_admins_fn: Optional[Callable[[str, Optional[InlineKeyboardMarkup]], Awaitable[None]]] = None,
    ) -> None:
        self.config = config
        self.engine = engine
        self.db = db or BotDatabase(config.database_path)
        self.stream_mgr = stream_mgr or VideoStreamManager(config, self.db)
        self.payment_mgr = payment_mgr or RazorpayQRManager(config, self.db)
        self.tg_app = tg_app
        self.notify_admins_fn = notify_admins_fn
        self.bot_username: Optional[str] = None
        self.telegram_connected: bool = False
        self.api_limiter = RateLimiter(max_per_minute=config.rate_limit_per_minute * 2)
        self._runner: Optional[web.AppRunner] = None

    def create_web_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self.handle_dashboard)
        app.router.add_get("/health", self.handle_health)
        app.router.add_get("/api/storage", self.handle_api_storage)
        app.router.add_get("/api/video/{video_id}", self.handle_api_video_check)
        app.router.add_post("/api/dmca", self.handle_api_dmca)
        app.router.add_get("/api/bypass", self.handle_api_bypass)
        app.router.add_post("/api/bypass", self.handle_api_bypass)

        # Video-to-Link Online Player & Direct Chunked Streamer
        app.router.add_get("/watch/{video_id}", self.stream_mgr.handle_watch)
        app.router.add_get("/dl/{video_id}", self.stream_mgr.handle_download_or_stream)

        # Razorpay Dynamic QR Webhook (HMAC-SHA256 verified)
        app.router.add_post("/webhooks/razorpay", self.handle_razorpay_webhook)

        if self.config.webhook_url and self.tg_app is not None:
            app.router.add_post("/telegram/webhook", self.handle_telegram_webhook)
        return app

    async def handle_dashboard(self, _request: web.Request) -> web.Response:
        return web.Response(text=DASHBOARD_HTML, content_type="text/html")

    async def handle_health(self, _request: web.Request) -> web.Response:
        payload: dict[str, Any] = self.engine.get_health_summary()
        payload["telegram_connected"] = self.telegram_connected
        payload["bot_username"] = self.bot_username
        payload["razorpay_configured"] = self.payment_mgr.is_configured
        payload["db"] = self.db.get_db_summary()
        return web.json_response(payload)

    async def handle_api_storage(self, _request: web.Request) -> web.Response:
        stats = collect_vps_stats(
            video_cache_dir=self.config.video_cache_dir,
            max_video_cache_gb=self.config.max_video_cache_gb,
            started_at=self.engine.started_at,
        )
        return web.json_response(stats)

    async def handle_api_video_check(self, request: web.Request) -> web.Response:
        vid = request.match_info.get("video_id", "").strip().upper()
        video = self.db.get_video(vid)
        if not video:
            return web.json_response({"error": f"Video ID '{vid}' not found."}, status=404)
        return web.json_response(video.to_public_dict())

    async def handle_api_dmca(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"success": False, "error": "Invalid JSON body."}, status=400)

        vid = str((body or {}).get("video_id") or "").strip().upper()
        reason = str((body or {}).get("reason") or "").strip()
        contact = str((body or {}).get("contact") or "web_portal").strip()

        if not vid or len(reason) < 5:
            return web.json_response(
                {"success": False, "error": "Provide a valid video_id and reason (min 5 chars)."},
                status=400,
            )

        video = self.db.get_video(vid)
        if not video:
            return web.json_response({"success": False, "error": f"Video ID '{vid}' not found."}, status=404)
        if video.status == "dmca_removed":
            return web.json_response(
                {"success": False, "error": f"Video '{vid}' has already been removed under DMCA."},
                status=409,
            )

        report_id = self.db.create_dmca_report(
            video_id=video.video_id,
            reason=reason[:1000],
            reporter_contact=contact[:120],
        )

        if self.notify_admins_fn:
            alert_html = (
                f"🚨 <b>Web DMCA Report ({report_id})</b>\n\n"
                f"🆔 <b>Video ID:</b> <code>{video.video_id}</code>\n"
                f"📁 <b>File:</b> <code>{html.escape(video.file_name)}</code>\n"
                f"📩 <b>Contact:</b> {html.escape(contact[:120])}\n"
                f"📝 <b>Reason:</b> {html.escape(reason[:500])}"
            )
            kb = InlineKeyboardMarkup(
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
            try:
                await self.notify_admins_fn(alert_html, kb)
            except Exception as exc:
                logger.debug("Admin notify error: %s", exc)

        return web.json_response({"success": True, "report_id": report_id, "video_id": video.video_id})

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

    async def handle_razorpay_webhook(self, request: web.Request) -> web.Response:
        sig = request.headers.get("X-Razorpay-Signature", "")
        raw_body = await request.read()
        ok, msg = await self.payment_mgr.handle_razorpay_webhook(raw_body=raw_body, signature=sig)
        return web.json_response({"ok": ok, "message": msg}, status=200 if ok else 400)

    async def handle_telegram_webhook(self, request: web.Request) -> web.Response:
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
        logger.info("Web Dashboard & Stream Server listening on http://%s:%d", self.config.host, self.config.port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
