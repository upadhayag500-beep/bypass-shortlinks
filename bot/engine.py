"""Hybrid Shortlink Bypass Engine (Cache + Tier 1 HTTP + Tier 2 Headless Userscripts)."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Dict, List, Optional

from bot.browser_bypasser import BrowserBypasser
from bot.config import BotConfig
from bot.domains import get_registry, is_safe_public_url
from bot.http_bypasser import HTTPBypasser

ProgressCallback = Optional[Callable[[str], Awaitable[None]]]


@dataclass
class BypassResult:
    original_url: str
    final_url: str
    success: bool
    method: str
    elapsed_sec: float
    hops: List[str] = field(default_factory=list)
    cached: bool = False
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "original_url": self.original_url,
            "final_url": self.final_url,
            "success": self.success,
            "method": self.method,
            "elapsed_sec": round(self.elapsed_sec, 3),
            "hops": self.hops,
            "cached": self.cached,
            "error": self.error,
        }


class TTLCache:
    """Bounded in-memory LRU cache with TTL expiration."""

    def __init__(self, max_size: int = 2000, ttl_seconds: int = 3600) -> None:
        self.max_size = max_size
        self.ttl_seconds = ttl_seconds
        self._store: OrderedDict[str, tuple[float, BypassResult]] = OrderedDict()

    def get(self, key: str) -> Optional[BypassResult]:
        if self.ttl_seconds <= 0 or key not in self._store:
            return None
        expires_at, val = self._store[key]
        if time.monotonic() > expires_at:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return val

    def set(self, key: str, value: BypassResult) -> None:
        if self.ttl_seconds <= 0:
            return
        self._store[key] = (time.monotonic() + self.ttl_seconds, value)
        self._store.move_to_end(key)
        while len(self._store) > self.max_size:
            self._store.popitem(last=False)

    def clear(self) -> int:
        count = len(self._store)
        self._store.clear()
        return count

    def __len__(self) -> int:
        return len(self._store)


class BypassEngine:
    """Coordinates caching, Tier-1 HTTP solving, and Tier-2 Playwright Userscript solving."""

    def __init__(self, config: BotConfig, allow_local: bool = False) -> None:
        self.config = config
        self.allow_local = allow_local
        self.registry = get_registry()
        self.cache = TTLCache(
            max_size=config.cache_max_size,
            ttl_seconds=config.cache_ttl_seconds,
        )
        self.http_bypasser = HTTPBypasser(
            timeout=config.http_timeout,
            allow_local=allow_local,
        )
        self.browser_bypasser = BrowserBypasser(
            concurrency=config.browser_concurrency,
            timeout=config.bypass_timeout,
            repo_root=config.repo_root,
            allow_local=allow_local,
        )
        self.started_at = time.time()
        self._inflight: Dict[str, asyncio.Future[BypassResult]] = {}
        self.stats = {
            "total_requests": 0,
            "successful": 0,
            "failed": 0,
            "cache_hits": 0,
            "inflight_coalesced": 0,
            "http_solves": 0,
            "browser_solves": 0,
        }

    async def bypass_url(
        self,
        url: str,
        use_cache: bool = True,
        on_progress: ProgressCallback = None,
    ) -> BypassResult:
        clean_url = url.strip()
        self.stats["total_requests"] += 1
        t0 = time.perf_counter()

        if not is_safe_public_url(clean_url, allow_local=self.allow_local):
            self.stats["failed"] += 1
            return BypassResult(
                original_url=clean_url,
                final_url=clean_url,
                success=False,
                method="rejected",
                elapsed_sec=time.perf_counter() - t0,
                error="Invalid or private/internal URL is not allowed.",
            )

        if use_cache:
            cached_hit = self.cache.get(clean_url)
            if cached_hit is not None:
                self.stats["cache_hits"] += 1
                self.stats["successful"] += 1
                return BypassResult(
                    original_url=clean_url,
                    final_url=cached_hit.final_url,
                    success=True,
                    method=f"{cached_hit.method} (cached)",
                    elapsed_sec=time.perf_counter() - t0,
                    hops=list(cached_hit.hops),
                    cached=True,
                )

            # In-flight stampede deduplication: if same URL is already being solved right now, share the result!
            existing_fut = self._inflight.get(clean_url)
            if existing_fut is not None and not existing_fut.done():
                self.stats["inflight_coalesced"] += 1
                shared = await asyncio.shield(existing_fut)
                if shared.success:
                    self.stats["successful"] += 1
                else:
                    self.stats["failed"] += 1
                return BypassResult(
                    original_url=clean_url,
                    final_url=shared.final_url,
                    success=shared.success,
                    method=f"{shared.method} (shared)",
                    elapsed_sec=time.perf_counter() - t0,
                    hops=list(shared.hops),
                    cached=True,
                    error=shared.error,
                )

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[BypassResult] = loop.create_future()
        if use_cache:
            self._inflight[clean_url] = fut

        try:
            res = await self._solve_url_core(clean_url, t0, use_cache=use_cache, on_progress=on_progress)
            if not fut.done():
                fut.set_result(res)
            return res
        except Exception as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            if self._inflight.get(clean_url) is fut:
                self._inflight.pop(clean_url, None)

    async def _solve_url_core(
        self,
        clean_url: str,
        t0: float,
        use_cache: bool = True,
        on_progress: ProgressCallback = None,
    ) -> BypassResult:
        current_url = clean_url
        all_hops: List[str] = []
        methods_used: List[str] = []
        last_error: Optional[str] = None

        # Unroll multi-shortener chains (up to 4 chained shorteners)
        for chain_idx in range(4):
            progressed = False

            # Tier 1: HTTP Engine
            if self.config.engine_mode in {"hybrid", "http"}:
                if on_progress and chain_idx == 0:
                    await on_progress("⚡ Checking fast HTTP / API bypass...")
                http_res = await self.http_bypasser.bypass(current_url)
                for h in http_res.hops:
                    if h not in all_hops:
                        all_hops.append(h)
                if http_res.changed and http_res.resolved_url != current_url:
                    current_url = http_res.resolved_url
                    methods_used.append(http_res.method)
                    progressed = True
                    if not self.registry.is_known_shortlink(current_url):
                        break
                elif http_res.error:
                    last_error = http_res.error

            # Tier 2: Headless Browser + Repo Userscripts
            still_shortlink = (current_url == clean_url) or self.registry.is_known_shortlink(current_url)
            if still_shortlink and self.config.engine_mode in {"hybrid", "browser"}:
                if on_progress:
                    await on_progress("🌐 Running Headless Browser + Userscript bypass (skipping timers)...")
                br_res = await self.browser_bypasser.bypass(current_url)
                for h in br_res.hops:
                    if h not in all_hops:
                        all_hops.append(h)
                if br_res.changed and br_res.resolved_url != current_url:
                    current_url = br_res.resolved_url
                    methods_used.append(br_res.method)
                    progressed = True
                    last_error = None
                    if not self.registry.is_known_shortlink(current_url):
                        break
                elif br_res.error:
                    last_error = br_res.error

            if not progressed:
                break

        elapsed = time.perf_counter() - t0
        succeeded = (current_url != clean_url) and not self.registry.is_known_shortlink(current_url)
        # Also mark success if URL changed to a direct file/download URL even on same filehost
        if not succeeded and current_url != clean_url and last_error is None:
            succeeded = True

        method_str = " -> ".join(dict.fromkeys(methods_used)) if methods_used else "unchanged"

        if succeeded:
            self.stats["successful"] += 1
            if "browser+userscript" in methods_used:
                self.stats["browser_solves"] += 1
            else:
                self.stats["http_solves"] += 1
            result = BypassResult(
                original_url=clean_url,
                final_url=current_url,
                success=True,
                method=method_str,
                elapsed_sec=elapsed,
                hops=all_hops,
            )
            if use_cache:
                self.cache.set(clean_url, result)
            return result

        self.stats["failed"] += 1
        if not last_error:
            if not self.registry.is_known_shortlink(clean_url):
                last_error = "Link already appears to be a direct URL (no redirect detected)."
            else:
                last_error = "Could not bypass this link automatically (may require manual captcha or browser mode)."

        return BypassResult(
            original_url=clean_url,
            final_url=current_url,
            success=False,
            method=method_str,
            elapsed_sec=elapsed,
            hops=all_hops,
            error=last_error,
        )

    def get_health_summary(self) -> Dict[str, object]:
        uptime_sec = int(time.time() - self.started_at)
        return {
            "status": "ok",
            "engine_mode": self.config.engine_mode,
            "supported_rules": self.registry.total_rules_count,
            "userscript_modules_loaded": self.browser_bypasser.loaded_scripts_count,
            "browser_available": self.browser_bypasser.is_available,
            "cache_entries": len(self.cache),
            "uptime_seconds": uptime_sec,
            "stats": dict(self.stats),
        }

    async def close(self) -> None:
        await self.browser_bypasser.close()
