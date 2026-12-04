"""Video-to-Link Streaming Engine with 200GB SSD Smart Hot-Cache, Range Support & DMCA Enforcement."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import re
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import quote

import httpx
from aiohttp import web

from bot.config import BotConfig
from bot.database import BotDatabase, VideoRecord

logger = logging.getLogger(__name__)

STREAM_CHUNK_SIZE = 256 * 1024  # 256 KB RAM buffer per read
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def render_dmca_removed_html(video_id: str, reason: str) -> str:
    vid_esc = html.escape(video_id)
    reason_esc = html.escape(reason or "Removed following a valid DMCA / Copyright takedown notice.")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Removed Under DMCA — {vid_esc}</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0b0f19; color: #e2e8f0; display: flex; align-items: center;
      justify-content: center; min-height: 100vh; margin: 0; padding: 20px;
    }}
    .box {{
      max-width: 520px; background: #131a2a; border: 1px solid #7f1d1d;
      border-radius: 16px; padding: 28px; text-align: center;
    }}
    .tag {{
      display: inline-block; background: rgba(239,68,68,0.15); color: #f87171;
      padding: 6px 14px; border-radius: 999px; font-weight: 700; font-size: 0.85rem;
      margin-bottom: 14px;
    }}
    h1 {{ font-size: 1.35rem; margin: 0 0 10px; }}
    p {{ color: #94a3b8; line-height: 1.6; font-size: 0.94rem; }}
    code {{ color: #fca5a5; }}
  </style>
</head>
<body>
  <div class="box">
    <div class="tag">⚖️ HTTP 451 • DMCA TAKEDOWN</div>
    <h1>This File Has Been Removed</h1>
    <p>Video ID <code>{vid_esc}</code> is no longer available on this server.</p>
    <p><b>Reason:</b> {reason_esc}</p>
  </div>
</body>
</html>"""


