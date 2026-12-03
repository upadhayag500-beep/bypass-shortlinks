"""Tier 1: Fast asynchronous HTTP / Redirect / AdLinkFly / HTML / JS Bypasser."""

from __future__ import annotations

import asyncio
import base64
import codecs
import json
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from bot.domains import FINAL_DESTINATION_DOMAINS, get_registry, is_noise_or_ad_url, is_safe_public_url

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
}

REDIRECT_QUERY_KEYS = (
    "url",
    "u",
    "q",
    "dest",
    "destination",
    "redirect",
    "redirect_to",
    "redirect_url",
    "return",
    "return_to",
    "to",
    "link",
    "target",
    "goto",
    "go",
    "out",
    "r",
    "s",
    "BypassResults",
)

BASE64_HTTP_RE = re.compile(r"(aHR0c(?:HM6Ly|DovL)[A-Za-z0-9+/=_-]{8,})")
DOUBLE_B64_HTTP_RE = re.compile(r"(YUhSMGN(?:ITTZMe|DovL)[A-Za-z0-9+/=_-]{10,})")

JS_REDIRECT_PATTERNS = [
    re.compile(
        r"""(?:window\.|document\.|self\.|top\.)?location(?:\.href)?\s*=\s*['"](https?://[^'"]+)['"]""",
        re.IGNORECASE,
    ),
    re.compile(
        r"""location\.(?:replace|assign)\s*\(\s*['"](https?://[^'"]+)['"]\s*\)""",
        re.IGNORECASE,
    ),
    re.compile(
        r"""location(?:\.href|\.(?:replace|assign))?\s*[=(]\s*atob\(\s*['"]([A-Za-z0-9+/=_-]{12,})['"]\s*\)""",
        re.IGNORECASE,
    ),
    re.compile(
        r"""var\s+click_url\s*=\s*['"](https?://[^'"]+)['"]""",
        re.IGNORECASE,
    ),
]

META_REFRESH_RE = re.compile(
    r"""^\s*\d+(?:\.\d+)?\s*;\s*url\s*=\s*['"]?([^'"]+)['"]?\s*$""",
    re.IGNORECASE,
)

HARDENED_API_DOMAINS = (
    "linkvertise.com",
    "link-to.net",
    "up-to-down.net",
    "direct-link.net",
    "file-link.net",
    "loot-link.com",
    "loot-links.com",
    "lootlink.org",
    "lootlinks.co",
    "links-loot.com",
    "linksloot.net",
    "bleleadersto.com",
    "tonordersitye.com",
    "daughablelea.com",
    "mdlinkshub.com",
)


@dataclass
class HTTPBypassAttempt:
    resolved_url: str
    changed: bool
    method: str
    hops: List[str] = field(default_factory=list)
    needs_browser: bool = False
    error: Optional[str] = None


def _try_decode_base64_url(token: str) -> Optional[str]:
    """Decode standard or URL-safe Base64 (1x or 2x) if it yields an HTTP(S) URL."""
    cleaned = token.strip()
    if len(cleaned) < 10:
        return None
    for depth in range(2):
        padded = cleaned + "=" * ((4 - len(cleaned) % 4) % 4)
        decoded_bytes = None
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                decoded_bytes = decoder(padded)
                break
            except Exception:
                continue
        if not decoded_bytes:
            return None
        try:
            text = decoded_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            return None
        if text.startswith(("http://", "https://")) and " " not in text:
            return text
        cleaned = text
    return None


def _decode_adfly_ysmm(ysmm: str) -> Optional[str]:
    """Decode Adf.ly 'ysmm' variable into destination URL."""
    try:
        left = ""
        right = ""
        for idx, ch in enumerate(ysmm):
            if idx % 2 == 0:
                left += ch
            else:
                right = ch + right
        combined = list(left + right)
        i = 0
        while i < len(combined):
            if combined[i].isdigit():
                for j in range(i + 1, len(combined)):
                    if combined[j].isdigit():
                        s = int(combined[i]) ^ int(combined[j])
                        if s < 10:
                            combined[i] = str(s)
                        i = j
                        break
            i += 1
        decoded = base64.b64decode("".join(combined) + "===").decode("utf-8", errors="ignore")
        candidate = decoded[16:-16]
        if candidate.startswith(("http://", "https://")):
            return candidate
    except Exception:
        pass
    return None


