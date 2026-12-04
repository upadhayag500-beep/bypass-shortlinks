"""Live VPS Disk Storage, RAM, CPU, and Video Hot-Cache telemetry (publicly viewable)."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict


def _progress_bar(percent: float, width: int = 12) -> str:
    pct = max(0.0, min(100.0, percent))
    filled = int(round((pct / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


def _read_linux_ram_bytes() -> tuple[int, int, int]:
    """Read (total_bytes, used_bytes, available_bytes) from /proc/meminfo."""
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return 0, 0, 0
    vals: Dict[str, int] = {}
    for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            key = parts[0].rstrip(":")
            try:
                vals[key] = int(parts[1]) * 1024  # kB -> bytes
            except ValueError:
                pass
    total = vals.get("MemTotal", 0)
    avail = vals.get("MemAvailable", vals.get("MemFree", 0))
    used = max(0, total - avail)
    return total, used, avail


def _measure_dir_usage(directory: Path) -> tuple[int, int]:
    """Return (total_bytes, files_count) inside directory."""
    if not directory.exists():
        return 0, 0
    total_bytes = 0
    files_count = 0
    for p in directory.rglob("*"):
        if p.is_file() and not p.name.endswith(".part"):
            try:
                total_bytes += p.stat().st_size
                files_count += 1
            except OSError:
                pass
    return total_bytes, files_count


def collect_vps_stats(
    video_cache_dir: Path,
    max_video_cache_gb: float,
    started_at: float,
) -> Dict[str, Any]:
    target_path = video_cache_dir if video_cache_dir.exists() else Path("/")
    disk = shutil.disk_usage(str(target_path))
    disk_total_gb = disk.total / (1024**3)
    disk_used_gb = disk.used / (1024**3)
    disk_free_gb = disk.free / (1024**3)
    disk_pct = (disk.used / disk.total * 100.0) if disk.total > 0 else 0.0

    cache_bytes, cache_files = _measure_dir_usage(video_cache_dir)
    cache_used_gb = cache_bytes / (1024**3)
    cache_pct = (cache_used_gb / max_video_cache_gb * 100.0) if max_video_cache_gb > 0 else 0.0

    ram_total, ram_used, ram_avail = _read_linux_ram_bytes()
    ram_total_gb = ram_total / (1024**3)
    ram_used_gb = ram_used / (1024**3)
    ram_avail_gb = ram_avail / (1024**3)
    ram_pct = (ram_used / ram_total * 100.0) if ram_total > 0 else 0.0

    cpu_cores = os.cpu_count() or 1
    try:
        l1, l5, l15 = os.getloadavg()
    except OSError:
        l1, l5, l15 = 0.0, 0.0, 0.0
    cpu_pct = min(100.0, (l1 / cpu_cores) * 100.0) if cpu_cores > 0 else 0.0

    uptime_sec = max(0, int(time.time() - started_at))

    return {
        "disk": {
            "total_gb": round(disk_total_gb, 2),
            "used_gb": round(disk_used_gb, 2),
            "free_gb": round(disk_free_gb, 2),
            "percent": round(disk_pct, 1),
            "bar": _progress_bar(disk_pct),
        },
        "video_cache": {
            "used_gb": round(cache_used_gb, 3),
            "limit_gb": round(max_video_cache_gb, 2),
            "files_count": cache_files,
            "percent": round(cache_pct, 1),
            "bar": _progress_bar(cache_pct),
        },
        "ram": {
            "total_gb": round(ram_total_gb, 2),
            "used_gb": round(ram_used_gb, 2),
            "free_gb": round(ram_avail_gb, 2),
            "percent": round(ram_pct, 1),
            "bar": _progress_bar(ram_pct),
        },
        "cpu": {
            "cores": cpu_cores,
            "load_1m": round(l1, 2),
            "load_5m": round(l5, 2),
            "load_15m": round(l15, 2),
            "percent_est": round(cpu_pct, 1),
            "bar": _progress_bar(cpu_pct),
        },
        "uptime_seconds": uptime_sec,
    }


def format_vps_stats_telegram(stats: Dict[str, Any]) -> str:
    d = stats["disk"]
    c = stats["video_cache"]
    r = stats["ram"]
    cpu = stats["cpu"]
    up = int(stats["uptime_seconds"])
    hrs, rem = divmod(up, 3600)
    mins, secs = divmod(rem, 60)

    return (
        "🖥️ <b>Live VPS Storage &amp; Server Health</b>\n\n"
        f"💾 <b>VPS SSD Storage:</b>\n"
        f"<code>[{d['bar']}] {d['percent']}%</code>\n"
        f"• Used: <b>{d['used_gb']} GB</b> / <b>{d['total_gb']} GB</b> "
        f"(🟢 <b>{d['free_gb']} GB Free</b>)\n\n"
        f"🎬 <b>Video Hot-Cache (Auto-Clean):</b>\n"
        f"<code>[{c['bar']}] {c['percent']}%</code>\n"
        f"• Cached: <b>{c['used_gb']} GB</b> / <b>{c['limit_gb']} GB</b> "
        f"(<code>{c['files_count']}</code> files)\n\n"
        f"🧠 <b>RAM Memory:</b>\n"
        f"<code>[{r['bar']}] {r['percent']}%</code>\n"
        f"• Used: <b>{r['used_gb']} GB</b> / <b>{r['total_gb']} GB</b> "
        f"(Free: <b>{r['free_gb']} GB</b>)\n\n"
        f"⚙️ <b>CPU ({cpu['cores']} vCPU Cores):</b>\n"
        f"<code>[{cpu['bar']}] ~{cpu['percent_est']}%</code> "
        f"(Load: <code>{cpu['load_1m']} / {cpu['load_5m']} / {cpu['load_15m']}</code>)\n\n"
        f"⏱️ <b>Server Uptime:</b> <code>{hrs}h {mins}m {secs}s</code>"
    )
