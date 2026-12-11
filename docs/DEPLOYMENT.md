# Deployment

You deploy three independent pieces. They only meet in the database: MongoDB for the Free build, one MariaDB/MySQL database for the Premium build (see [DATABASE.md](DATABASE.md)).

## A. Frontend (static)

### Option 1 — GitHub Pages
1. Repo → **Settings → Pages → Build and deployment → Source: GitHub Actions**.
2. Repo → **Settings → Secrets and variables → Actions → Variables** → add `API_BASE_URL` = your backend's public URL (no trailing slash).
3. Push to `main`. `.github/workflows/pages.yml` writes `frontend/config.js` and publishes `frontend/`.
4. Site: `https://USERNAME.github.io/REPO/` (landing) and `…/dashboard/`. Set on the backend: `FRONTEND_URL=https://USERNAME.github.io/REPO` (origin for CORS is derived automatically).

> **Important — GitHub's terms.** GitHub documents that Pages is *not* intended to be used as a free host for an online business, e-commerce site or any site "primarily directed at … providing commercial software as a service (SaaS)" ([Pages usage limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)). A free community dashboard is fine; **if you sell Premium or run this as a business, host the frontend elsewhere.** The frontend is plain static files, so moving is trivial.

### Option 2 — Same server as the API (recommended for commercial use)
Set `SERVE_FRONTEND=1` on the backend and `BACKEND_URL = FRONTEND_URL`, and set `frontend/config.js` to `API_BASE: ""`. One host, same origin, no CORS.

### Option 3 — Another static host
Cloudflare Pages, Netlify, Vercel etc.: publish the `frontend/` folder (no build command) and write `config.js` as above. Check that provider's current terms for commercial use.

## B. Backend (FastAPI)
Any Python host (Render, Railway, Fly.io, a VPS…). Install `backend/requirements.txt`.
* Start command: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
* Environment: `MONGODB_URI`, `MONGODB_DB`, `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `BACKEND_URL`, `FRONTEND_URL`, `DATA_ENCRYPTION_KEY` (+ optional `ALLOWED_ORIGINS`, `SESSION_TTL_DAYS`). The Premium build instead sets `DB_BACKEND=mysql` and the five `MYSQL_*` values.
* Box-score screenshots (optional): stored in the `match_shots` collection — one document per match holding every image (up to 8), with the first mirrored in the older fields — and posted with the result. The browser shrinks each to at most 1600 px / JPEG before upload. No OCR service, key or system package is involved. If you ever clear old matches manually, delete their `match_shots` rows too.
* **Do not** set `DISCORD_TOKEN` here. Serve it over HTTPS only (Discord requires an HTTPS redirect URI outside localhost).
* Free hosts sleep when idle — the first request after a nap takes ~30 s. The site shows a loading state; use a paid instance for production.
* Health check: `GET /health`.

## C. Bot
Same as before (Koyeb etc.). **The start command changed** because the code moved into `/bot`:
* Install: `pip install -r bot/requirements.txt`
* Run: `python bot/bot.py`
* Environment: `DISCORD_TOKEN`, `MONGODB_URI` (or `DATABASE_URL`), `PORT`. The Premium build uses `MYSQL_*` instead and sets `DB_BACKEND=mysql`.
* Enable the **Server Members Intent** in the Developer Portal (already required before).
* On first start it applies migrations 1-4 and publishes each server's channels/roles to the dashboard.
* Cash (`/balance`, `/pay`, `/casino`) is owned by the bot: balances in `economy_accounts`, an append-only ledger in `economy_transactions` (unique transaction ids), pending games in `casino_games`. The website only reads balances for the Members page, so restarting either side never changes anyone's Cash.

## D. Updating an existing install
1. Back up: Atlas → **Backup/Export**, or the dashboard's **Data Export** (per server).
2. Deploy the bot first (migrations run automatically and are safe to re-run), then the backend, then the frontend.
3. Rotate any secret that was ever committed to git (an old `.env` in history counts).

## E. Rolling out the Free/Premium split

The gates ship on, so the first deploy of this build switches off — for every server at once — records
parsing, the weekly digest, countdowns, stat channels, activity, member growth, backups, export, the casino,
workflows, scheduled messages, league ops and bulk DMs. Everything team-first stays free: teams, rosters,
matches (including logging one from a box-score screenshot), schedules, standings, moderation, polls,
giveaways, embeds, verification, `/balance`, `/pay` and `/daily`.

Order that doesn't leave anyone staring at a dead button:

1. **Open a launch window first (recommended).** Set `PREMIUM_GRACE_UNTIL` to a date about 30 days out on
   **both** the bot and the backend (`PREMIUM_GRACE_UNTIL=2027-01-06`). `premium_state()` in
   `shared/premium_features.py` then counts every server as Premium until that date, so nothing is lost on
   deploy day, and `/premium` says why it is unlocked. Unset the variable or let the date pass and the split
   applies — no database change either way. If only *existing* servers should stay unlocked, skip the
   variable and grant them one by one with `/setpremium <server_id> 30` (owner only).
2. **Publish the dashboard and the backend together.** The API has to answer `402 premium_required` before
   a browser draws a lock, or a gated page looks usable and fails on save. Then check one gated page signed
   in as a free server: it should render the upgrade panel, not an error box.
3. **Deploy the bot last.** It is what refuses the Discord commands (`/records`, `/countdown`, …); shipping
   it after the API means a command never refuses before the page that explains why is live.
4. **Announce before the date.** Post `/premium` (it lists what is unlocked, what is gated and the prices) in
   each server or DM the owners, with the launch-window end date. The dashboard's upgrade panel and
   `/premium` read the same catalogue, so the story matches what is enforced.
5. **Watch the first week.** A `402` for a feature that should be free means a route got a `require_premium`
   it shouldn't have — `grep -n require_premium backend/`. A command that stays free is simply missing from
   `PREMIUM_COMMANDS`.

**Rollback without a redeploy:** both sides read `PREMIUM_GRACE_UNTIL` at call time, so setting it to a
future date re-opens everything; unsetting it closes it again. Reverting the commit and redeploying also
works, but the window is faster and needs no build. Never set the window on the Premium build — it is
unlocked anyway (`PREMIUM_BUILD=1`) and single-server.
