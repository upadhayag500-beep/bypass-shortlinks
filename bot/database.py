"""Persistent SQLite (WAL) database for VIP subscriptions, QR payments, Video IDs, and DMCA."""

from __future__ import annotations

import datetime
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _today_ist() -> str:
    """Return current date string in IST (UTC+5:30) for daily quota resets."""
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    return datetime.datetime.now(ist).strftime("%Y-%m-%d")


@dataclass
class UserProfile:
    user_id: int
    username: str
    first_name: str
    vip_until: int
    usage_date: str
    daily_bypass_used: int
    daily_video_used: int
    total_bypasses: int
    total_videos: int
    is_banned: bool

    @property
    def is_vip(self) -> bool:
        return self.vip_until > int(time.time())

    @property
    def vip_days_remaining(self) -> float:
        rem = self.vip_until - int(time.time())
        return max(0.0, rem / 86400.0)


@dataclass
class VideoRecord:
    video_id: str
    uploader_id: int
    file_id: str
    file_unique_id: str
    storage_chat_id: Optional[int]
    storage_message_id: Optional[int]
    file_name: str
    mime_type: str
    file_size: int
    duration_sec: int
    status: str  # "active" | "dmca_removed"
    dmca_reason: str
    views_count: int
    created_at: int
    expires_at: int

    @property
    def is_expired(self) -> bool:
        return self.expires_at > 0 and int(time.time()) > self.expires_at

    @property
    def is_accessible(self) -> bool:
        return self.status == "active" and not self.is_expired

    def to_public_dict(self) -> Dict[str, Any]:
        """Public metadata safe for anyone checking `/check <VID>` or `/api/video/<VID>`."""
        effective_status = (
            "dmca_removed"
            if self.status == "dmca_removed"
            else ("expired" if self.is_expired else "active")
        )
        return {
            "video_id": self.video_id,
            "file_name": self.file_name,
            "mime_type": self.mime_type,
            "file_size_bytes": self.file_size,
            "file_size_mb": round(self.file_size / (1024 * 1024), 2),
            "duration_sec": self.duration_sec,
            "status": effective_status,
            "dmca_reason": self.dmca_reason if self.status == "dmca_removed" else None,
            "views_count": self.views_count,
            "created_at": self.created_at,
            "expires_at": self.expires_at if self.expires_at > 0 else None,
        }


