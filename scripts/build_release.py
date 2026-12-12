"""Build the two release zips.

  artifacts/teamcore-free.zip     — the multi-server bot. Premium features are gated per server.
  artifacts/teamcore-premium.zip  — the single-server Premium bot. Everything unlocked, one database.

The premium build is the same tree with three deliberate differences: PREMIUM_BUILD defaults to True in
bot/config.py and in shared/premium_features.py (the gate itself), and .env.example carries the
single-server and MariaDB settings. Nothing else forks, so a fix lands in both products.

Run:  python scripts/build_release.py
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "artifacts"
STAGE = ROOT / "build"

# Never ship: VCS/build noise, per-chat artifacts, dependencies, compiled files and real secrets.
EXCLUDE_DIRS = {".git", "artifacts", "build", "__pycache__", "node_modules", ".venv", "venv",
                "dist", ".pytest_cache", ".mypy_cache", "scripts"}
EXCLUDE_FILES = {".env"}
EXCLUDE_SUFFIX = {".pyc", ".pyo"}
EXCLUDE_NAMES = {".DS_Store"}

FREE_ENV = """# ── Free build (many servers, one shared MongoDB) ──
# Copy this file to .env and fill in the values below.

# Database: MongoDB. The Free build always uses it, even if the host also sets MYSQL_*.
MONGODB_URI=mongodb+srv://USER:PASSWORD@CLUSTER.mongodb.net/?retryWrites=true&w=majority   # (the bot also accepts DATABASE_URL)
MONGODB_DB=lockerroom_bot
DB_BACKEND=mongo
# PREMIUM_GRACE_UNTIL=2027-01-06   launch window: every server counts as Premium until this date, then the
#                                  Free/Premium split applies. Read by both the bot and the API. Unset = off.

# ───────── Bot (bot host only) ─────────
DISCORD_TOKEN=your-bot-token                  # NEVER put this on the backend or in the frontend
PORT=3000                                     # bot health-check port
# OWNER_ID= or BOT_OWNER_ID=   the bot owner's Discord ID (owner-only /cash tools); BOT_OWNER_ID wins if both are set
# SUGGESTION_CHANNEL_ID=  LOG_GUILD_ID=  TEMPLATE_GUILD_ID=  SUPPORT_SERVER_URL=   (optional overrides)
# PUBLIC_GUILD_LIST=1   MONGO_ALLOW_INVALID_CERTS=0

# ───────── Backend (backend host only) ─────────
DISCORD_CLIENT_ID=your-application-id
DISCORD_CLIENT_SECRET=your-oauth2-client-secret
BACKEND_URL=https://api.example.com           # public URL of this FastAPI app (OAuth redirect: BACKEND_URL/auth/callback)
FRONTEND_URL=https://USERNAME.github.io/TeamCore   # where the site lives (base URL, no trailing slash)
# ALLOWED_ORIGINS=https://USERNAME.github.io  # comma-separated; defaults to the origin of FRONTEND_URL. Never *.
DATA_ENCRYPTION_KEY=generate-with-command-below   # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
SESSION_TTL_DAYS=7
# SERVE_FRONTEND=1                            # optional: serve /frontend from the backend itself (single-host mode)
"""

PREMIUM_ENV = """# ── Premium build (one Discord server, one MariaDB/MySQL database) ──
# Copy this file to .env and fill in the values below.
DISCORD_TOKEN=                                    # the bot reads this; the backend also accepts DISCORD_BOT_TOKEN

# The single server this deployment serves. The bot leaves every other server it is in.
SINGLE_GUILD_ID=

# ── Database: ONE MariaDB/MySQL database ──
# Fill in the five values your host shows (for example Voltra's database page).
# The bot and the dashboard API must both use this same database.
DB_BACKEND=mysql
MYSQL_HOST=
MYSQL_PORT=3306
MYSQL_DB=
MYSQL_USER=
MYSQL_PASSWORD=
# One URL works too, instead of the five values above:
# DATABASE_URL=mysql://user:password@host:3306/database

# MongoDB instead of MySQL (optional): set DB_BACKEND=mongo and fill these two, then ignore MYSQL_*.
# MONGODB_URI=
# MONGODB_DB=teamcore_premium

# Everything unlocked. Set to 0 only if you want this build to read premium flags from the database.
PREMIUM_BUILD=1

# Dashboard API (only needed if you run the dashboard on this same host)
DISCORD_CLIENT_ID=
DISCORD_CLIENT_SECRET=
BACKEND_URL=http://localhost:8000
# The public URL of your dashboard site — the API uses it for login redirects and CORS.
# /dashboard does not read it; that link is fixed in bot/config.py.
FRONTEND_URL=
DATA_ENCRYPTION_KEY=
BOT_OWNER_ID=
"""

PREMIUM_README = """# TeamCore Premium — single-server build

This build serves **one Discord server** and **one MariaDB/MySQL database**. Every gated feature is unlocked;
there is no upgrade prompt and nothing to purchase.

## What is different from the Free build