def render_watch_player_html(video: VideoRecord, dl_path: str) -> str:
    vid_esc = html.escape(video.video_id)
    title_esc = html.escape(video.file_name)
    size_mb = round(video.file_size / (1024 * 1024), 2)
    mime_esc = html.escape(video.mime_type or "video/mp4")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title_esc} ({vid_esc}) — Stream Player</title>
  <style>
    :root {{
      --bg: #090d16; --card: #131a2a; --border: #23304d;
      --accent: #6366f1; --text: #e2e8f0; --muted: #94a3b8;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top, #172036 0%, var(--bg) 65%);
      color: var(--text); min-height: 100vh; padding: 24px 14px;
    }}
    .wrap {{ max-width: 920px; margin: 0 auto; }}
    .player-card {{
      background: var(--card); border: 1px solid var(--border);
      border-radius: 18px; overflow: hidden; box-shadow: 0 16px 40px rgba(0,0,0,0.45);
    }}
    video {{ width: 100%; max-height: 72vh; background: #000; display: block; }}
    .meta {{ padding: 20px 22px; }}
    .top-row {{
      display: flex; justify-content: space-between; align-items: flex-start;
      gap: 12px; flex-wrap: wrap; margin-bottom: 14px;
    }}
    h1 {{ font-size: 1.18rem; word-break: break-word; }}
    .vid-badge {{
      background: rgba(99,102,241,0.16); color: #a5b4fc; border: 1px solid rgba(99,102,241,0.35);
      padding: 5px 12px; border-radius: 999px; font-size: 0.82rem; font-weight: 700; white-space: nowrap;
    }}
    .sub {{ color: var(--muted); font-size: 0.88rem; margin-bottom: 18px; }}
    .btns {{ display: flex; flex-wrap: wrap; gap: 10px; }}
    .btn {{
      display: inline-flex; align-items: center; gap: 8px; padding: 11px 18px;
      border-radius: 10px; text-decoration: none; font-weight: 600; font-size: 0.9rem;
      border: 1px solid var(--border); color: var(--text); background: #1a243b; cursor: pointer;
    }}
    .btn.primary {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
    .btn.danger {{ background: rgba(239,68,68,0.12); border-color: rgba(239,68,68,0.35); color: #fca5a5; margin-left: auto; }}
    .modal {{
      display: none; margin-top: 18px; padding: 16px; border-radius: 12px;
      background: #0b101d; border: 1px solid #7f1d1d;
    }}
    .modal input, .modal textarea {{
      width: 100%; margin-top: 8px; padding: 10px 12px; border-radius: 8px;
      border: 1px solid var(--border); background: #131a2a; color: var(--text); font-size: 0.9rem;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="player-card">
      <video id="mainVideo" controls preload="metadata" playsinline>
        <source src="{dl_path}" type="{mime_esc}" />
        Your browser does not support direct playback — use VLC or MX Player below.
      </video>
      <div class="meta">
        <div class="top-row">
          <h1>🎬 {title_esc}</h1>
          <span class="vid-badge">🆔 {vid_esc}</span>
        </div>
        <div class="sub">
          📦 Size: <b>{size_mb} MB</b> &nbsp;•&nbsp; 👁️ Views: <b>{video.views_count + 1}</b> &nbsp;•&nbsp; 🟢 Status: <b>Active</b>
        </div>
        <div class="btns">
          <a class="btn primary" href="{dl_path}?download=1">⬇️ Direct Download</a>
          <a class="btn" id="vlcBtn" href="#">▶️ Play in VLC</a>
          <a class="btn" id="mxBtn" href="#">📱 Play in MX Player</a>
          <button class="btn danger" type="button" onclick="toggleDmca()">🚨 Report DMCA / Abuse</button>
        </div>

        <div id="dmcaModal" class="modal">
          <b>⚖️ Submit DMCA / Abuse Takedown Notice for {vid_esc}</b>
          <input id="dmcaContact" type="text" placeholder="Your Email or @Telegram (optional)" />
          <textarea id="dmcaReason" rows="3" placeholder="Describe the copyright / abuse issue..."></textarea>
          <div style="margin-top:10px;display:flex;gap:10px;align-items:center;">
            <button class="btn primary" type="button" onclick="submitDmca()">Submit Report</button>
            <span id="dmcaStatus" style="font-size:0.86rem;color:var(--muted);"></span>
          </div>
        </div>
      </div>
    </div>
  </div>

  <script>
    const absStreamUrl = new URL({dl_path!r}, window.location.origin).href;
    document.getElementById('vlcBtn').href = 'vlc://' + absStreamUrl;
    document.getElementById('mxBtn').href =
      'intent:' + absStreamUrl + '#Intent;package=com.mxtech.videoplayer.ad;S.title=' +
      encodeURIComponent({video.file_name!r}) + ';end';

    function toggleDmca() {{
      const el = document.getElementById('dmcaModal');
      el.style.display = el.style.display === 'block' ? 'none' : 'block';
    }}

    async function submitDmca() {{
      const reason = document.getElementById('dmcaReason').value.trim();
      const contact = document.getElementById('dmcaContact').value.trim();
      const statusEl = document.getElementById('dmcaStatus');
      if (reason.length < 5) {{
        statusEl.textContent = 'Please enter a valid reason (min 5 chars).';
        return;
      }}
      statusEl.textContent = 'Submitting...';
      try {{
        const res = await fetch('/api/dmca', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ video_id: {video.video_id!r}, reason, contact }})
        }});
        const d = await res.json();
        if (d.success) {{
          statusEl.textContent = '✅ Report submitted! Ticket ID: ' + d.report_id;
          document.getElementById('dmcaReason').value = '';
        }} else {{
          statusEl.textContent = '⚠️ ' + (d.error || 'Submission failed');
        }}
      }} catch (e) {{
        statusEl.textContent = '❌ Network error: ' + e.message;
      }}
    }}
  </script>
</body>
</html>"""


class VideoStreamManager:
    """Manages SSD Hot-Cache, Telegram file fetching, Range streaming & DMCA cache eviction."""

    def __init__(self, config: BotConfig, db: BotDatabase) -> None:
        self.config = config
        self.db = db
        self.cache_dir: Path = config.video_cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._stream_sem = asyncio.Semaphore(config.max_concurrent_streams)
        self._download_locks: Dict[str, asyncio.Lock] = {}

    def cache_file_path(self, video_id: str) -> Path:
        return self.cache_dir / f"{video_id.upper()}.bin"

    def evict_cached_video(self, video_id: str) -> bool:
        """Delete cached video file immediately (used on DMCA takedown)."""
        removed = False
        for suffix in (".bin", ".part"):
            p = self.cache_dir / f"{video_id.upper()}{suffix}"
            if p.exists():
                try:
                    p.unlink()
                    removed = True
                except OSError:
                    pass
        return removed

    def enforce_cache_limit(self) -> int:
        """Auto-delete least-recently-used cached videos when cache exceeds MAX_VIDEO_CACHE_GB."""
        max_bytes = int(self.config.max_video_cache_gb * (1024**3))
        files = []
        total_bytes = 0
        for p in self.cache_dir.glob("*.bin"):
            try:
                st = p.stat()
                files.append((st.st_mtime, st.st_size, p))
                total_bytes += st.st_size
            except OSError:
                pass

        if total_bytes <= max_bytes:
            return 0

        # Oldest accessed/modified files evicted first
        files.sort(key=lambda item: item[0])
        evicted = 0
        for _mtime, size, path in files:
            if total_bytes <= max_bytes:
                break
            try:
                path.unlink()
                total_bytes -= size
                evicted += 1
            except OSError:
                pass
        if evicted:
            logger.info("Hot-Cache auto-cleaned %d old video(s) to stay under %.1f GB.", evicted, self.config.max_video_cache_gb)
        return evicted

    def _get_lock(self, video_id: str) -> asyncio.Lock:
        vid = video_id.upper()
        if vid not in self._download_locks:
            self._download_locks[vid] = asyncio.Lock()
        return self._download_locks[vid]

    async def ensure_cached(self, video: VideoRecord) -> Optional[Path]:
        """Ensure video exists in VPS SSD Hot-Cache (single in-flight Telegram download per video!)."""
        target = self.cache_file_path(video.video_id)
        if target.exists() and target.stat().st_size > 0:
            try:
                os.utime(target, None)  # Refresh LRU timestamp
            except OSError:
                pass
            return target

        if not self.config.bot_token:
            return None

        lock = self._get_lock(video.video_id)
        async with lock:
            if target.exists() and target.stat().st_size > 0:
                return target

            api_base = self.config.telegram_api_base_url.rstrip("/")
            token = self.config.bot_token
            part_path = self.cache_dir / f"{video.video_id.upper()}.part"

            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
                # 1. Query getFile on Telegram Bot API (or Local Bot API Server for <=2GB files)
                gf_resp = await client.get(
                    f"{api_base}/bot{token}/getFile",
                    params={"file_id": video.file_id},
                )
                if gf_resp.status_code != 200:
                    logger.warning("Telegram getFile failed (%s): %s", gf_resp.status_code, gf_resp.text[:200])
                    return None
                gf_json = gf_resp.json()
                file_path_str = ((gf_json.get("result") or {}).get("file_path") or "").strip()
                if not file_path_str:
                    return None

                # Local Bot API Server can return an absolute local path directly on disk!
                if file_path_str.startswith("/") and Path(file_path_str).exists():
                    return Path(file_path_str)

                dl_url = f"{api_base}/file/bot{token}/{file_path_str.lstrip('/')}"
                try:
                    async with client.stream("GET", dl_url) as stream_resp:
                        if stream_resp.status_code != 200:
                            return None
                        with open(part_path, "wb") as fp:
                            async for chunk in stream_resp.aiter_bytes(chunk_size=STREAM_CHUNK_SIZE):
                                fp.write(chunk)
                    part_path.replace(target)
                    self.enforce_cache_limit()
                    return target
                except Exception as exc:
                    logger.error("Failed caching video %s: %s", video.video_id, exc)
                    try:
                        if part_path.exists():
                            part_path.unlink()
                    except OSError:
                        pass
                    return None

    async def handle_watch(self, request: web.Request) -> web.Response:
        vid = request.match_info.get("video_id", "").strip().upper()
        video = self.db.get_video(vid)
        if video is None:
            return web.Response(status=404, text="Video ID not found.")
        if video.status == "dmca_removed":
            return web.Response(
                status=451,
                text=render_dmca_removed_html(video.video_id, video.dmca_reason),
                content_type="text/html",
            )
        if video.is_expired:
            return web.Response(status=410, text="This video link has expired.")

        dl_path = f"/dl/{video.video_id}"
        return web.Response(
            text=render_watch_player_html(video, dl_path=dl_path),
            content_type="text/html",
        )

    async def handle_download_or_stream(self, request: web.Request) -> web.StreamResponse:
        vid = request.match_info.get("video_id", "").strip().upper()
        video = self.db.get_video(vid)
        if video is None:
            return web.Response(status=404, text="Video ID not found.")
        if video.status == "dmca_removed":
            return web.Response(
                status=451,
                text=render_dmca_removed_html(video.video_id, video.dmca_reason),
                content_type="text/html",
            )
        if video.is_expired:
            return web.Response(status=410, text="This video link has expired.")

        if self._stream_sem.locked():
            return web.Response(
                status=503,
                text="Server stream slots are momentarily full — please retry in a few seconds.",
            )

        async with self._stream_sem:
            cached_path = await self.ensure_cached(video)
            if cached_path is None or not cached_path.exists():
                return web.Response(
                    status=502,
                    text=(
                        "Unable to fetch video stream from Telegram. "
                        "Note: Standard Bot API limits files to 20MB; configure Local Bot API Server "
                        "(TELEGRAM_API_BASE_URL) in .env for files up to 2GB."
                    ),
                )

            file_size = cached_path.stat().st_size
            range_header = request.headers.get("Range", "")
            start = 0
            end = file_size - 1
            status_code = 200

            if range_header:
                m = RANGE_RE.match(range_header.strip())
                if m:
                    s_str, e_str = m.group(1), m.group(2)
                    if s_str:
                        start = int(s_str)
                        end = int(e_str) if e_str else (file_size - 1)
                    elif e_str:
                        suffix_len = int(e_str)
                        start = max(0, file_size - suffix_len)
                        end = file_size - 1
                    if start >= file_size or start > end:
                        return web.Response(
                            status=416,
                            headers={"Content-Range": f"bytes */{file_size}"},
                        )
                    status_code = 206

            if start == 0:
                self.db.increment_video_views(video.video_id)

            content_len = end - start + 1
            as_attachment = request.query.get("download") == "1"
            disp_type = "attachment" if as_attachment else "inline"
            safe_filename = quote(video.file_name)

            headers = {
                "Content-Type": video.mime_type or "application/octet-stream",
                "Accept-Ranges": "bytes",
                "Content-Length": str(content_len),
                "Content-Disposition": f"{disp_type}; filename*=UTF-8''{safe_filename}",
            }
            if status_code == 206:
                headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

            resp = web.StreamResponse(status=status_code, headers=headers)
            await resp.prepare(request)

            with open(cached_path, "rb") as fp:
                fp.seek(start)
                remaining = content_len
                while remaining > 0:
                    read_size = min(STREAM_CHUNK_SIZE, remaining)
                    chunk = fp.read(read_size)
                    if not chunk:
                        break
                    try:
                        await resp.write(chunk)
                    except (ConnectionResetError, asyncio.CancelledError):
                        break
                    remaining -= len(chunk)

            try:
                await resp.write_eof()
            except Exception:
                pass
            return resp
