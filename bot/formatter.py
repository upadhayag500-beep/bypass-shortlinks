"""Telegram HTML message formatting, smart post link replacement, and rate limiting."""

from __future__ import annotations

import html
import time
from collections import defaultdict, deque
from typing import Deque, Dict, List, Optional, Tuple

from bot.engine import BypassResult


class RateLimiter:
    """Per-user sliding-window rate limiter (60-second window)."""

    def __init__(self, max_per_minute: int = 12) -> None:
        self.max_per_minute = max(1, max_per_minute)
        self._hits: Dict[int, Deque[float]] = defaultdict(deque)

    def check(self, user_id: int) -> Tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        window_start = now - 60.0
        q = self._hits[user_id]
        while q and q[0] < window_start:
            q.popleft()
        if len(q) >= self.max_per_minute:
            retry_after = max(1, int(60.0 - (now - q[0])) + 1)
            return False, retry_after
        q.append(now)
        return True, 0


def format_single_result(result: BypassResult) -> str:
    orig_esc = html.escape(result.original_url)
    final_esc = html.escape(result.final_url)

    if result.success:
        hops_note = f" • {len(result.hops)} hop(s)" if len(result.hops) > 1 else ""
        return (
            "✅ <b>Link Bypassed!</b>\n\n"
            f"🔗 <b>Shortlink:</b>\n<code>{orig_esc}</code>\n\n"
            f"🎯 <b>Bypassed Link:</b>\n{final_esc}\n\n"
            f"⚡ <i>{result.elapsed_sec:.2f}s • {html.escape(result.method)}{hops_note}</i>"
        )

    err_esc = html.escape(result.error or "Unable to bypass this link.")
    partial = ""
    if result.final_url != result.original_url:
        partial = f"\n↪️ <b>Last Reached URL:</b>\n{final_esc}\n"

    return (
        "⚠️ <b>Bypass Incomplete</b>\n\n"
        f"🔗 <b>Link:</b>\n<code>{orig_esc}</code>\n"
        f"{partial}\n"
        f"ℹ️ <i>{err_esc}</i>"
    )


def _has_surrounding_post_text(original_text: str, urls: List[str]) -> bool:
    rem = original_text or ""
    for cmd in ("/bypass", "/b"):
        if rem.lower().startswith(cmd):
            rem = rem[len(cmd) :]
    for u in urls:
        rem = rem.replace(u, "")
    cleaned = "".join(ch for ch in rem if ch.isalnum())
    return len(cleaned) >= 6


def format_multi_results(
    results: List[BypassResult],
    original_text: Optional[str] = None,
    truncated_count: int = 0,
) -> str:
    if len(results) == 1 and not truncated_count:
        if not original_text or not _has_surrounding_post_text(original_text, [results[0].original_url]):
            return format_single_result(results[0])

    ok_count = sum(1 for r in results if r.success)
    total_time = sum(r.elapsed_sec for r in results)

    lines: List[str] = [
        f"✅ <b>Bypass Results ({ok_count}/{len(results)} solved in {total_time:.2f}s)</b>\n"
    ]

    # If user forwarded a formatted post (e.g. 480p / 720p / 1080p labels), rebuild it cleanly!
    urls = [r.original_url for r in results]
    if original_text and ok_count > 0 and _has_surrounding_post_text(original_text, urls):
        rebuilt = original_text
        # Strip leading /bypass or /b command if present
        for prefix in ("/bypass ", "/b "):
            if rebuilt.lower().startswith(prefix):
                rebuilt = rebuilt[len(prefix) :].lstrip()
        rebuilt_esc = html.escape(rebuilt)
        for r in results:
            if r.success:
                rebuilt_esc = rebuilt_esc.replace(
                    html.escape(r.original_url),
                    f"<b>{html.escape(r.final_url)}</b>",
                )
        if len(rebuilt_esc) <= 2200:
            lines.append("📋 <b>Replaced Post:</b>")
            lines.append(rebuilt_esc)
            lines.append("\n─────────────────")

    for idx, r in enumerate(results, start=1):
        orig_esc = html.escape(r.original_url)
        final_esc = html.escape(r.final_url)
        if r.success:
            lines.append(
                f"<b>{idx}.</b> ✅ {final_esc}\n"
                f"   └ <code>{orig_esc}</code> <i>({r.elapsed_sec:.1f}s • {html.escape(r.method)})</i>"
            )
        else:
            err_esc = html.escape(r.error or "Failed")
            lines.append(
                f"<b>{idx}.</b> ⚠️ <code>{orig_esc}</code>\n"
                f"   └ <i>{err_esc}</i>"
            )

    if truncated_count > 0:
        lines.append(
            f"\nℹ️ <i>Skipped {truncated_count} extra link(s) (limit per message reached).</i>"
        )

    out = "\n".join(lines)
    # Respect Telegram's 4096 char limit
    if len(out) > 4000:
        out = out[:3980] + "\n\n<i>...output truncated</i>"
    return out
