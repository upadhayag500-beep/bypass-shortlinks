# 🤖 All-in-One Bypass Shortlinks + Video-to-Link + Dynamic QR VIP Bot

Complete Telegram utility bot combining:
1. **⚡ 600+ Domain Hybrid Shortlink Bypasser** (Fast HTTP/AdLinkFly + Headless Playwright Userscripts + 15k-user In-Flight Stampede Protection)
2. **🎬 Video-to-Link Streaming & Direct Download** (`/watch/VID-...` HTML5/VLC/MX Player + `/dl/VID-...` HTTP Range Streaming + 200 GB SSD Auto-Clean Hot-Cache)
3. **🔍 Public Video ID Verification (`/check VID-...`) & ⚖️ Instant DMCA Takedown System (`/dmca`)**
4. **🖥️ Public Live VPS Storage, RAM & CPU Telemetry (`/storage` + Web Dashboard)**
5. **💎 Free Tier (`3/day`) + ₹35 Monthly VIP with 5-Minute Auto-Expiring Dynamic UPI QR (Razorpay)**

---

## 🛡️ Zero-Risk Dynamic QR Payment Safety

- **Single-Use & Fixed ₹35 Amount:** Every `/buy` click generates a brand-new Razorpay UPI QR (`usage="single_use"`, `fixed_amount=true`, `payment_amount=3500` paise). Users cannot change the amount or reuse an old QR.
- **5-Minute Network-Level Auto-Expiry (`close_by`):** After 5 minutes (`QR_EXPIRY_SECONDS=300`), Razorpay closes the QR on the UPI network itself — if someone tries scanning an old screenshot later, GPay/PhonePe refuses the payment so **nobody's money can ever get stuck**!
- **Triple-Safe Verification (Zero Coding Needed):**
  1. **Automatic 8-Second Background Poller** checks Razorpay API and activates 30-day VIP automatically within seconds of payment!
  2. **`[✅ I Have Paid — Verify Now]` Button** queries Razorpay directly on click.
  3. **HMAC-SHA256 Webhook (`/webhooks/razorpay`)** supported for instant push confirmation.
  4. **Atomic SQLite Ledger (`BEGIN IMMEDIATE`):** Guarantees exact-once VIP credit — never missed, never double-credited.

---

## 🚀 Easy VPS Setup (Zero Coding Required!)

### Step 1: Copy `.env.example` to `.env`
```bash
cp .env.example .env
nano .env
```

Fill in **only your own keys** inside `.env`:
```ini
BOT_TOKEN=123456789:AAH_your_botfather_token
PUBLIC_BASE_URL=http://YOUR_VPS_IP:8080
ADMIN_IDS=987654321

# Get API Keys from Razorpay Dashboard -> Settings -> API Keys
RAZORPAY_KEY_ID=rzp_live_xxxxxxxxxxxx
RAZORPAY_KEY_SECRET=xxxxxxxxxxxxxxxxxxxx
```
*(Tip: Start the bot first and send `/id` on Telegram to get your numeric `ADMIN_IDS`!)*

### Step 2: Launch with Docker Compose
```bash
docker compose up -d --build
```
View logs anytime:
```bash
docker compose logs -f
```

> **💡 Optional — Unlock Full 2 GB Movies (`> 20 MB` files):**
> Standard Telegram Bot API limits bot downloads to `20 MB`. To support **up to 2,000 MB (2 GB)** videos:
> 1. Get free `API_ID` & `API_HASH` from [my.telegram.org](https://my.telegram.org).
> 2. Uncomment the `telegram-bot-api` service in `docker-compose.yml`.
> 3. Add `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, and `TELEGRAM_API_BASE_URL=http://telegram-bot-api:8081` in `.env`, then run `docker compose up -d`.

---

## 📜 Bot Commands Reference

### 👥 Public Commands (Everyone)
| Command | What It Does |
|---|---|
| `/start` | Main menu with VIP, My Plan, Live VPS Storage & Help buttons |
| `/bypass <url>` or `/b <url>` | Bypass 1 or multiple shortlinks (or reply `/b` to any post) |
| *(Send any Video/File in DM)* | Generates Unique `VID-XXXXXXXX` + `/watch/` Online Player + `/dl/` Download Link |
| `/check VID-XXXXXXXX` | Publicly check any Video ID's size, views, upload time & DMCA status |
| `/dmca VID-XXXXXXXX <reason>` | Report copyright/abuse — sends instant 1-click takedown alert to Admin |
| `/storage` or `/server` | Publicly view live VPS SSD Used/Free GB, Video Hot-Cache GB, RAM & CPU |
| `/buy` or `/plan` | Generate personal 5-minute expiring ₹35 UPI QR Code for 30 Days VIP |
| `/myplan` | Check VIP expiry date & today's remaining quota |
| `/id` | Show your Telegram User ID & Chat ID |

### 👑 Owner / Admin Commands (`ADMIN_IDS`)
| Command | What It Does |
|---|---|
| `/addvip <user_id> [days]` | Manually grant/extend VIP (e.g. `/addvip 123456789 30`) |
| `/removevip <user_id>` | Remove VIP from a user |
| `/takedown VID-XXXXXXXX [reason]` | Immediately disable a video & delete it from VPS SSD Hot-Cache |
| `/ban <user_id>` / `/unban <user_id>` | Ban or unban abusive users |
| `/clearcache` | Clear cached shortlink bypass entries |
