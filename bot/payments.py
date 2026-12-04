"""Dynamic Expiring UPI QR Payment Engine (Razorpay Single-Use Fixed-Amount QR + Auto-Verification)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import httpx
import qrcode

from bot.config import BotConfig
from bot.database import BotDatabase, UserProfile

logger = logging.getLogger(__name__)

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"


@dataclass
class DynamicQROrder:
    order_id: str
    qr_id: str
    user_id: int
    amount_inr: int
    duration_days: int
    expires_at: int
    image_url: str
    qr_png_bytes: Optional[bytes] = None


def generate_qr_png_bytes(payload_text: str) -> bytes:
    """Generate a clean high-contrast QR PNG in memory."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=3,
    )
    qr.add_data(payload_text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class RazorpayQRManager:
    """Creates 5-minute expiring single-use UPI QR codes and verifies captured payments safely."""

    def __init__(
        self,
        config: BotConfig,
        db: BotDatabase,
        api_base: str = RAZORPAY_API_BASE,
    ) -> None:
        self.config = config
        self.db = db
        self.api_base = api_base.rstrip("/")
        self._poll_task: Optional[asyncio.Task[None]] = None
        self._on_paid_callback: Optional[
            Callable[[Dict[str, Any], UserProfile], Awaitable[None]]
        ] = None
        self._on_expired_callback: Optional[
            Callable[[Dict[str, Any]], Awaitable[None]]
        ] = None
        self._notified_expired: set[str] = set()

    @property
    def is_configured(self) -> bool:
        return self.config.razorpay_configured

    def set_callbacks(
        self,
        on_paid: Optional[Callable[[Dict[str, Any], UserProfile], Awaitable[None]]] = None,
        on_expired: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self._on_paid_callback = on_paid
        self._on_expired_callback = on_expired

    async def create_vip_qr(self, user_id: int, username: str = "") -> DynamicQROrder:
        """Create a single-use, fixed-amount ₹35 UPI QR code that auto-expires on Razorpay."""
        if not self.is_configured:
            raise RuntimeError(
                "Razorpay keys (RAZORPAY_KEY_ID & RAZORPAY_KEY_SECRET) are not configured in .env yet."
            )

        order_id = f"ORD-{secrets.token_hex(4).upper()}"
        amount_inr = self.config.vip_price_inr
        amount_paise = amount_inr * 100
        duration_days = self.config.vip_duration_days
        now = int(time.time())
        expires_at = now + max(180, self.config.qr_expiry_seconds)

        payload = {
            "type": "upi_qr",
            "name": f"VIP {duration_days}d ({order_id})",
            "usage": "single_use",
            "fixed_amount": True,
            "payment_amount": amount_paise,
            "description": f"Telegram VIP {duration_days} Days - User {user_id}",
            "close_by": expires_at,
            "notes": {
                "order_id": order_id,
                "telegram_user_id": str(user_id),
                "telegram_username": (username or "")[:64],
            },
        }

        async with httpx.AsyncClient(
            auth=(self.config.razorpay_key_id, self.config.razorpay_key_secret),
            timeout=15.0,
        ) as client:
            resp = await client.post(f"{self.api_base}/payments/qr_codes", json=payload)
            if resp.status_code not in {200, 201}:
                err_detail = resp.text[:250]
                logger.error("Razorpay QR creation failed (%s): %s", resp.status_code, err_detail)
                raise RuntimeError(f"Payment gateway error (HTTP {resp.status_code}). Please try again.")

            data = resp.json()
            qr_id = str(data["id"])
            image_url = str(data.get("image_url") or "")
            actual_close_by = int(data.get("close_by") or expires_at)

            # Fetch PNG image bytes so Telegram can send the QR directly even if image_url requires TLS/headers
            qr_png: Optional[bytes] = None
            if image_url:
                try:
                    img_resp = await client.get(image_url, follow_redirects=True)
                    if img_resp.status_code == 200 and img_resp.content:
                        qr_png = img_resp.content
                except Exception as exc:
                    logger.debug("QR image download fallback: %s", exc)

        self.db.create_qr_order(
            user_id=user_id,
            qr_id=qr_id,
            amount_paise=amount_paise,
            duration_days=duration_days,
            expires_at=actual_close_by,
            image_url=image_url,
            order_id=order_id,
        )

        return DynamicQROrder(
            order_id=order_id,
            qr_id=qr_id,
            user_id=user_id,
            amount_inr=amount_inr,
            duration_days=duration_days,
            expires_at=actual_close_by,
            image_url=image_url,
            qr_png_bytes=qr_png,
        )

    async def check_and_verify_order(
        self, order_id: str
    ) -> Tuple[str, Optional[Dict[str, Any]], Optional[UserProfile]]:
        """Authoritatively verify payment status with Razorpay REST API.
        Returns (status_str, order_dict, updated_user_profile).
        status_str in {'paid_new', 'paid_already', 'pending', 'expired', 'not_found', 'error'}.
        """
        order = self.db.get_order_by_id(order_id)
        if not order:
            return "not_found", None, None

        if order["status"] == "paid":
            prof = self.db.upsert_user(int(order["user_id"]))
            return "paid_already", order, prof

        qr_id = str(order["qr_id"])
        expected_paise = int(order["amount_paise"])

        if not self.is_configured:
            return "error", order, None

        try:
            async with httpx.AsyncClient(
                auth=(self.config.razorpay_key_id, self.config.razorpay_key_secret),
                timeout=12.0,
            ) as client:
                resp = await client.get(f"{self.api_base}/payments/qr_codes/{qr_id}/payments")
                if resp.status_code != 200:
                    return "error", order, None
                data = resp.json()
        except Exception as exc:
            logger.warning("Razorpay verify request error for %s: %s", qr_id, exc)
            return "error", order, None

        items = data.get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            p_status = str(item.get("status", "")).lower()
            p_amount = int(item.get("amount") or 0)
            p_id = str(item.get("id") or "")
            if p_status == "captured" and p_amount >= expected_paise and p_id:
                newly_credited, updated_order, prof = self.db.mark_order_paid_and_grant_vip(
                    qr_id=qr_id,
                    provider_payment_id=p_id,
                )
                if newly_credited and updated_order and prof and self._on_paid_callback:
                    try:
                        await self._on_paid_callback(updated_order, prof)
                    except Exception as cb_exc:
                        logger.warning("on_paid_callback error: %s", cb_exc)
                return ("paid_new" if newly_credited else "paid_already"), updated_order, prof

        if int(time.time()) > int(order["expires_at"]):
            return "expired", order, None
        return "pending", order, None

    async def handle_razorpay_webhook(self, raw_body: bytes, signature: str) -> Tuple[bool, str]:
        """Verify HMAC-SHA256 Razorpay webhook signature and credit VIP atomically."""
        secret = self.config.razorpay_webhook_secret
        if not secret:
            return False, "Webhook secret not configured"
        if not signature:
            return False, "Missing X-Razorpay-Signature"

        expected_sig = hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, signature.strip()):
            return False, "Invalid webhook signature"

        try:
            event = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return False, "Invalid JSON"

        payload = event.get("payload") or {}
        payment_entity = (payload.get("payment") or {}).get("entity") or {}
        qr_entity = (payload.get("qr_code") or {}).get("entity") or {}

        qr_id = str(qr_entity.get("id") or payment_entity.get("qr_code_id") or "").strip()
        payment_id = str(payment_entity.get("id") or "").strip()
        status = str(payment_entity.get("status") or "").lower()
        amount = int(payment_entity.get("amount") or 0)

        if not qr_id or not payment_id or status != "captured":
            return True, "Ignored event"

        order = self.db.get_order_by_qr_id(qr_id)
        if not order:
            return True, "Unknown QR order"

        if amount < int(order["amount_paise"]):
            logger.warning("Underpaid webhook amount %d < %d for %s", amount, order["amount_paise"], qr_id)
            return False, "Amount mismatch"

        newly_credited, updated_order, prof = self.db.mark_order_paid_and_grant_vip(
            qr_id=qr_id,
            provider_payment_id=payment_id,
        )
        if newly_credited and updated_order and prof and self._on_paid_callback:
            try:
                await self._on_paid_callback(updated_order, prof)
            except Exception as exc:
                logger.warning("Webhook on_paid callback warning: %s", exc)

        return True, "Processed"

    def start_background_poller(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop_background_poller(self) -> None:
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None

    async def _poll_loop(self) -> None:
        """Every 8s, check pending QR orders so VIP activates automatically right after scan!"""
        while True:
            try:
                await asyncio.sleep(8.0)
                if not self.is_configured:
                    continue
                pending = self.db.list_pending_qr_orders()
                now = int(time.time())
                for order in pending:
                    oid = str(order["order_id"])
                    status, upd_order, _prof = await self.check_and_verify_order(oid)
                    if (
                        status == "expired"
                        and oid not in self._notified_expired
                        and now > int(order["expires_at"]) + 5
                    ):
                        self._notified_expired.add(oid)
                        if self._on_expired_callback:
                            try:
                                await self._on_expired_callback(upd_order or order)
                            except Exception:
                                pass
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("QR background poller error: %s", exc)
