"""utils/premium.py — Premium feature checks.

The feature catalogue lives in shared/premium_features.py so the bot and the dashboard API gate the
same things. This module only answers "is this server Premium right now?".
"""

import database as db
from config import PREMIUM_BUILD, SINGLE_GUILD_ID
from shared.premium_features import premium_state


async def is_premium_guild(guild_id: str) -> bool:
    if PREMIUM_BUILD:
        return True  # the single-server Premium build has nothing to gate
    guild = await db.get_guild(guild_id)
    if not guild or not guild.get("premium"):
        return False
    state = premium_state(guild)
    if not state["active"]:
        # Expired: clear the flag once so /premium shows the truth instead of an old date.
        await db.set_premium(guild_id, False, None)
        return False
    return True


async def get_premium_status(guild_id: str) -> dict:
    if PREMIUM_BUILD:
        return {"is_premium": True, "expires_at": None, "days_remaining": None}
    guild = await db.get_guild(guild_id)
    state = premium_state(guild)
    return {"is_premium": state["active"], "expires_at": state["expires_at"],
            "days_remaining": state["days_remaining"]}