def unwrap_url_params(url: str) -> Optional[Tuple[str, str]]:
    """Extract embedded destination URL from query parameters, base64 tokens, or shims."""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query, keep_blank_values=False)

        # 1. Standard redirect query keys
        for key in REDIRECT_QUERY_KEYS:
            for val in qs.get(key, []):
                unquoted = unquote(val).strip()
                if unquoted.startswith(("http://", "https://")) and unquoted != url:
                    return unquoted, f"query:{key}"
                b64 = _try_decode_base64_url(val)
                if b64 and b64 != url:
                    return b64, f"base64:{key}"
                rot = codecs.decode(val, "rot_13")
                b64_rot = _try_decode_base64_url(rot)
                if b64_rot and b64_rot != url:
                    return b64_rot, f"rot13+base64:{key}"

        # 2. Scan all query values for base64-encoded http(s) URLs
        for key, vals in qs.items():
            for val in vals:
                b64 = _try_decode_base64_url(val)
                if b64 and b64 != url:
                    return b64, f"base64:{key}"

        # 3. Scan URL fragment/path for embedded aHR0c... tokens
        for target_part in (parsed.fragment, parsed.query):
            if not target_part:
                continue
            m2 = DOUBLE_B64_HTTP_RE.search(target_part)
            if m2:
                b64 = _try_decode_base64_url(m2.group(1))
                if b64 and b64 != url:
                    return b64, "double-base64"
            m1 = BASE64_HTTP_RE.search(target_part)
            if m1:
                b64 = _try_decode_base64_url(m1.group(1))
                if b64 and b64 != url:
                    return b64, "base64-url"
    except Exception:
        pass
    return None


def _extract_url_from_json(data: object, exclude_host: str = "") -> Optional[str]:
    """Recursively extract destination URL from JSON API responses."""
    if isinstance(data, dict):
        priority_keys = (
            "destination",
            "url",
            "result",
            "redirect",
            "link",
            "target",
            "href",
            "goto",
            "final",
            "location",
            "to",
            "out",
            "data",
            "response",
        )
        for k in priority_keys:
            if k not in data:
                continue
            v = data[k]
            if isinstance(v, str) and v.startswith(("http://", "https://")):
                if not exclude_host or exclude_host not in v.lower():
                    if not is_noise_or_ad_url(v):
                        return v
            elif isinstance(v, (dict, list)):
                nested = _extract_url_from_json(v, exclude_host)
                if nested:
                    return nested
    elif isinstance(data, list):
        for item in data:
            nested = _extract_url_from_json(item, exclude_host)
            if nested:
                return nested
    return None


