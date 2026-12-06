"""Build the two release zips.

  artifacts/teamcore-free.zip     — the multi-server bot. Premium features are gated per server.
  artifacts/teamcore-premium.zip  — the single-server Premium bot. Everything unlocked, one database.

The premium build is the same tree with two deliberate differences: PREMIUM_BUILD defaults to True in
bot/config.py, and .env.example carries the single-server settings. Nothing else forks, so a fix lands
in both products.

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

PREMIUM_ENV = """# ── Premium build (one Discord server, one database) ──
# Copy this file to .env and fill in the first two values.
DISCORD_BOT_TOKEN=
MONGODB_URI=
MONGODB_DB=teamcore_premium

# The single server this deployment serves. The bot leaves every other server it is in.
SINGLE_GUILD_ID=

# Everything unlocked. Set to 0 only if you want this build to read premium flags from the database.
PREMIUM_BUILD=1

# Dashboard API
DISCORD_CLIENT_ID=
DISCORD_CLIENT_SECRET=
BACKEND_URL=http://localhost:8000
FRONTEND_URL=http://localhost:5500
DATA_ENCRYPTION_KEY=
BOT_OWNER_ID=
"""

PREMIUM_README = """# TeamCore Premium — single-server build

This build serves **one Discord server** and **one MongoDB database**. Every gated feature is unlocked;
there is no upgrade prompt and nothing to purchase.

## What is different from the Free build

| | Free build | Premium build (this one) |
|---|---|---|
| Servers | many | exactly one (`SINGLE_GUILD_ID`) |
| Database | one shared database, scoped by `guild_id` | one database per customer (set `MONGODB_DB`) |
| Premium features | gated per server (`/premium`) | every feature unlocked |
| Other servers | joined normally | the bot leaves them automatically |

## Setup

1. `cp .env.example .env` and fill in `DISCORD_BOT_TOKEN`, `MONGODB_URI` and `SINGLE_GUILD_ID`.
   Give the customer their own database name in `MONGODB_DB` so their data is isolated.
2. `pip install -r requirements.txt`
3. Bot: `python bot/bot.py`
   API: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
4. Dashboard: serve `frontend/` (GitHub Pages, or set `SERVE_FRONTEND=1` on the API host).

## Notes

* If `SINGLE_GUILD_ID` is empty the bot logs a warning and stays in every server it joins — set it.
* `/premium` in this build reports "Premium build — every feature unlocked".
* The dashboard marks the server **Premium** in the sidebar and all pages open.
* The weekly Records digest, the casino, backups, export and the Records parser are all on by default.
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
