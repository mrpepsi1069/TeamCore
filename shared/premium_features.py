"""shared/premium_features.py — the one place that decides what is free and what needs Premium.

Both the bot (command gating) and the dashboard API (route + resource gating) import this, so the
two can never disagree about what a free server gets. No database, discord or web-framework imports.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

FREE = "free"
PREMIUM = "premium"

# `premium_bots.json` (repo root) lists the servers that are Premium, keyed by the server (guild) ID:
#     [{"guild_id": "123456789012345678", "name": "TeamCore Premium", "premium": true}]
# The server ID is the only key. `name` is display text for the dashboard's server card, and the bot prints a
# double-check when it differs from its own Discord name. The name never unlocks anything.
PREMIUM_FILE = Path(__file__).resolve().parent.parent / "premium_bots.json"
_servers_cache: list[dict] | None = None


def known_servers() -> list[dict]:
    """Servers from premium_bots.json: [{guild_id, name, premium}]. A missing or broken file means an empty list."""
    global _servers_cache
    if _servers_cache is not None:
        return _servers_cache
    try:
        raw = json.loads(PREMIUM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = []
    servers = []
    for b in raw if isinstance(raw, list) else []:
        if not isinstance(b, dict):
            continue
        # `guild_id` is the current key; `id` is accepted from the earlier file format, so an entry keeps
        # working after the switch to server IDs.
        guild_id = str(b.get("guild_id") or b.get("id") or "").strip()
        name = str(b.get("name") or "").strip()
        if guild_id or name:
            servers.append({"guild_id": guild_id, "name": name, "premium": bool(b.get("premium", True))})
    _servers_cache = servers
    return servers


def premium_server(guild_id: str | int | None) -> dict | None:
    """The premium entry whose server (guild) ID matches, or None.

    Only the server ID is matched: the entry's `name` is display text and can never unlock a server.
    """
    key = str(guild_id or "").strip()
    if not key:
        return None
    for s in known_servers():
        if s["premium"] and s["guild_id"] == key:
            return s
    return None


def is_listed_server(guild_id: str | int | None) -> bool:
    """True when this server's (guild) ID is listed in premium_bots.json."""
    return premium_server(guild_id) is not None


def premium_by_bot(server: dict | None) -> bool:
    """True when the Premium build runs in this server.

    The bot publishes `premium_build: true` into every `servers` document it writes (and into the `_bot`
    heartbeat) when it runs the Premium build, so a paid deployment stays unlocked even before its server ID
    is added to the file. The bot's name is never checked.
    """
    return bool(server and server.get("premium_build"))


def unlocked_state() -> dict:
    """The premium block for a server that is unlocked by its bot (not by a dated grant)."""
    return {"active": True, "build": True, "expires_at": None, "days_remaining": None, "grace": False}


# key -> (label, tier, blurb). The dashboard serves this to the browser so the lock badges and the
# upgrade panel explain the same thing the API enforces.
FEATURES: dict[str, tuple[str, str, str]] = {
    "records": ("Records & stat sheets", PREMIUM,
                "Football Fusion report parsing, per-player totals, season/week/team slices and player game logs."),
    "records_digest": ("Weekly Records digest", PREMIUM,
                       "The automatic Monday leaders post, and /records post on demand."),
    "countdowns": ("Countdowns", PREMIUM,
                   "Live-ticking countdown messages that the bot edits every minute."),
    "stats_channels": ("Statistics voice channels", PREMIUM,
                       "Locked voice channels the bot renames on a loop."),
    "activity": ("Member activity tracking", PREMIUM,
                 "Opt-in activity tracking, activity leaderboards and /activitycheck."),
    "memberstats": ("Member growth", PREMIUM,
                    "Hourly snapshots, growth charts and the daily member report."),
    "backups": ("Backups & restore", PREMIUM,
                "Save and restore roles, channels and permissions."),
    "export": ("Data export", PREMIUM,
               "Download this server's data as JSON or zipped CSV."),
    "economy": ("Cash casino", PREMIUM,
                "Casino games and the Economy report. /balance, /pay and /daily stay free."),
    "automation": ("Automation workflows", PREMIUM,
                   "Join/leave triggers that send a message, add a role or DM a member."),
    "scheduled_messages": ("Scheduled messages & reminders", PREMIUM,
                           "Once/daily/weekly messages and reminders sent by the bot."),
    "league_ops": ("League operations", PREMIUM,
                   "Player profiles, tryouts, scouting, awards, hall of fame, staff shifts, "
                   "staff reports and appeals."),
    "bulk_dm": ("DM every member", PREMIUM,
                "/dmmembers — mass DMs to a role."),
}

