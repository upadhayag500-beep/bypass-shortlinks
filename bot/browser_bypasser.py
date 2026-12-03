"""Tier 2: Headless Playwright Bypasser running this repository's Userscripts."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

from bot.domains import REPO_ROOT, get_registry, is_noise_or_ad_url, is_safe_public_url

logger = logging.getLogger(__name__)

GM_POLYFILL_JS = r"""
(() => {
  'use strict';
  // Anti-headless & visibility stealth
  try {
    Object.defineProperty(navigator, 'webdriver', { get: () => false, configurable: true });
    Object.defineProperty(document, 'hidden', { get: () => false, configurable: true });
    Object.defineProperty(document, 'visibilityState', { get: () => 'visible', configurable: true });
    Object.defineProperty(document, 'webkitVisibilityState', { get: () => 'visible', configurable: true });
    document.hasFocus = () => true;
    if (!window.chrome) window.chrome = { runtime: {} };
  } catch (_) {}

  // Suppress blocking browser dialogs
  try {
    window.alert = () => {};
    window.confirm = () => true;
    window.prompt = () => '';
  } catch (_) {}

  window.__bspCapturedUrl = null;
  window.__bspCapture = function(u) {
    if (!u || typeof u !== 'string') return;
    if (!/^https?:\/\//i.test(u)) return;
    const low = u.toLowerCase();
    const bad = ['googlesyndication','doubleclick','popads','popcash','propellerads','adsterra','exoclick','javascript:'];
    if (bad.some(b => low.includes(b))) return;
    window.__bspCapturedUrl = u;
  };

  // Pre-seed GM storage so indian.user.js & MonkeyConfig run in full Auto-Redirect mode
  const _store = {
    'bsp_auto': true,
    '_MonkeyConfig_Additional_AIO_Bypass_Settings_cfg': JSON.stringify({
      BlogDelay: false,
      SetDelay: 0,
      TimerFC: true,
      TDelay: 250,
      SameTab: true,
      RightFC: true,
      BlockFC: true,
      BlockPop: true,
      AntiDebug: true,
      Adblock: true,
      Prompt: true,
      AutoTurnstile: true,
      SkipQueue: true,
      SafeForm: true,
      DomainMode: false
    })
  };

  window.unsafeWindow = window;
  window.GM_getValue = function(k, defVal) {
    return Object.prototype.hasOwnProperty.call(_store, k) ? _store[k] : defVal;
  };
  window.GM_setValue = function(k, val) { _store[k] = val; };
  window.GM_registerMenuCommand = function() { return 1; };
  window.GM_unregisterMenuCommand = function() {};
  window.GM_setClipboard = function() {};
  window.GM_addStyle = function(css) {
    try {
      const s = document.createElement('style');
      s.textContent = css;
      (document.head || document.documentElement).appendChild(s);
      return s;
    } catch (_) { return null; }
  };
  window.GM_openInTab = function(url) {
    if (url && /^https?:\/\//i.test(url)) {
      window.__bspCapture(url);
      try { window.location.assign(url); } catch (_) {}
    }
    return { close() {} };
  };
  window.GM_xmlhttpRequest = function(details) {
    const method = details.method || 'GET';
    const headers = details.headers || {};
    fetch(details.url, {
      method,
      headers,
      body: method !== 'GET' && method !== 'HEAD' ? details.data : undefined,
      credentials: 'include'
    }).then(async (resp) => {
      const text = await resp.text();
      let parsed = text;
      if (details.responseType === 'json') {
        try { parsed = JSON.parse(text); } catch (_) {}
      }
      if (typeof details.onload === 'function') {
        details.onload({
          status: resp.status,
          statusText: resp.statusText,
          responseText: text,
          response: parsed,
          finalUrl: resp.url
        });
      }
    }).catch((err) => {
      if (typeof details.onerror === 'function') details.onerror(err);
    });
  };

  // Capture window.open redirects into same-tab capture instead of spawning popups
  const _origOpen = window.open;
  window.open = function(url) {
    if (url && /^https?:\/\//i.test(String(url))) {
      const sUrl = String(url);
      if (!sUrl.startsWith(window.location.origin)) {
        window.__bspCapture(sUrl);
      }
      try { window.location.assign(sUrl); } catch (_) {}
    }
    return null;
  };
})();
"""

UNIVERSAL_HEADLESS_HELPER_JS = r"""
(() => {
  'use strict';
  // Accelerate artificial countdown timers (250ms..90s -> 60ms)
  const _oST = window.setTimeout.bind(window);
  const _oSI = window.setInterval.bind(window);
  const _fast = (d) => {
    const n = Number(d) || 0;
    return (n > 250 && n <= 90000) ? 60 : n;
  };
  window.setTimeout = function(fn, d, ...rest) { return _oST(fn, _fast(d), ...rest); };
  window.setInterval = function(fn, d, ...rest) { return _oSI(fn, _fast(d), ...rest); };

  // Sniff XHR / fetch JSON responses for destination URLs (e.g. AdLinkFly /links/go)
  const _checkJsonText = (txt) => {
    if (!txt || txt.length > 200000) return;
    try {
      const j = JSON.parse(txt);
      const keys = ['url', 'destination', 'redirect', 'link', 'target', 'href', 'result', 'goto'];
      const scan = (obj) => {
        if (!obj || typeof obj !== 'object') return;
        for (const k of keys) {
          const v = obj[k];
          if (typeof v === 'string' && /^https?:\/\//i.test(v) && !v.includes(location.hostname)) {
            window.__bspCapture(v);
            return;
          }
          if (v && typeof v === 'object') scan(v);
        }
      };
      scan(j);
    } catch (_) {}
  };

  const _origFetch = window.fetch.bind(window);
  window.fetch = function(...args) {
    return _origFetch(...args).then((res) => {
      try { res.clone().text().then(_checkJsonText).catch(() => {}); } catch (_) {}
      return res;
    });
  };

  const _origXhrOpen = XMLHttpRequest.prototype.open;
  const _origXhrSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(m, u, ...rest) {
    this.__u = u;
    return _origXhrOpen.call(this, m, u, ...rest);
  };
  XMLHttpRequest.prototype.send = function(...args) {
    this.addEventListener('load', function() {
      try { _checkJsonText(this.responseText); } catch (_) {}
    }, { once: true });
    return _origXhrSend.apply(this, args);
  };

  // Periodic fallback scanner for bypass.city/adbypass resolved URLs & AdLinkFly forms
  _oSI(() => {
    try {
      // Check bypass.city / adbypass.org resolved text
      if (/bypass\.city|adbypass\.org/i.test(location.hostname) && document.body) {
        const txt = document.body.innerText || '';
        const m = txt.match(/The resolved url is:\s*([^\s\n]+)/i);
        if (m && m[1] && !m[1].endsWith('...')) {
          const dest = /^https?:\/\//i.test(m[1]) ? m[1] : 'https://' + m[1];
          window.__bspCapture(dest);
        }
      }
      // Check unlocked a.get-link with real external href
      const gl = document.querySelector('a.get-link:not(.disabled)[href^="http"], a#btn-main[href^="http"], a#gotolink[href^="http"]');
      if (gl && gl.href && !gl.href.includes('javascript:') && !gl.href.includes(location.hostname)) {
        window.__bspCapture(gl.href);
      }
    } catch (_) {}
  }, 500);
})();
"""


@dataclass
class BrowserBypassAttempt:
    resolved_url: str
    changed: bool
    method: str = "browser+userscript"
    hops: List[str] = field(default_factory=list)
    error: Optional[str] = None


def _is_js_syntax_valid(file_path: Path) -> bool:
    """Validate JS file syntax with `node --check` if node is available."""
    if not file_path.exists():
        return False
    node_bin = shutil.which("node")
    if not node_bin:
        return True
    try:
        proc = subprocess.run(
            [node_bin, "--check", str(file_path)],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return True


def load_repo_userscripts(repo_root: Path = REPO_ROOT) -> List[tuple[str, str]]:
    """Load MonkeyConfig + clean extra_bypasses/*.js (+ main userscript if syntax-valid)."""
    scripts: List[tuple[str, str]] = [
        ("gm_polyfill", GM_POLYFILL_JS),
        ("universal_helper", UNIVERSAL_HEADLESS_HELPER_JS),
    ]

    monkey_cfg = repo_root / "MonkeyConfig-Mod.js"
    if _is_js_syntax_valid(monkey_cfg):
        scripts.append(("MonkeyConfig-Mod.js", monkey_cfg.read_text(encoding="utf-8", errors="ignore")))

    # Load main userscript if syntax-valid
    for main_name in ("Bypass_Shortlinks.user.js", "Bypass_Shortlinks_Original.user.js"):
        main_file = repo_root / main_name
        if _is_js_syntax_valid(main_file):
            scripts.append((main_name, main_file.read_text(encoding="utf-8", errors="ignore")))
            break

    # Load all modular extra_bypasses (skip feedback UI widget in headless mode)
    extra_dir = repo_root / "extra_bypasses"
    if extra_dir.exists():
        for js_path in sorted(extra_dir.glob("*.js")):
            if js_path.name == "feedback.user.js":
                continue
            if _is_js_syntax_valid(js_path):
                scripts.append((js_path.name, js_path.read_text(encoding="utf-8", errors="ignore")))
            else:
                logger.warning("Skipping userscript with syntax error: %s", js_path.name)

    return scripts


class BrowserBypasser:
    """Manages a warm headless Chromium instance with concurrency control and userscript injection."""

    def __init__(
        self,
        concurrency: int = 2,
        timeout: float = 45.0,
        repo_root: Path = REPO_ROOT,
        allow_local: bool = False,
    ) -> None:
        self.concurrency = max(1, concurrency)
        self.timeout = timeout
        self.repo_root = repo_root
        self.allow_local = allow_local
        self.registry = get_registry()
        self._sem = asyncio.Semaphore(self.concurrency)
        self._init_lock = asyncio.Lock()
        self._playwright = None
        self._browser = None
        self._available: Optional[bool] = None
        self._unavailable_reason: str = ""
        self._scripts: List[tuple[str, str]] = load_repo_userscripts(repo_root)

    @property
    def loaded_scripts_count(self) -> int:
        return len(self._scripts)

    @property
    def is_available(self) -> Optional[bool]:
        return self._available

    @property
    def unavailable_reason(self) -> str:
        return self._unavailable_reason

    async def ensure_started(self) -> bool:
        if self._browser is not None and self._browser.is_connected():
            return True
        if self._available is False:
            return False

        async with self._init_lock:
            if self._browser is not None and self._browser.is_connected():
                return True
            if self._available is False:
                return False
            try:
                from playwright.async_api import async_playwright

                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-gpu",
                        "--disable-blink-features=AutomationControlled",
                        "--no-first-run",
                        "--no-zygote",
                    ],
                )
                self._available = True
                logger.info(
                    "Headless Chromium started with %d injected userscript modules.",
                    len(self._scripts),
                )
                return True
            except Exception as exc:
                self._available = False
                self._unavailable_reason = f"{type(exc).__name__}: {exc}"
                logger.warning("Headless browser unavailable (%s). Falling back to HTTP engine.", self._unavailable_reason)
                return False

    async def close(self) -> None:
        async with self._init_lock:
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._playwright is not None:
                try:
                    await self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None

    async def bypass(self, url: str) -> BrowserBypassAttempt:
        if not is_safe_public_url(url, allow_local=self.allow_local):
            return BrowserBypassAttempt(
                resolved_url=url,
                changed=False,
                error="Invalid or internal URL blocked.",
            )

        started = await self.ensure_started()
        if not started or self._browser is None:
            return BrowserBypassAttempt(
                resolved_url=url,
                changed=False,
                error="Headless browser is not installed in this environment.",
            )

        hops: List[str] = []
        async with self._sem:
            context = await self._browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 800},
                java_script_enabled=True,
                ignore_https_errors=False,
            )
            try:
                # Inject polyfill + userscripts at document-start
                for _name, code in self._scripts:
                    await context.add_init_script(code)

                page = await context.new_page()

                # Block heavy assets & ad networks to keep RAM/bandwidth minimal
                async def _route_filter(route) -> None:
                    req = route.request
                    r_url = req.url
                    if not is_safe_public_url(r_url, allow_local=self.allow_local):
                        await route.abort()
                        return
                    if is_noise_or_ad_url(r_url) and "captcha" not in r_url.lower():
                        await route.abort()
                        return
                    if req.resource_type in {"image", "media", "font"} and "captcha" not in r_url.lower():
                        await route.abort()
                        return
                    await route.continue_()

                await page.route("**/*", _route_filter)

                def _on_frame_navigated(frame) -> None:
                    if frame == page.main_frame:
                        cur = frame.url
                        if cur and cur.startswith(("http://", "https://")) and cur != url:
                            if not hops or hops[-1] != cur:
                                hops.append(cur)

                page.on("framenavigated", _on_frame_navigated)

                try:
                    await page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=min(20_000, int(self.timeout * 1000)),
                    )
                except Exception as nav_exc:
                    logger.debug("Initial goto warning for %s: %s", url, nav_exc)

                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.timeout
                last_seen = url

                while loop.time() < deadline:
                    await asyncio.sleep(0.45)

                    # 1. Check JS-captured URL (from XHR, GM_openInTab, window.open, bypass.city)
                    try:
                        captured = await page.evaluate("window.__bspCapturedUrl")
                    except Exception:
                        captured = None

                    if (
                        isinstance(captured, str)
                        and captured.startswith(("http://", "https://"))
                        and is_safe_public_url(captured, allow_local=self.allow_local)
                        and not is_noise_or_ad_url(captured)
                    ):
                        if captured not in hops and captured != url:
                            hops.append(captured)
                        if not self.registry.is_known_shortlink(captured):
                            return BrowserBypassAttempt(
                                resolved_url=captured,
                                changed=(captured != url),
                                hops=hops,
                            )
                        # Intermediate shortener step (e.g. techmint.in) -> follow it!
                        if captured != page.url:
                            try:
                                await page.evaluate("window.__bspCapturedUrl = null")
                                await page.goto(captured, wait_until="domcontentloaded", timeout=15_000)
                            except Exception:
                                pass

                    # 2. Check current main-frame URL
                    cur_url = page.url
                    if (
                        cur_url
                        and cur_url.startswith(("http://", "https://"))
                        and cur_url != url
                        and is_safe_public_url(cur_url, allow_local=self.allow_local)
                        and not is_noise_or_ad_url(cur_url)
                    ):
                        cur_host = (urlparse(cur_url).hostname or "").lower()
                        # Wait if currently on intermediate bypass.city / adbypass page
                        if "adbypass.org" in cur_host or "bypass.city" in cur_host:
                            last_seen = cur_url
                            continue
                        if not self.registry.is_known_shortlink(cur_url):
                            # Give 600ms in case an instant final redirect happens
                            await asyncio.sleep(0.6)
                            final_cur = page.url
                            if (
                                final_cur.startswith(("http://", "https://"))
                                and is_safe_public_url(final_cur, allow_local=self.allow_local)
                                and not is_noise_or_ad_url(final_cur)
                            ):
                                cur_url = final_cur
                            return BrowserBypassAttempt(
                                resolved_url=cur_url,
                                changed=True,
                                hops=hops,
                            )
                        last_seen = cur_url

                # Timed out waiting for final escape; check if trapped on captcha / Cloudflare
                err_msg = "Bypass timed out (site may require interactive Cloudflare/reCAPTCHA challenge)."
                try:
                    title = (await page.title()).lower()
                    if "just a moment" in title or "attention required" in title:
                        err_msg = "Blocked by interactive Cloudflare Turnstile protection."
                except Exception:
                    pass

                return BrowserBypassAttempt(
                    resolved_url=last_seen,
                    changed=(last_seen != url and not self.registry.is_known_shortlink(last_seen)),
                    hops=hops,
                    error=err_msg if (last_seen == url or self.registry.is_known_shortlink(last_seen)) else None,
                )
            finally:
                await context.close()
