# 🤖 Bypass Shortlinks — Telegram Bot (Hybrid Engine)

Turn this repository's 600+ shortener & file-hoster bypass rules into a **24/7 Public Telegram Bot**!

Whenever someone sends or forwards a shortlink (or an entire Movie/Course post with multiple shortlinks), the bot skips countdown timers & ad-walls and replies with the clean destination link(s).

---

## ⚡ Architecture — 2-Tier Hybrid Bypass Engine

1. **Tier 1 — Fast HTTP / API / AdLinkFly Solver (`0.2s – 3s`)**
   - Unrolls multi-hop `301/302/307` HTTP redirects (`bit.ly`, `tinyurl`, `t.co`, `cutt.ly`, `rb.gy`, `shorturl.at`, `is.gd`, etc.) using streaming requests (never downloads large `.mkv`/`.zip` files into RAM).
   - Unwraps URL redirect parameters & Base64 / Double-Base64 / ROT13 tokens (`linkvertise ?r=`, `google.com/url`, `tpi.li`, `srnky.com`, `oii.la`).
   - Solves **AdLinkFly (`form#go-link`)** Indian shortlink networks (`gplinks`, `shrinkme`, `droplink`, `lksfy`, `vplink`, `rocklinks`, `jrlinks`, `indianshortner`, `clk.sh`, `arolinks`, `modijiurl`, `urlshortx`, `nanolinks`, etc.) via session-cookie + CSRF AJAX `POST /links/go`.
   - Built-in parsers for `ouo.io`/`ouo.press`, `adf.ly` (`ysmm`), `mediafire.com`, `modsfire.com`, `paster.so`, `psa.wf`, HTML `<meta http-equiv="refresh">`, and inline JS redirects.

2. **Tier 2 — Headless Playwright + Repository Userscripts (`3s – 15s`)**
   - Automatically kicks in for JS-heavy, multi-step blog-network shortlinks (`vplink.in → techmint.in`, `cloudfam.io`, `uploady.io`, `mega4upload.net`, `acortalink.me`, `bstlar.com`, `rinku.me` / `fly_inc`, etc.).
   - Injects a Violentmonkey `GM_*` polyfill (`bsp_auto = true` Auto-Redirect mode) + `MonkeyConfig-Mod.js` + `extra_bypasses/*.user.js` at `document-start`.
   - Blocks heavy images, fonts, video streams, and ad/popunder domains so it runs smoothly even on **512 MB – 1 GB RAM** containers!

---

## ✨ Bot Features

- **📩 DM Auto-Bypass:** Just send or forward any shortlink (no command needed). Also reads links inside **photo/video captions** and hidden hyperlinks!
- **📋 Smart Post Link Replacer:** Forward a channel post like:
  > `480p: https://gplinks.co/abc`
  > `720p: https://gplinks.co/def`
  > `1080p: https://gplinks.co/xyz`
  The bot bypasses all links concurrently and sends back the complete post with every shortlink replaced in-place!
- **👥 Group Support:**
  - Use `/bypass <link>` or `/b <link>`
  - Or simply reply `/b` to any message containing links!
  - Group Admins can run `/autobypass` to toggle automatic shortlink detection ON/OFF in their group.
- **🔍 Inline Mode:** Type `@YourBotUsername https://shortlink...` inside any chat!
- **💾 Instant LRU Cache & Rate Limiting:** Repeated links resolve in `< 0.01s` from cache; sliding-window per-user rate limiter keeps public bots safe from spam.
- **🌐 Built-in Web Dashboard & Health Endpoint (`0.0.0.0:$PORT`):** Keeps Render, Koyeb, Railway, and Hugging Face Spaces healthy 24/7.

---

## 🚀 Step 1: Create Your Telegram Bot Token (`@BotFather`)

1. Open Telegram and search for **[@BotFather](https://t.me/BotFather)**.
2. Send `/newbot`, choose a name & username, and copy your **HTTP API Token** (`123456789:AAH...`).
3. *(Optional)* For Inline Mode (`@YourBot <link>`), send `/setinline` to `@BotFather` and select your bot.
4. *(Optional)* If you want `/autobypass` in groups without making the bot a group admin, send `/setprivacy` → `Disable` in `@BotFather` (or simply make the bot an admin in your group).

---

## 🐳 Step 2: Deploy / Run

### Option A — Docker Compose (VPS / Local — Recommended)

```bash
cp .env.example .env
# Edit .env and paste your BOT_TOKEN=...
docker compose up -d --build
```

Check logs anytime:
```bash
docker compose logs -f
```

### Option B — Deploy on Render / Koyeb / Railway (Cloud)

1. Push/fork this repository to your GitHub account.
2. **On Render:** Click **New + → Blueprint** (uses `render.yaml` automatically) or **New Web Service → Docker**, select this repo, and add the environment variable:
   - `BOT_TOKEN` = `your_botfather_token`
3. **On Koyeb / Railway:** Create a new service from GitHub → select **Dockerfile** builder → set `BOT_TOKEN` and `PORT=8080` → Deploy!

### Option C — Direct Python (Without Docker)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install --with-deps chromium   # Optional: omit if using ENGINE_MODE=http

cp .env.example .env
# Paste your BOT_TOKEN in .env
python -m bot
```

---

## 📜 Bot Commands Reference

| Command | Description |
|---|---|
| `/start` | Welcome message & quick buttons |
| `/bypass <url>` or `/b <url>` | Bypass one or multiple links (or reply `/b` to any message with links) |
| `/autobypass` | *(Group Admins)* Toggle automatic shortlink detection in the current group |
| `/stats` | Live uptime, bypassed link counters, cache hits & engine status |
| `/ping` | Check response latency & loaded rules count |
| `/clearcache` | Clear cached URL results (restricted to `ADMIN_IDS` if configured) |
| `/help` | Full usage guide |