| | Free build | Premium build (this one) |
|---|---|---|
| Servers | many | exactly one (`SINGLE_GUILD_ID`) |
| Database | MongoDB, scoped by `guild_id` | **one MariaDB/MySQL database** (`MYSQL_*`), or MongoDB if you set `DB_BACKEND=mongo` |
| Premium features | gated per server (`/premium`) | every feature unlocked |
| Other servers | joined normally | the bot leaves them automatically |

## Setup (one MariaDB database, the Voltra / game-panel way)

1. `cp .env.example .env` and fill in:
   * `DISCORD_TOKEN` (the bot token from the Discord Developer Portal)
   * `SINGLE_GUILD_ID` (the one server this build serves)
   * `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DB`, `MYSQL_USER`, `MYSQL_PASSWORD` — copy them from your host's
     database page. `DB_BACKEND=mysql` is already set.
   * `FRONTEND_URL` — the public URL of your dashboard site (for example
     `https://dashboard.example.com`, no trailing slash). The API uses it for the login redirect and
     CORS. `/dashboard` does not read it: that link is fixed in `bot/config.py`.
2. `pip install -r requirements.txt` (this includes `aiomysql`, the MySQL driver).
3. Bot: `python bot/bot.py`.
   The first start creates its own tables (`tc_docs`, `tc_indexes`, `tc_unique`) and indexes in that
   one database. Nothing else needs to be created by hand.
4. Dashboard API (optional): `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`, with the **same**
   `MYSQL_*` values. Serve `frontend/` from GitHub Pages or set `SERVE_FRONTEND=1`.

## Notes

* If `SINGLE_GUILD_ID` is empty the bot logs a warning and stays in every server it joins — set it.
* If `MYSQL_HOST` is empty the bot stops at startup with a clear message instead of running without data.
* The database user needs `CREATE`, `SELECT`, `INSERT`, `UPDATE`, `DELETE` on that one database. The bot
  creates its three tables and its indexes on first run; it never creates or drops a database.
* `premium_bots.json` lists the Premium bots; its first entry is `TeamCore Premium`. Put each bot's
  Discord user ID in `id`: the ID is the only thing that unlocks Premium, so renaming the bot is safe
  and an entry without an ID unlocks nothing. `name` is only shown in the dashboard's server card.
* `/premium` in this build reports "Premium build — every feature unlocked".
* The dashboard marks the server **Premium** in the sidebar and all pages open.
* The weekly Records digest, the casino, backups, export and the Records parser are all on by default.
* One database holds one server. Do not point two customers at the same `MYSQL_DB`.
See `docs/DATABASE.md` in the repository for the storage details and limits.
"""


def _skip(rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return True
    if rel.name in EXCLUDE_FILES or rel.name in EXCLUDE_NAMES:
        return True
    return rel.suffix in EXCLUDE_SUFFIX


def _copy(dest: Path) -> None:
    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if _skip(rel):
            continue
        target = dest / rel
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _zip(folder: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(folder.parent).as_posix())


def build_free() -> Path:
    dest = STAGE / "teamcore-free"
    if dest.exists():
        shutil.rmtree(dest)
    _copy(dest)
    # The Free build is MongoDB only: an explicit DB_BACKEND=mongo keeps a host's stray MYSQL_* values
    # from switching it to the Premium store.
    (dest / ".env.example").write_text(FREE_ENV)
    out = OUT / "teamcore-free.zip"
    _zip(dest, out)
    return out


def build_premium() -> Path:
    dest = STAGE / "teamcore-premium"
    if dest.exists():
        shutil.rmtree(dest)
    _copy(dest)

    cfg = dest / "bot" / "config.py"
    text = cfg.read_text()
    old = 'PREMIUM_BUILD   = _bool_env("PREMIUM_BUILD", False)'
    if old not in text:
        raise SystemExit("bot/config.py changed: the PREMIUM_BUILD default line moved, update this script.")
    cfg.write_text(text.replace(old, 'PREMIUM_BUILD   = _bool_env("PREMIUM_BUILD", True)   # Premium build'))

    # The gate itself reads the environment. Default it to on in this build too, so an .env that
    # forgot PREMIUM_BUILD=1 cannot leave a paid server with locked pages and locked commands.
    gates = dest / "shared" / "premium_features.py"
    gate_text = gates.read_text()
    old_gate = 'os.getenv("PREMIUM_BUILD", "")'
    if old_gate not in gate_text:
        raise SystemExit("shared/premium_features.py changed: the PREMIUM_BUILD default moved, update this script.")
    gates.write_text(gate_text.replace(old_gate, 'os.getenv("PREMIUM_BUILD", "1")'))

    (dest / ".env.example").write_text(PREMIUM_ENV)
    (dest / "PREMIUM.md").write_text(PREMIUM_README)

    out = OUT / "teamcore-premium.zip"
    _zip(dest, out)
    return out


def main() -> None:
    free, premium = build_free(), build_premium()
    shutil.rmtree(STAGE, ignore_errors=True)
    for p in (free, premium):
        print(f"{p.relative_to(ROOT)}  {p.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
