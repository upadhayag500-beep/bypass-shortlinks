"""Domain registry, URL extraction, shortener detection, and SSRF protection."""

from __future__ import annotations

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Sequence
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent

# Common global & Indian Telegram shorteners in addition to supported_sites.txt
COMMON_SHORTENER_DOMAINS = {
    "bit.ly",
    "bitly.com",
    "j.mp",
    "tinyurl.com",
    "t.co",
    "cutt.ly",
    "rb.gy",
    "is.gd",
    "v.gd",
    "shorturl.at",
    "rebrand.ly",
    "ow.ly",
    "tiny.cc",
    "s.id",
    "t.ly",
    "bl.ink",
    "buff.ly",
    "soo.gd",
    "adf.ly",
    "ay.gy",
    "bc.vc",
    "adfoc.us",
    "ouo.io",
    "ouo.press",
    "exe.io",
    "exe.app",
    "fc.lc",
    "clk.sh",
    "clk.wiki",
    "clk.kim",
    "clk.asia",
    "shrtco.de",
    "surl.li",
    "surl.gd",
    "u.to",
    "clck.ru",
    "shorte.st",
    "gestyy.com",
    "festyy.com",
    "destyy.com",
    "corneey.com",
    "ceesty.com",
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
    "bstlar.com",
    "paster.so",
    "psa.wf",
    "acortalink.me",
    # Popular Indian Shortlink Networks (Telegram Movie / Course / Mod channels)
    "gplinks.co",
    "gplinks.in",
    "gplinks.io",
    "api.gplinks.com",
    "shrinkme.io",
    "shrinkme.us",
    "shrinkme.site",
    "shrinkme.cc",
    "shrinkme.vip",
    "shrinkme.dev",
    "shrinkme.ink",
    "shrinkme.click",
    "shrinke.me",
    "shrinkearn.com",
    "shrinkforearn.in",
    "droplink.co",
    "lksfy.in",
    "lksfy.com",
    "linkshortify.in",
    "linkshortify.com",
    "vplink.in",
    "rocklinks.in",
    "rocklinks.net",
    "jrlinks.in",
    "softurl.in",
    "4hi.in",
    "indianshortner.com",
    "indianshortner.in",
    "tnshort.net",
    "go.tnshort.net",
    "arolinks.com",
    "modijiurl.com",
    "urlshortx.com",
    "nanolinks.in",
    "atglinks.com",
    "earn4link.in",
    "shareus.io",
    "shareus.in",
    "omnifly.in.net",
    "mdiskshortner.link",
    "ez4short.com",
    "ez4short.io",
    "zshort.io",
    "btcut.io",
    "linkslice.io",
    "upshrink.com",
    "udlinks.com",
    "seturl.in",
    "go.seturl.in",
    "beinglink.in",
    "go.moonlinks.in",
    "techmint.in",
    "srnky.com",
    "tpi.li",
    "oii.la",
    "tii.la",
    "oei.la",
    "iir.la",
    "tvi.la",
    "lnbz.la",
}

# Well-known final destinations that should NOT be treated as shortlinks to unwrap further
FINAL_DESTINATION_DOMAINS = {
    "youtube.com",
    "youtu.be",
    "drive.google.com",
    "docs.google.com",
    "mega.nz",
    "mega.co.nz",
    "telegram.me",
    "telegram.org",
    "t.me",
    "github.com",
    "gitlab.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "reddit.com",
    "wikipedia.org",
    "netflix.com",
    "spotify.com",
    "discord.com",
    "discord.gg",
    "terabox.com",
    "1024terabox.com",
    "teraboxapp.com",
    "pixeldrain.com",
}

# Ad / Popunder / Analytics / Captcha noise domains to reject as "final destination"
NOISE_OR_AD_DOMAINS = (
    "googlesyndication.com",
    "doubleclick.net",
    "google-analytics.com",
    "googletagmanager.com",
    "adservice.google.",
    "challenges.cloudflare.com",
    "cloudflareinsights.com",
    "hcaptcha.com",
    "recaptcha.net",
    "google.com/recaptcha",
    "popads.net",
    "popcash.net",
    "propellerads.com",
    "adsterra.com",
    "onclickalgo.com",
    "trafficjunky.net",
    "exoclick.com",
    "hilltopads.net",
    "a-ads.com",
    "yandex.ru/watch",
    "facebook.com/tr",
    "connect.facebook.net",
)

URL_REGEX = re.compile(
    r"https?://[^\s<>\"'`\x00-\x1f]+",
    re.IGNORECASE,
)

TRAILING_PUNCT = ".,;:!?)]}>\"'*_~"