class HTTPBypasser:
    """Fast Tier-1 HTTP bypasser supporting redirects, AdLinkFly, base64, meta/JS & site parsers."""

    def __init__(self, timeout: float = 15.0, allow_local: bool = False) -> None:
        self.timeout = timeout
        self.allow_local = allow_local
        self.registry = get_registry()

    async def bypass(self, url: str) -> HTTPBypassAttempt:
        hops: List[str] = []
        current_url = url.strip()

        if not is_safe_public_url(current_url, allow_local=self.allow_local):
            return HTTPBypassAttempt(
                resolved_url=current_url,
                changed=False,
                method="rejected",
                error="Invalid or private/internal URL blocked for safety.",
            )

        # Step 1: Instant query/base64 parameter unwrapping
        unwrapped = unwrap_url_params(current_url)
        if unwrapped:
            next_url, method = unwrapped
            if is_safe_public_url(next_url, allow_local=self.allow_local):
                hops.append(next_url)
                current_url = next_url
                if not self.registry.is_known_shortlink(current_url):
                    return HTTPBypassAttempt(
                        resolved_url=current_url,
                        changed=True,
                        method=method,
                        hops=hops,
                    )

        # Step 2: Check hardened shorteners via public bypass API first
        host = (urlparse(current_url).hostname or "").lower().removeprefix("www.")
        if any(host == d or host.endswith("." + d) for d in HARDENED_API_DOMAINS):
            api_res = await self._try_external_bypass_api(current_url)
            if api_res and is_safe_public_url(api_res, allow_local=self.allow_local):
                hops.append(api_res)
                return HTTPBypassAttempt(
                    resolved_url=api_res,
                    changed=True,
                    method="bypass-api",
                    hops=hops,
                )

        # Step 3: HTTP session with manual redirect inspection + HTML/AdLinkFly analysis
        limits = httpx.Limits(max_keepalive_connections=10, max_connections=20)
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=httpx.Timeout(self.timeout, connect=8.0),
            follow_redirects=False,
            limits=limits,
            verify=True,
        ) as client:
            method_used = "http"
            for _step in range(15):
                if not is_safe_public_url(current_url, allow_local=self.allow_local):
                    break

                # Unwrap query params if an intermediate hop added ?url=... or ?r=base64
                unwrapped = unwrap_url_params(current_url)
                if unwrapped:
                    cand_url, m_name = unwrapped
                    if is_safe_public_url(cand_url, allow_local=self.allow_local) and cand_url != current_url:
                        hops.append(cand_url)
                        current_url = cand_url
                        method_used = m_name
                        if not self.registry.is_known_shortlink(current_url):
                            break
                        continue

                try:
                    status_code, headers, html = await self._fetch_html_or_redirect(client, current_url)
                except httpx.RequestError as exc:
                    return HTTPBypassAttempt(
                        resolved_url=current_url,
                        changed=(current_url != url),
                        method=method_used,
                        hops=hops,
                        needs_browser=True,
                        error=f"HTTP connection error: {type(exc).__name__}",
                    )

                # Handle 3xx HTTP Location redirects
                if status_code in {301, 302, 303, 307, 308}:
                    loc = headers.get("location")
                    if not loc:
                        break
                    next_url = urljoin(current_url, loc.strip())
                    if not is_safe_public_url(next_url, allow_local=self.allow_local):
                        break
                    if next_url == current_url or next_url in hops:
                        break
                    hops.append(next_url)
                    current_url = next_url
                    method_used = "http-redirect"
                    # Stop immediately if we reached a major final destination (Drive, Mega, YouTube, etc.)
                    if self._is_final_destination_domain(current_url) and not unwrap_url_params(current_url):
                        break
                    continue

                # Non-HTML endpoint (e.g. direct .mkv / .mp4 / .zip / .apk stream) -> reached final file!
                content_type = headers.get("content-type", "").lower()
                if "text/html" not in content_type and "application/xhtml" not in content_type:
                    break

                # Cloudflare challenge / Turnstile / 403 / 503 bot wall -> hand off to Browser
                if self._looks_like_cloudflare_or_captcha(status_code, html):
                    return HTTPBypassAttempt(
                        resolved_url=current_url,
                        changed=(current_url != url),
                        method=method_used,
                        hops=hops,
                        needs_browser=True,
                    )

                # Analyze HTML for site-specific & generic shortener patterns
                extracted = await self._analyze_html_and_solve(client, current_url, html)
                if extracted:
                    next_url, solve_method = extracted
                    if (
                        is_safe_public_url(next_url, allow_local=self.allow_local)
                        and next_url != current_url
                        and next_url not in hops
                    ):
                        hops.append(next_url)
                        current_url = next_url
                        method_used = solve_method
                        if not self.registry.is_known_shortlink(current_url):
                            break
                        continue

                # Nothing more extracted in HTTP; check if current_url is still a known shortlink
                if self.registry.is_known_shortlink(current_url) or current_url == url:
                    return HTTPBypassAttempt(
                        resolved_url=current_url,
                        changed=(current_url != url),
                        method=method_used,
                        hops=hops,
                        needs_browser=True,
                    )
                break

        return HTTPBypassAttempt(
            resolved_url=current_url,
            changed=(current_url != url),
            method=method_used,
            hops=hops,
            needs_browser=(current_url == url or self.registry.is_known_shortlink(current_url)),
        )

    @staticmethod
    def _is_final_destination_domain(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower().removeprefix("www.")
        if not host:
            return False
        return any(host == fin or host.endswith("." + fin) for fin in FINAL_DESTINATION_DOMAINS)

    async def _fetch_html_or_redirect(
        self, client: httpx.AsyncClient, url: str
    ) -> tuple[int, dict[str, str], str]:
        """Stream GET so large binary files (.mkv/.zip/.apk) never download into memory."""
        async with client.stream("GET", url) as resp:
            status = resp.status_code
            headers = {k.lower(): v for k, v in resp.headers.items()}
            if status in {301, 302, 303, 307, 308}:
                return status, headers, ""
            ctype = headers.get("content-type", "").lower()
            if "text/html" not in ctype and "application/xhtml" not in ctype:
                return status, headers, ""
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                chunks.append(chunk)
                total += len(chunk)
                if total >= 400_000:
                    break
            raw = b"".join(chunks)
            encoding = resp.encoding or "utf-8"
            return status, headers, raw.decode(encoding, errors="replace")

    @staticmethod
    def _looks_like_cloudflare_or_captcha(status_code: int, html: str) -> bool:
        if status_code in {403, 429, 503}:
            low = html.lower()
            if (
                "just a moment..." in low
                or "cf-browser-verification" in low
                or "challenges.cloudflare.com" in low
                or "_cf_chl_opt" in low
            ):
                return True
        return False

    async def _try_external_bypass_api(self, url: str) -> Optional[str]:
        if not self.allow_local:
            api_endpoints = [
                f"https://api.bypass.vip/bypass?url={url}",
            ]
            async with httpx.AsyncClient(
                headers={"User-Agent": BROWSER_UA, "Accept": "application/json"},
                timeout=8.0,
            ) as client:
                for ep in api_endpoints:
                    try:
                        r = await client.get(ep)
                        if r.status_code == 200:
                            data = r.json()
                            dest = _extract_url_from_json(data)
                            if dest and dest != url:
                                return dest
                    except Exception:
                        continue
        return None

    async def _analyze_html_and_solve(
        self,
        client: httpx.AsyncClient,
        current_url: str,
        html: str,
    ) -> Optional[Tuple[str, str]]:
        parsed = urlparse(current_url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        soup = BeautifulSoup(html, "html.parser")

        # 1. MediaFire direct download extraction
        if "mediafire.com" in host:
            dl_btn = soup.select_one("a#downloadButton[href], a.popsok[href]")
            if dl_btn:
                scrambled = dl_btn.get("data-scrambled-url")
                if scrambled:
                    dec = _try_decode_base64_url(str(scrambled))
                    if dec:
                        return dec, "mediafire"
                href = str(dl_btn.get("href", "")).strip()
                if href.startswith(("http://", "https://")) and "javascript:" not in href:
                    return href, "mediafire"

        # 2. ModsFire direct download button
        if "modsfire.com" in host:
            btn = soup.select_one('a.download-button[href^="/d/"], a.download-button[href^="http"]')
            if btn and btn.get("href"):
                return urljoin(current_url, str(btn["href"])), "modsfire"

        # 3. Paster.so URL extractor (mirrors extra_bypasses/paster.so.user.js)
        if "paster.so" in host:
            excluded = (
                "paster.so",
                "google.com",
                "cloudflareinsights.com",
                "wikipedia.com",
                "w3.org",
                "hcaptcha.com",
                "gstatic.com",
                "nextjs",
                "schema.org",
            )
            found = []
            for m in re.finditer(r"https?://[^\s\"'<>\\]+", html):
                cand = m.group(0).rstrip(".,;)")
                if not any(ex in cand.lower() for ex in excluded) and not is_noise_or_ad_url(cand):
                    if cand not in found:
                        found.append(cand)
            if len(found) == 1:
                return found[0], "paster.so"

        # 4. Adf.ly ysmm decoder
        ysmm_match = re.search(r"var\s+ysmm\s*=\s*['\"]([^'\"]+)['\"]", html)
        if ysmm_match:
            dec = _decode_adfly_ysmm(ysmm_match.group(1))
            if dec:
                return dec, "adfly-ysmm"

        # 5. ouo.io / ouo.press two-step form solver
        if host in {"ouo.io", "ouo.press"}:
            ouo_res = await self._solve_ouo(client, current_url, soup)
            if ouo_res:
                return ouo_res, "ouo-form"

        # 6. AdLinkFly / Indian Shortener AJAX form#go-link solver
        go_form = soup.select_one("form#go-link") or soup.find(
            "form", action=re.compile(r"/links/go\b", re.IGNORECASE)
        )
        if go_form:
            adlink_res = await self._solve_adlinkfly(client, current_url, go_form)
            if adlink_res:
                return adlink_res, "adlinkfly-ajax"

        # 7. psa.wf / auto-redirect form with single destination
        if "psa.wf" in host:
            form = soup.find("form")
            if form and form.get("action"):
                act = urljoin(current_url, str(form["action"]))
                if act != current_url:
                    return act, "psa-form"

        # 8. HTML <meta http-equiv="refresh">
        for meta in soup.find_all("meta"):
            http_equiv = str(meta.get("http-equiv", "")).lower()
            if http_equiv == "refresh":
                content = str(meta.get("content", ""))
                m = META_REFRESH_RE.match(content)
                if m:
                    target = urljoin(current_url, m.group(1).strip())
                    if target != current_url and not is_noise_or_ad_url(target):
                        return target, "meta-refresh"

        # 9. Inline JS redirects (window.location = ..., atob(...), click_url = ...)
        for rx in JS_REDIRECT_PATTERNS:
            m = rx.search(html)
            if m:
                raw_val = m.group(1).strip()
                if raw_val.startswith(("http://", "https://")):
                    if raw_val != current_url and not is_noise_or_ad_url(raw_val):
                        return raw_val, "js-redirect"
                else:
                    dec = _try_decode_base64_url(raw_val)
                    if dec and dec != current_url and not is_noise_or_ad_url(dec):
                        return dec, "js-base64"

        # 10. Direct anchor buttons on known shortener pages (a.get-link, #btn-main, etc.)
        if self.registry.is_known_shortlink(current_url):
            for sel in (
                "a.get-link[href]",
                "a#btn-main[href]",
                "a#gotolink[href]",
                'a[href*="redirection0.php"]',
            ):
                el = soup.select_one(sel)
                if el:
                    href = str(el.get("href", "")).strip()
                    if (
                        href.startswith(("http://", "https://"))
                        and "javascript:" not in href
                        and href != current_url
                        and not is_noise_or_ad_url(href)
                    ):
                        return href, "dom-link"

            # Check embedded base64 destination token (e.g. tpi.li, srnky.com, oii.la)
            for b64_match in BASE64_HTTP_RE.finditer(html):
                dec = _try_decode_base64_url(b64_match.group(1))
                if dec and host not in dec.lower() and not is_noise_or_ad_url(dec):
                    return dec, "html-base64"

        return None

    async def _solve_adlinkfly(
        self,
        client: httpx.AsyncClient,
        page_url: str,
        form_tag,
    ) -> Optional[str]:
        """Submit AdLinkFly's form#go-link via XHR POST (with timed retry if server enforces countdown)."""
        action = urljoin(page_url, str(form_tag.get("action") or "/links/go"))
        payload: dict[str, str] = {}
        for inp in form_tag.find_all("input"):
            name = inp.get("name")
            if name:
                payload[str(name)] = str(inp.get("value", ""))

        parsed = urlparse(page_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        ajax_headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Origin": origin,
            "Referer": page_url,
        }

        # Try immediate submission first; if server enforces a short timer, wait 5s and retry once
        for wait_sec in (0.6, 5.0):
            await asyncio.sleep(wait_sec)
            try:
                resp = await client.post(action, data=payload, headers=ajax_headers)
                if resp.status_code in {301, 302, 303, 307, 308} and resp.headers.get("location"):
                    return urljoin(page_url, resp.headers["location"])
                data = resp.json()
                if isinstance(data, dict):
                    status = str(data.get("status", "")).lower()
                    dest = _extract_url_from_json(data, exclude_host=parsed.hostname or "")
                    if dest and status != "error":
                        return dest
                    if dest and wait_sec > 1.0:
                        return dest
            except Exception:
                continue
        return None

    async def _solve_ouo(
        self,
        client: httpx.AsyncClient,
        page_url: str,
        soup: BeautifulSoup,
    ) -> Optional[str]:
        """Solve ouo.io / ouo.press form steps."""
        current_soup = soup
        current_url = page_url
        for _ in range(2):
            form = current_soup.find("form")
            if not form or not form.get("action"):
                break
            action = urljoin(current_url, str(form["action"]))
            data = {
                str(inp["name"]): str(inp.get("value", ""))
                for inp in form.find_all("input")
                if inp.get("name")
            }
            if "x-token" not in data:
                data["x-token"] = ""
            await asyncio.sleep(1.2)
            try:
                resp = await client.post(
                    action,
                    data=data,
                    headers={
                        "Referer": current_url,
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                )
                if resp.status_code in {301, 302, 303, 307, 308} and resp.headers.get("location"):
                    loc = urljoin(action, resp.headers["location"])
                    if "ouo." not in (urlparse(loc).hostname or "").lower():
                        return loc
                    current_url = loc
                    r2 = await client.get(current_url)
                    current_soup = BeautifulSoup(r2.text, "html.parser")
                else:
                    current_url = action
                    current_soup = BeautifulSoup(resp.text, "html.parser")
            except Exception:
                break
        return None