# Bot: command name (or group root) -> feature key. A group gates all of its subcommands.
# Everything not listed here is free.
PREMIUM_COMMANDS: dict[str, str] = {
    "records": "records_digest",      # /records post, /records digest
    "countdown": "countdowns",        # /countdown create|edit|delete|list
    "stats": "stats_channels",        # /stats setup|add|remove|config|update
    "activity": "activity",
    "memberstats": "memberstats",
    "backup": "backups",
    "casino": "economy",
    "award": "league_ops",
    "award-remove": "league_ops",
    "ring-add": "league_ops",
    "ring-remove": "league_ops",
    "dmmembers": "bulk_dm",
}

# Dashboard: generic resource key -> feature key (resources.py CRUD).
PREMIUM_RESOURCES: dict[str, str] = {
    "countdowns": "countdowns",
    "stats_channels": "stats_channels",
    "workflows": "automation",
    "webhooks": "automation",
    "scheduled_messages": "scheduled_messages",
    "reminders": "scheduled_messages",
    "player_profiles": "league_ops",
    "tryouts": "league_ops",
    "awards": "league_ops",
    "scouting_reports": "league_ops",
    "hall_of_fame": "league_ops",
    "staff_shifts": "league_ops",
    "staff_reports": "league_ops",
    "appeals": "league_ops",
}

def is_premium_build() -> bool:
    """True in the single-server Premium build, where every feature is unlocked."""
    return str(os.getenv("PREMIUM_BUILD", "")).strip().lower() in ("1", "true", "yes", "on")


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _grace_deadline() -> datetime | None:
    """`PREMIUM_GRACE_UNTIL` (ISO date or datetime, UTC) — a launch window where every server counts as Premium.

    Set it while rolling the split out so a deploy doesn't switch off features servers already use; unset it
    (or let the date pass) and the gates apply. Unset means off, so the default changes nothing.
    """
    raw = str(os.getenv("PREMIUM_GRACE_UNTIL", "")).strip()
    if not raw:
        return None
    try:
        return _aware(datetime.fromisoformat(raw.replace("Z", "+00:00")))
    except ValueError:
        return None


def premium_state(doc: dict | None, now: datetime | None = None) -> dict:
    """Normalise a `guilds` document into the premium block both the bot and the API report.

    `active` is what every gate checks. The Premium build reports active with `build: True` so a
    single-server deployment never needs a row in the database to work. `grace` is True while the launch
    window is still open, so the bot and the dashboard can say why a server is unlocked.
    """
    if is_premium_build():
        return unlocked_state()
    now = now or datetime.now(timezone.utc)
    if doc and doc.get("premium"):
        expires = _aware(doc.get("premium_expires_at"))
        if not expires:
            return {"active": True, "build": False, "expires_at": None, "days_remaining": None, "grace": False}
        if expires > now:
            return {"active": True, "build": False, "expires_at": expires,
                    "days_remaining": max((expires - now).days, 0), "grace": False}
    grace = _grace_deadline()
    if grace and now < grace:
        return {"active": True, "build": False, "expires_at": grace,
                "days_remaining": max((grace - now).days, 0), "grace": True}
    if doc and doc.get("premium"):
        # A grant that ran out — keep its date so /premium can say when it ended.
        return {"active": False, "build": False, "expires_at": _aware(doc.get("premium_expires_at")),
                "days_remaining": 0, "grace": False}
    return {"active": False, "build": False, "expires_at": None, "days_remaining": None, "grace": False}


def feature_label(key: str) -> str:
    return FEATURES.get(key, (key.replace("_", " ").title(), FREE, ""))[0]


def catalogue() -> list[dict]:
    """What the dashboard's upgrade panel lists (labels + blurbs, no internals)."""
    return [{"key": k, "label": v[0], "tier": v[1], "blurb": v[2]} for k, v in FEATURES.items()]