class BotDatabase:
    """Thread-safe SQLite database with atomic payment & quota transactions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,  # Explicit transaction control
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    first_name TEXT NOT NULL DEFAULT '',
                    vip_until INTEGER NOT NULL DEFAULT 0,
                    usage_date TEXT NOT NULL DEFAULT '',
                    daily_bypass_used INTEGER NOT NULL DEFAULT 0,
                    daily_video_used INTEGER NOT NULL DEFAULT 0,
                    total_bypasses INTEGER NOT NULL DEFAULT 0,
                    total_videos INTEGER NOT NULL DEFAULT 0,
                    is_banned INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS qr_orders (
                    order_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    qr_id TEXT UNIQUE,
                    amount_paise INTEGER NOT NULL,
                    duration_days INTEGER NOT NULL,
                    image_url TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    provider_payment_id TEXT UNIQUE,
                    chat_id INTEGER,
                    message_id INTEGER,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    paid_at INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_qr_orders_status ON qr_orders(status, expires_at);
                CREATE INDEX IF NOT EXISTS idx_qr_orders_qr_id ON qr_orders(qr_id);

                CREATE TABLE IF NOT EXISTS videos (
                    video_id TEXT PRIMARY KEY,
                    uploader_id INTEGER NOT NULL,
                    file_id TEXT NOT NULL,
                    file_unique_id TEXT NOT NULL DEFAULT '',
                    storage_chat_id INTEGER,
                    storage_message_id INTEGER,
                    file_name TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    file_size INTEGER NOT NULL DEFAULT 0,
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    dmca_reason TEXT NOT NULL DEFAULT '',
                    views_count INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS dmca_reports (
                    report_id TEXT PRIMARY KEY,
                    video_id TEXT NOT NULL,
                    reporter_id INTEGER,
                    reporter_contact TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at INTEGER NOT NULL,
                    resolved_at INTEGER
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ─── User & Quota Operations ─────────────────────────────────────────────

    def upsert_user(self, user_id: int, username: str = "", first_name: str = "") -> UserProfile:
        today = _today_ist()
        now = int(time.time())
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                if row is None:
                    self._conn.execute(
                        """
                        INSERT INTO users (user_id, username, first_name, usage_date, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (user_id, username or "", first_name or "", today, now),
                    )
                else:
                    if row["usage_date"] != today:
                        self._conn.execute(
                            """
                            UPDATE users
                            SET username = COALESCE(NULLIF(?, ''), username),
                                first_name = COALESCE(NULLIF(?, ''), first_name),
                                usage_date = ?,
                                daily_bypass_used = 0,
                                daily_video_used = 0
                            WHERE user_id = ?
                            """,
                            (username or "", first_name or "", today, user_id),
                        )
                    elif username or first_name:
                        self._conn.execute(
                            """
                            UPDATE users
                            SET username = COALESCE(NULLIF(?, ''), username),
                                first_name = COALESCE(NULLIF(?, ''), first_name)
                            WHERE user_id = ?
                            """,
                            (username or "", first_name or "", user_id),
                        )
                updated = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                return self._row_to_user(updated)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> UserProfile:
        return UserProfile(
            user_id=int(row["user_id"]),
            username=str(row["username"]),
            first_name=str(row["first_name"]),
            vip_until=int(row["vip_until"]),
            usage_date=str(row["usage_date"]),
            daily_bypass_used=int(row["daily_bypass_used"]),
            daily_video_used=int(row["daily_video_used"]),
            total_bypasses=int(row["total_bypasses"]),
            total_videos=int(row["total_videos"]),
            is_banned=bool(row["is_banned"]),
        )

    def check_and_consume_bypass_quota(
        self,
        user_id: int,
        count: int,
        free_limit: int,
        vip_limit: int,
        enforce: bool = True,
        is_admin: bool = False,
    ) -> Tuple[bool, UserProfile, int]:
        """Atomically check & consume daily shortlink bypass quota.
        Returns (allowed, profile, remaining_today).
        """
        profile = self.upsert_user(user_id)
        if profile.is_banned and not is_admin:
            return False, profile, 0

        limit = vip_limit if (profile.is_vip or is_admin) else free_limit
        if not enforce or is_admin:
            with self._lock:
                self._conn.execute(
                    """
                    UPDATE users
                    SET daily_bypass_used = daily_bypass_used + ?,
                        total_bypasses = total_bypasses + ?
                    WHERE user_id = ?
                    """,
                    (count, count, user_id),
                )
            profile = self.upsert_user(user_id)
            return True, profile, max(0, limit - profile.daily_bypass_used)

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                used = int(row["daily_bypass_used"])
                if used + count > limit:
                    self._conn.execute("COMMIT;")
                    return False, self._row_to_user(row), max(0, limit - used)

                self._conn.execute(
                    """
                    UPDATE users
                    SET daily_bypass_used = daily_bypass_used + ?,
                        total_bypasses = total_bypasses + ?
                    WHERE user_id = ?
                    """,
                    (count, count, user_id),
                )
                updated = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                prof = self._row_to_user(updated)
                return True, prof, max(0, limit - prof.daily_bypass_used)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def check_and_consume_video_quota(
        self,
        user_id: int,
        free_limit: int,
        vip_limit: int,
        enforce: bool = True,
        is_admin: bool = False,
    ) -> Tuple[bool, UserProfile, int]:
        """Atomically check & consume daily Video-to-Link quota."""
        profile = self.upsert_user(user_id)
        if profile.is_banned and not is_admin:
            return False, profile, 0

        limit = vip_limit if (profile.is_vip or is_admin) else free_limit
        if not enforce or is_admin:
            with self._lock:
                self._conn.execute(
                    """
                    UPDATE users
                    SET daily_video_used = daily_video_used + 1,
                        total_videos = total_videos + 1
                    WHERE user_id = ?
                    """,
                    (user_id,),
                )
            prof = self.upsert_user(user_id)
            return True, prof, max(0, limit - prof.daily_video_used)

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                used = int(row["daily_video_used"])
                if used + 1 > limit:
                    self._conn.execute("COMMIT;")
                    return False, self._row_to_user(row), max(0, limit - used)

                self._conn.execute(
                    """
                    UPDATE users
                    SET daily_video_used = daily_video_used + 1,
                        total_videos = total_videos + 1
                    WHERE user_id = ?
                    """,
                    (user_id,),
                )
                updated = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                prof = self._row_to_user(updated)
                return True, prof, max(0, limit - prof.daily_video_used)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def grant_vip_days(self, user_id: int, days: int) -> UserProfile:
        """Extend VIP membership by `days` (stacks cleanly if user is already VIP!)."""
        self.upsert_user(user_id)
        now = int(time.time())
        add_sec = max(1, days) * 86400
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT vip_until FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                base_ts = max(now, int(row["vip_until"])) if row else now
                new_until = base_ts + add_sec
                self._conn.execute(
                    "UPDATE users SET vip_until = ? WHERE user_id = ?",
                    (new_until, user_id),
                )
                updated = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                return self._row_to_user(updated)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def revoke_vip(self, user_id: int) -> None:
        self.upsert_user(user_id)
        with self._lock:
            self._conn.execute("UPDATE users SET vip_until = 0 WHERE user_id = ?", (user_id,))

    def set_ban(self, user_id: int, banned: bool) -> None:
        self.upsert_user(user_id)
        with self._lock:
            self._conn.execute(
                "UPDATE users SET is_banned = ? WHERE user_id = ?",
                (1 if banned else 0, user_id),
            )

    # ─── Dynamic QR Payment Ledger (Idempotent & Atomic) ─────────────────────

    def create_qr_order(
        self,
        user_id: int,
        qr_id: str,
        amount_paise: int,
        duration_days: int,
        expires_at: int,
        image_url: str = "",
        order_id: Optional[str] = None,
    ) -> str:
        self.upsert_user(user_id)
        oid = order_id or f"ORD-{secrets.token_hex(4).upper()}"
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO qr_orders (
                    order_id, user_id, qr_id, amount_paise, duration_days,
                    image_url, status, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (oid, user_id, qr_id, amount_paise, duration_days, image_url, now, expires_at),
            )
        return oid

    def attach_qr_message(self, order_id: str, chat_id: int, message_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE qr_orders SET chat_id = ?, message_id = ? WHERE order_id = ?",
                (chat_id, message_id, order_id),
            )

    def get_order_by_id(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM qr_orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_order_by_qr_id(self, qr_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM qr_orders WHERE qr_id = ?", (qr_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_pending_qr_orders(self) -> List[Dict[str, Any]]:
        now = int(time.time())
        with self._lock:
            # Mark old expired pending orders cleanly (grace window +120s in case payment settled right at expiry)
            self._conn.execute(
                "UPDATE qr_orders SET status = 'expired' WHERE status = 'pending' AND expires_at + 120 < ?",
                (now,),
            )
            rows = self._conn.execute(
                "SELECT * FROM qr_orders WHERE status = 'pending' ORDER BY created_at ASC LIMIT 100"
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_order_paid_and_grant_vip(
        self,
        qr_id: str,
        provider_payment_id: str,
    ) -> Tuple[bool, Optional[Dict[str, Any]], Optional[UserProfile]]:
        """Atomically mark a QR order paid and extend user's VIP subscription.
        Idempotent: returns `newly_credited=True` ONLY the very first time a payment is processed!
        """
        now = int(time.time())
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT * FROM qr_orders WHERE qr_id = ?", (qr_id,)
                ).fetchone()
                if row is None:
                    self._conn.execute("COMMIT;")
                    return False, None, None

                if row["status"] == "paid":
                    user_row = self._conn.execute(
                        "SELECT * FROM users WHERE user_id = ?", (int(row["user_id"]),)
                    ).fetchone()
                    self._conn.execute("COMMIT;")
                    return False, dict(row), (self._row_to_user(user_row) if user_row else None)

                # Guard against duplicate provider_payment_id
                dup = self._conn.execute(
                    "SELECT order_id FROM qr_orders WHERE provider_payment_id = ?",
                    (provider_payment_id,),
                ).fetchone()
                if dup is not None:
                    self._conn.execute("COMMIT;")
                    return False, dict(row), None

                user_id = int(row["user_id"])
                days = int(row["duration_days"])

                # Ensure user row exists
                u_row = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                if u_row is None:
                    self._conn.execute(
                        "INSERT INTO users (user_id, usage_date, created_at) VALUES (?, ?, ?)",
                        (user_id, _today_ist(), now),
                    )
                    base_ts = now
                else:
                    base_ts = max(now, int(u_row["vip_until"]))

                new_vip_until = base_ts + (max(1, days) * 86400)
                self._conn.execute(
                    "UPDATE users SET vip_until = ? WHERE user_id = ?",
                    (new_vip_until, user_id),
                )
                self._conn.execute(
                    """
                    UPDATE qr_orders
                    SET status = 'paid',
                        provider_payment_id = ?,
                        paid_at = ?
                    WHERE order_id = ?
                    """,
                    (provider_payment_id, now, row["order_id"]),
                )

                updated_order = self._conn.execute(
                    "SELECT * FROM qr_orders WHERE order_id = ?", (row["order_id"],)
                ).fetchone()
                updated_user = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                return True, dict(updated_order), self._row_to_user(updated_user)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    # ─── Video Registry & DMCA Takedown Operations ───────────────────────────

    def register_video(
        self,
        uploader_id: int,
        file_id: str,
        file_unique_id: str,
        file_name: str,
        mime_type: str,
        file_size: int,
        duration_sec: int = 0,
        storage_chat_id: Optional[int] = None,
        storage_message_id: Optional[int] = None,
        expiry_hours: int = 0,
    ) -> VideoRecord:
        now = int(time.time())
        expires_at = (now + expiry_hours * 3600) if expiry_hours > 0 else 0
        with self._lock:
            for _ in range(10):
                vid = f"VID-{secrets.token_hex(4).upper()}"
                exists = self._conn.execute(
                    "SELECT 1 FROM videos WHERE video_id = ?", (vid,)
                ).fetchone()
                if not exists:
                    break
            self._conn.execute(
                """
                INSERT INTO videos (
                    video_id, uploader_id, file_id, file_unique_id,
                    storage_chat_id, storage_message_id, file_name, mime_type,
                    file_size, duration_sec, status, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    vid,
                    uploader_id,
                    file_id,
                    file_unique_id or "",
                    storage_chat_id,
                    storage_message_id,
                    file_name,
                    mime_type,
                    file_size,
                    duration_sec,
                    now,
                    expires_at,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM videos WHERE video_id = ?", (vid,)
            ).fetchone()
            return self._row_to_video(row)

    @staticmethod
    def _row_to_video(row: sqlite3.Row) -> VideoRecord:
        return VideoRecord(
            video_id=str(row["video_id"]),
            uploader_id=int(row["uploader_id"]),
            file_id=str(row["file_id"]),
            file_unique_id=str(row["file_unique_id"]),
            storage_chat_id=int(row["storage_chat_id"]) if row["storage_chat_id"] is not None else None,
            storage_message_id=int(row["storage_message_id"]) if row["storage_message_id"] is not None else None,
            file_name=str(row["file_name"]),
            mime_type=str(row["mime_type"]),
            file_size=int(row["file_size"]),
            duration_sec=int(row["duration_sec"]),
            status=str(row["status"]),
            dmca_reason=str(row["dmca_reason"]),
            views_count=int(row["views_count"]),
            created_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
        )

    def get_video(self, video_id: str) -> Optional[VideoRecord]:
        norm = (video_id or "").strip().upper()
        if not norm:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM videos WHERE video_id = ?", (norm,)
            ).fetchone()
            return self._row_to_video(row) if row else None

    def increment_video_views(self, video_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE videos SET views_count = views_count + 1 WHERE video_id = ?",
                (video_id.upper(),),
            )

    def update_video_file_id(self, video_id: str, new_file_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE videos SET file_id = ? WHERE video_id = ?",
                (new_file_id, video_id.upper()),
            )

    def takedown_video(self, video_id: str, reason: str = "Removed under DMCA / Terms violation") -> bool:
        norm = (video_id or "").strip().upper()
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                "UPDATE videos SET status = 'dmca_removed', dmca_reason = ? WHERE video_id = ?",
                (reason, norm),
            )
            self._conn.execute(
                "UPDATE dmca_reports SET status = 'actioned_removed', resolved_at = ? WHERE video_id = ? AND status = 'open'",
                (now, norm),
            )
            return cur.rowcount > 0

    def create_dmca_report(
        self,
        video_id: str,
        reason: str,
        reporter_id: Optional[int] = None,
        reporter_contact: str = "",
    ) -> str:
        norm = video_id.strip().upper()
        report_id = f"DMCA-{secrets.token_hex(3).upper()}"
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dmca_reports (report_id, video_id, reporter_id, reporter_contact, reason, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'open', ?)
                """,
                (report_id, norm, reporter_id, reporter_contact.strip(), reason.strip(), now),
            )
        return report_id

    def dismiss_dmca_report(self, report_id: str) -> bool:
        now = int(time.time())
        with self._lock:
            cur = self._conn.execute(
                "UPDATE dmca_reports SET status = 'dismissed', resolved_at = ? WHERE report_id = ?",
                (now, report_id.strip().upper()),
            )
            return cur.rowcount > 0

    def get_db_summary(self) -> Dict[str, int]:
        now = int(time.time())
        with self._lock:
            total_users = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            active_vips = self._conn.execute(
                "SELECT COUNT(*) FROM users WHERE vip_until > ?", (now,)
            ).fetchone()[0]
            active_videos = self._conn.execute(
                "SELECT COUNT(*) FROM videos WHERE status = 'active'"
            ).fetchone()[0]
            removed_videos = self._conn.execute(
                "SELECT COUNT(*) FROM videos WHERE status = 'dmca_removed'"
            ).fetchone()[0]
            open_dmca = self._conn.execute(
                "SELECT COUNT(*) FROM dmca_reports WHERE status = 'open'"
            ).fetchone()[0]
            paid_orders = self._conn.execute(
                "SELECT COUNT(*) FROM qr_orders WHERE status = 'paid'"
            ).fetchone()[0]
            return {
                "total_users": int(total_users),
                "active_vips": int(active_vips),
                "active_videos": int(active_videos),
                "dmca_removed_videos": int(removed_videos),
                "open_dmca_reports": int(open_dmca),
                "paid_orders": int(paid_orders),
            }
