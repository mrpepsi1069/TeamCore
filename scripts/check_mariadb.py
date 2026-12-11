"""scripts/check_mariadb.py — prove the MariaDB store against a real database.

Not part of the release. It connects with the MYSQL_* / DB_BACKEND environment, then exercises the
parts of Mongo behaviour the app relies on: unique keys, upserts, $inc / $push / $pull, sorting,
pagination, projections, $in / $ne / $nin / $regex / $type / $exists, aggregation (group, $sum,
$max, $cond), the Cash ledger's duplicate-transaction guard, and the API's own routes through
httpx (including the Premium 402 gate).

Run on a throwaway database:

    DB_BACKEND=mysql MYSQL_HOST=127.0.0.1 MYSQL_PORT=3307 MYSQL_USER=root \
    MYSQL_DB=teamcore_test .venv/bin/python scripts/check_mariadb.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_ENCRYPTION_KEY", "")
if not os.environ["DATA_ENCRYPTION_KEY"]:
    from cryptography.fernet import Fernet

    os.environ["DATA_ENCRYPTION_KEY"] = Fernet.generate_key().decode()

FAILS: list[str] = []


def ok(label: str, condition, detail: str = "") -> None:
    print(("PASS  " if condition else "FAIL  ") + label + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILS.append(label)


async def main() -> int:
    from pymongo.errors import DuplicateKeyError

    from shared.dbconfig import mysql_config
    from shared.security import hash_token
    from database.schema import apply_indexes
    import backend.db as bdb
    import database as db
    from database import economy as E
    from database import teams as T

    # Fresh tables each run: the checks assume an empty server.
    import aiomysql

    cfg = mysql_config()
    conn = await aiomysql.connect(host=cfg["host"], port=int(cfg["port"]), user=cfg["user"],
                                  password=cfg["password"] or "", db=cfg["database"], autocommit=True)
    async with conn.cursor() as cur:
        for table in ("tc_docs", "tc_unique", "tc_indexes"):
            await cur.execute(f"DROP TABLE IF EXISTS {table}")
    conn.close()

    # Both processes are started on purpose: the bot's `database` module and the API's `backend.db`
    # each hold their own pool, and both must talk to the same MariaDB database.
    ok("bot connects to MariaDB", await db.initialize() is True)
    await bdb.connect()
    store = bdb.db()
    ok("backend is mysql", getattr(store, "backend", None) == "mysql")
    ok("indexes apply cleanly", await apply_indexes(store) == [])

    gid = "111111111111111111"
    other = "222222222222222222"
    now = datetime.now(timezone.utc)

    # guild + premium flag
    await db.create_guild(gid, "Test Server")
    await db.set_premium(gid, True, None)
    guild = await db.get_guild(gid)
    ok("guild upsert + read", guild and guild["guild_name"] == "Test Server" and guild["premium"] is True)
    ok("guild stores setup flags", guild.get("setup_completed") is False)

    # teams, records, roster, history
    home = await T.create_team(store, gid, "Alpha", "Premier")
    away = await T.create_team(store, gid, "Beta", "Premier")
    ok("team ids auto-increment", (home["team_id"], away["team_id"]) == (1, 2), str(home["team_id"]))
    try:
        await store.teams.insert_one({"guild_id": gid, "name_lower": "alpha"})
        ok("unique team name is enforced", False, "insert was accepted")
    except DuplicateKeyError:
        ok("unique team name is enforced", True)

    bumped = await T.bump(store, gid, home, "wins", 1, "match win", "actor", "note")
    ok("$inc updates the record", bumped["wins"] == 1)
    ok("history is written", len(await store.team_history.find({"guild_id": gid}).to_list(None)) >= 2)

    await T.add_roster_member(store, gid, home, "9001", "Player One", "QB", 7)
    try:
        await T.add_roster_member(store, gid, home, "9002", "Player Two", "RB", 7)
        ok("jersey is unique per team", False, "duplicate jersey accepted")
    except T.TeamError:
        ok("jersey is unique per team", True)

    # matches, projections, $type and $regex filters, sorting
    ff = {"game": "Football Fusion", "season": "S2", "week": 2,
          "players": [{"user_id": "9001", "name": "Player One", "pass_yards": 210}]}
    match, _ = await T.log_match(store, gid, home, away, 27, 25, "Premier", played_at=now, ff=ff, apply_record=False)
    found = await store.matches.find({"guild_id": gid, "ff": {"$type": "object"}}).to_list(None)
    ok("$type object finds the stat sheet", len(found) == 1)
    by_regex = await store.matches.find({"guild_id": gid, "competition": {"$regex": "^prem", "$options": "i"}}).to_list(None)
    ok("$regex + $options", len(by_regex) == 1)
    proj = await store.matches.find_one({"guild_id": gid}, {"home_score": 1})
    ok("projection keeps the asked field and _id", set(proj) == {"_id", "home_score"}, str(proj))
    ok("datetime survives the round trip", isinstance(found[0]["played_at"], datetime))
    ok("nested stat sheet survives", found[0]["ff"]["players"][0]["pass_yards"] == 210)

    # sorting, skip, limit, distinct
    for pid in range(1, 6):
        await store.polls.insert_one({"guild_id": gid, "poll_id": pid, "question": f"Q{pid}"})
    page = await store.polls.find({"guild_id": gid}).sort("poll_id", -1).skip(1).limit(2).to_list(None)
    ok("sort + skip + limit", [p["poll_id"] for p in page] == [4, 3], str([p["poll_id"] for p in page]))
    ok("distinct", sorted(await store.polls.distinct("poll_id", {"guild_id": gid})) == [1, 2, 3, 4, 5])
    ok("$in", len(await store.polls.find({"guild_id": gid, "poll_id": {"$in": [2, 4]}}).to_list(None)) == 2)
    ok("$ne", len(await store.polls.find({"guild_id": gid, "poll_id": {"$ne": 1}}).to_list(None)) == 4)
    ok("$exists", len(await store.polls.find({"guild_id": gid, "missing": {"$exists": False}}).to_list(None)) == 5)
    await store.polls.delete_many({"guild_id": gid, "poll_id": {"$nin": [1, 5]}})
    ok("$nin delete", len(await store.polls.find({"guild_id": gid}).to_list(None)) == 2)

    # counters (find_one_and_update $inc, upsert)
    seq = [await db.next_seq(gid, "poll"), await db.next_seq(gid, "poll")]
    ok("next_seq is an atomic counter", seq == [1, 2], str(seq))

    # $or, $each, replace_one, bulk_write (the shapes dashboard_bridge and resources use)
    await store.leagues.insert_one({"guild_id": gid, "league_name": "Premier League", "league_abbr": "PL"})
    by_abbr = await store.leagues.find({"guild_id": gid, "$or": [
        {"league_abbr": "PL"}, {"league_name": {"$regex": "^premier league$", "$options": "i"}}]}).to_list(None)
    ok("$or with regex branch", len(by_abbr) == 1)
    await store.giveaways.insert_one({"guild_id": gid, "giveaway_id": 1, "reroll_winners": []})
    await store.giveaways.update_one({"guild_id": gid, "giveaway_id": 1},
                                     {"$push": {"reroll_winners": {"$each": ["9001", "9002"]}}})
    gw = await store.giveaways.find_one({"guild_id": gid, "giveaway_id": 1})
    ok("$push with $each", gw["reroll_winners"] == ["9001", "9002"], str(gw["reroll_winners"]))
    await store.servers.replace_one({"guild_id": gid}, {"guild_id": gid, "name": "Test Server", "heartbeat": now}, upsert=True)
    again = await store.servers.replace_one({"guild_id": gid}, {"guild_id": gid, "name": "Renamed", "heartbeat": now}, upsert=True)
    ok("replace_one upsert updates in place", again.matched_count == 1 and
       (await store.servers.find_one({"guild_id": gid}))["name"] == "Renamed")

    from pymongo import ReplaceOne

    await store.members.bulk_write([
        ReplaceOne({"guild_id": gid, "user_id": str(8000 + i)}, {"guild_id": gid, "user_id": str(8000 + i), "username": f"M{i}"}, upsert=True)
        for i in range(3)], ordered=False)
    ok("bulk_write ReplaceOne upsert", await store.members.count_documents({"guild_id": gid}) == 3)

    # array updates
    await store.depth_charts.insert_one({"guildId": gid, "abbreviation": "ALP", "players": []})
    await store.depth_charts.update_one({"guildId": gid, "abbreviation": "ALP"}, {"$push": {"players": {"userId": "9001"}}})
    await store.depth_charts.update_one({"guildId": gid, "abbreviation": "ALP"}, {"$push": {"players": {"userId": "9002"}}})
    dc = await store.depth_charts.find_one({"guildId": gid, "abbreviation": "ALP"})
    ok("$push to an array", len(dc["players"]) == 2)
    await store.depth_charts.update_one({"guildId": gid, "abbreviation": "ALP"}, {"$pull": {"players": {"userId": "9001"}}})
    dc = await store.depth_charts.find_one({"guildId": gid, "abbreviation": "ALP"})
    ok("$pull from an array", dc["players"] == [{"userId": "9002"}], str(dc["players"]))
    ok("dotted path filter reaches array items",
       (await store.depth_charts.find_one({"players.userId": "9002"})) is not None)

    # config upsert + unset
    await db.set_guild_config(gid, {"timezone": "UTC", "results_channel": "123"})
    await db.set_guild_config(gid, {"results_channel": None})
    cfg = await db.get_guild_config(gid)
    ok("$unset on config", "results_channel" not in cfg and cfg["timezone"] == "UTC", str(cfg))

    # sessions + $in across server ids
    token = "session-token-for-test"
    await store.sessions.insert_one({"token_hash": hash_token(token), "user_id": "5000",
                                     "guilds": [{"id": gid, "owner": True}],
                                     "expires_at": now + timedelta(days=1)})
    sess = await store.sessions.find_one({"token_hash": hash_token(token)})
    ok("session lookup by hashed token", sess is not None)
    ok("datetime comparison in a filter",
       len(await store.sessions.find({"expires_at": {"$lte": now - timedelta(days=1)}}).to_list(None)) == 0)
    await db.create_guild(other, "Other Server")
    ok("$in over int and str guild ids",
       len(await store.guilds.find({"guild_id": {"$in": [gid, int(other)]}}).to_list(None)) == 1)

    # Cash: starting balance, transfer, duplicate guard, daily, casino, aggregates
    account = await E.ensure_account(store, gid, "9001")
    ok("starting Cash is $5,000", int(account["balance"]) == 5000, str(account["balance"]))
    await E.ensure_account(store, gid, "9002")
    moved = await E.transfer(store, gid, "9001", "9002", 1200, "req-1")
    ok("transfer moves Cash", (moved["sender_balance"], moved["recipient_balance"]) == (3800, 6200), str(moved))
    try:
        await E.transfer(store, gid, "9001", "9002", 1200, "req-1")
        ok("a repeated transfer cannot pay twice", False, "second transfer succeeded")
    except E.DuplicateTransaction:
        ok("a repeated transfer cannot pay twice", True)
    try:
        await E.transfer(store, gid, "9001", "9002", 10 ** 9, "req-2")
        ok("an overdraft is refused", False, "overdraft succeeded")
    except E.InsufficientCash:
        ok("an overdraft is refused", True)
    first = await E.claim_daily(store, gid, "9001")
    second = await E.claim_daily(store, gid, "9001")
    ok("/daily pays once", first["claimed"] is True and second["claimed"] is False)
    game = await E.open_game(store, gid, "9002", "coinflip", 500)
    settled = await E.settle_game(store, game["game_id"], gid, "9002", True, 900, "won")
    again = await E.settle_game(store, game["game_id"], gid, "9002", True, 900, "won")
    ok("a casino round settles once", settled is not None and again is None)

    health = await E.health(store, gid)
    ok("economy aggregate: supply", health["supply"]["total"] > 0, str(health["supply"]["total"]))
    ok("economy aggregate: flows", any(f["kind"] == "daily" for f in health["flows"]["sources"]))
    ok("economy aggregate: RTP", health["games"] and health["games"][0]["wagered"] == 500, str(health["games"]))
    board = await E.global_leaderboard(store, 5)
    ok("global leaderboard groups by user", len(board) >= 2, str(board))

    # activity aggregation (group + $sum + $max + $cond in economy already covered)
    for day, count in (("2026-12-01", 3), ("2026-12-02", 5), ("2026-12-03", 2)):
        await store.activity_daily.insert_one({"guild_id": gid, "user_id": "9001", "user_name": "Player One",
                                               "date": day, "count": count})
    top = await (await store.activity_daily.aggregate([
        {"$match": {"guild_id": gid}},
        {"$group": {"_id": "$user_id", "count": {"$sum": "$count"}, "name": {"$max": "$user_name"}}},
        {"$sort": {"count": -1}}, {"$limit": 5}])).to_list(None)
    ok("activity aggregate", top and top[0]["count"] == 10 and top[0]["name"] == "Player One", str(top))
    daily = await (await store.activity_daily.aggregate([
        {"$group": {"_id": "$date", "count": {"$sum": "$count"}}}, {"$sort": {"_id": 1}}])).to_list(None)
    ok("daily aggregate is sorted", [r["_id"] for r in daily] == ["2026-12-01", "2026-12-02", "2026-12-03"], str(daily))

    # API through the app itself
    from httpx import ASGITransport, AsyncClient

    from backend.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        meta = await client.get("/api/meta")
        ok("/api/meta", meta.status_code == 200, str(meta.status_code))
        health_db = await client.get("/health/db")
        ok("/health/db reports mysql", health_db.status_code == 200 and health_db.json()["backend"] == "mysql",
           health_db.text[:120])

        await store.users.insert_one({"user_id": "5000", "username": "Tester"})
        # the `servers` document for this guild already exists (replace_one upsert above)

        headers = {"Authorization": f"Bearer {token}"}
        overview = await client.get(f"/api/guilds/{gid}/overview", headers=headers)
        ok("authenticated overview reads the store", overview.status_code == 200, overview.text[:200])

        premium_activity = await client.get(f"/api/guilds/{gid}/activity", headers=headers)
        ok("premium route works while Premium is active", premium_activity.status_code == 200,
           f"{premium_activity.status_code} {premium_activity.text[:160]}")

        await db.set_premium(gid, False, None)
        locked = await client.get(f"/api/guilds/{gid}/activity", headers=headers)
        body = locked.json() if locked.headers.get("content-type", "").startswith("application/json") else {}
        detail = body.get("detail") if isinstance(body, dict) else {}
        ok("free guild gets 402 premium_required",
           locked.status_code == 402 and isinstance(detail, dict) and detail.get("code") == "premium_required",
           f"{locked.status_code} {locked.text[:160]}")

    await bdb.close()
    print()
    if FAILS:
        print(f"{len(FAILS)} FAILED: " + "; ".join(FAILS))
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
