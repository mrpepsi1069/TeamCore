"""config.py — Bot-wide constants and settings."""

import os

from dotenv import load_dotenv

load_dotenv()  # safe to call more than once; makes env vars available at import time


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _bool_env(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


# ── Hard-coded IDs (previously scattered across 6 files) ─────────────────────
# Override any of these with an environment variable; defaults keep the old behaviour.
OWNER_ID              = _int_env("BOT_OWNER_ID", _int_env("OWNER_ID", 1314823988253560852))  # /cash + owner tools
SUGGESTION_CHANNEL_ID = _int_env("SUGGESTION_CHANNEL_ID", 1466284506385219686)
LOG_GUILD_ID          = _int_env("LOG_GUILD_ID",          1575685125516296194)
TEMPLATE_GUILD_ID     = _int_env("TEMPLATE_GUILD_ID",     1487243792917463072)

# Private logging channels, addressed by ID so renaming them in Discord keeps them working.
LOG_JOINS_CHANNEL_ID  = _int_env("LOG_JOINS_CHANNEL_ID",  1575685127361527958)
LOG_LEAVES_CHANNEL_ID = _int_env("LOG_LEAVES_CHANNEL_ID", 1575685127361527959)
LOG_ERRORS_CHANNEL_ID = _int_env("LOG_ERRORS_CHANNEL_ID", 1575685127361527960)

SUPPORT_SERVER_URL = os.getenv("SUPPORT_SERVER_URL", "https://discord.gg/3cWdPsCPC8")
# Where the dashboard lives. Hard-coded, so /dashboard is the same link on every install and after
# every restart. It does not read FRONTEND_URL: a stale host value can then never show up again.
DASHBOARD_URL = "https://mrpepsi1069.github.io/TeamCore/dashboard"

# Permissions the bot actually needs, instead of requesting Administrator (8):
# create invites, kick, ban, manage channels, manage server, add reactions, view
# channels, send messages, manage messages, embed links, read history, mention
# everyone/roles, external emoji, mute members, manage roles, moderate members.
INVITE_PERMISSIONS = 1099784744055

COLORS = {
    "primary": 0x5865F2,   # Discord blurple
    "success": 0x57F287,   # Green
    "error":   0xED4245,   # Red
    "warning": 0xFEE75C,   # Yellow
    "gold":    0xFFD700,
}

EMOJIS = {
    "ring":   "\U0001F48D",
    "trophy": "\U0001F3C6",
    "check":  "\u2705",
    "cross":  "\u274C",
}

# ── Premium ──────────────────────────────────────────────────────────────────
# PREMIUM_BUILD turns this copy into the single-server Premium build: every gated feature is
# unlocked and the bot refuses servers other than SINGLE_GUILD_ID.
PREMIUM_BUILD   = _bool_env("PREMIUM_BUILD", False)
SINGLE_GUILD_ID = _int_env("SINGLE_GUILD_ID", 0)

PREMIUM = {
    "price":    3.99,       # 1 month, USD
    "currency": "USD",
    # (name, price, how it is billed) — shown by /premium and on the dashboard
    "plans": [
        ("Monthly", "$3.99", "Billed monthly."),
        ("6 Months", "$14.99", "Billed every 6 months."),
        ("Yearly", "$19.99", "Billed annually."),
        ("Lifetime", "$29.99", "Bot license — switch bots any time. No refunds."),
    ],
    "command_price": 1.49,   # per extra custom command, USD
    "features": [
        "Football Fusion report parsing + Records",
        "Automatic weekly leaders digest",
        "Countdowns and statistics voice channels",
        "Member activity and growth tracking",
        "Cash casino and the Economy report",
        "Backups, restore and data export",
        "Scheduled messages, reminders and workflows",
        "League operations: awards, tryouts, scouting, hall of fame",
        "Priority support",
    ],
}