class DomainRegistry:
    """Compiled registry of all 400+ shortener & filehost patterns from this repo."""

    def __init__(self, repo_root: Path = REPO_ROOT) -> None:
        self.repo_root = repo_root
        self.exact_domains: set[str] = set(COMMON_SHORTENER_DOMAINS)
        self.regex_patterns: list[re.Pattern[str]] = []
        self._load_supported_sites()
        self._load_extra_bypasses()

    def _load_supported_sites(self) -> None:
        sites_file = self.repo_root / "supported_sites.txt"
        if not sites_file.exists():
            return

        for raw_line in sites_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if any(ch in line for ch in ("|", "(", ")", "[", "]", "*", "\\", "+")):
                try:
                    self.regex_patterns.append(re.compile(line, re.IGNORECASE))
                except re.error:
                    pass
            else:
                self.exact_domains.add(line.lower().lstrip("."))

    def _load_extra_bypasses(self) -> None:
        extra_dir = self.repo_root / "extra_bypasses"
        if not extra_dir.exists():
            return

        for js_file in sorted(extra_dir.glob("*.js")):
            for raw_line in js_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if line == "// ==/UserScript==":
                    break
                if line.startswith("// @include"):
                    rule = line[len("// @include") :].strip()
                    if rule.startswith("/") and rule.endswith("/") and len(rule) > 2:
                        try:
                            self.regex_patterns.append(re.compile(rule[1:-1], re.IGNORECASE))
                        except re.error:
                            pass
                elif line.startswith("// @match"):
                    rule = line[len("// @match") :].strip()
                    m = re.match(r"^(?:\*|https?)://(?:\*\.)?([^/]+)/", rule)
                    if m and m.group(1) != "*":
                        self.exact_domains.add(m.group(1).lower())

    @property
    def total_rules_count(self) -> int:
        return len(self.exact_domains) + len(self.regex_patterns)

    @lru_cache(maxsize=4096)
    def is_known_shortlink_host(self, host: str) -> bool:
        clean_host = (host or "").lower().strip().rstrip(".")
        if clean_host.startswith("www."):
            clean_host = clean_host[4:]
        if not clean_host:
            return False

        # Never classify known final destinations as shorteners
        for fin in FINAL_DESTINATION_DOMAINS:
            if clean_host == fin or clean_host.endswith("." + fin):
                return False

        if clean_host in self.exact_domains:
            return True

        parts = clean_host.split(".")
        for i in range(1, len(parts) - 1):
            parent = ".".join(parts[i:])
            if parent in self.exact_domains:
                return True

        for rx in self.regex_patterns:
            if rx.search(clean_host):
                return True

        return False

    def is_known_shortlink(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return False
            # Special redirect shim paths on major domains
            host = parsed.hostname.lower().removeprefix("www.")
            if host.startswith("google.") and parsed.path == "/url":
                return True
            if host in {"facebook.com", "l.facebook.com", "lm.facebook.com"} and "/l.php" in parsed.path:
                return True
            if host == "youtube.com" and parsed.path == "/redirect":
                return True
            for rx in self.regex_patterns:
                if rx.search(url):
                    return True
            return self.is_known_shortlink_host(host)
        except Exception:
            return False


_DEFAULT_REGISTRY: DomainRegistry | None = None


def get_registry() -> DomainRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = DomainRegistry()
    return _DEFAULT_REGISTRY


def is_noise_or_ad_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return True
    low = url.lower()
    if any(noise in low for noise in NOISE_OR_AD_DOMAINS):
        return True
    if low.endswith((".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".woff", ".woff2", ".ico")):
        return True
    return False


def is_safe_public_url(url: str, allow_local: bool = False) -> bool:
    """Validate scheme and prevent SSRF to loopback/private/link-local addresses."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return False
        if allow_local:
            return True
        if host in {"localhost", "0.0.0.0", "broadcasthost"} or host.endswith((".local", ".internal")):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            ):
                return False
        except ValueError:
            # Hostname (not an IP literal)
            if "." not in host:
                return False
        return True
    except Exception:
        return False


def clean_extracted_url(raw_url: str) -> str:
    url = raw_url.strip()
    # Balance parentheses (e.g. Wikipedia links vs Markdown [text](https://...))
    while url and url[-1] in TRAILING_PUNCT:
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break
        url = url[:-1]
    return url


def extract_urls(
    text: str | None,
    extra_entity_urls: Sequence[str] | None = None,
    bot_username: str | None = None,
) -> List[str]:
    """Extract unique HTTP(S) URLs preserving appearance order."""
    seen: set[str] = set()
    results: List[str] = []

    def _add(candidate: str) -> None:
        cleaned = clean_extracted_url(candidate)
        if not cleaned.startswith(("http://", "https://")):
            return
        try:
            parsed = urlparse(cleaned)
            if not parsed.hostname:
                return
            # Ignore link to the bot itself if present
            if bot_username and parsed.hostname.lower() in {"t.me", "telegram.me"}:
                if parsed.path.strip("/").lower() == bot_username.lower().lstrip("@"):
                    return
        except Exception:
            return
        if cleaned not in seen:
            seen.add(cleaned)
            results.append(cleaned)

    if text:
        for match in URL_REGEX.finditer(text):
            _add(match.group(0))

    if extra_entity_urls:
        for u in extra_entity_urls:
            if u:
                _add(u)

    return results
