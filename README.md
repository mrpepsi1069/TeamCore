# TeamCore

Discord bot (`/bot`) + web dashboard (`/frontend`, `/backend`) for league and community management, sharing one database.

* **Docs:** [Architecture & security](docs/ARCHITECTURE.md) · [Setup](docs/SETUP.md) · [Deployment](docs/DEPLOYMENT.md) · [Feature coverage](docs/COVERAGE.md) · [Bot commands](docs/BOT.md) · [Database backends](docs/DATABASE.md)
* **Quick start:** see `docs/SETUP.md` → section 4.
* **Never commit `.env`** (it is in `.gitignore`). Secrets live only in your hosts' environment variables.

## Free vs Premium

One codebase, two releases. The feature split lives in `shared/premium_features.py`, and both the bot
and the API read it — a gated command raises the same message a gated dashboard page gets.

| | Free (multi-server) | Premium (single-server) |
|---|---|---|
| Servers | many, one shared database scoped by `guild_id` | exactly one, one database per customer |
| Database | MongoDB (set explicitly in its `.env`) | **one MariaDB/MySQL database** (`DB_BACKEND=mysql`) |
| Gated features | Football Fusion report parsing, digest, countdowns, stats channels, activity, member growth, backups, export, casino, workflows, scheduling, league ops, bulk DM | everything unlocked |
| Upgrade | `/premium` per server | none needed |

Build both zips with:

```bash
python scripts/build_release.py     # artifacts/teamcore-free.zip, artifacts/teamcore-premium.zip
```

The Premium zip sets `PREMIUM_BUILD=1` and refuses every server except `SINGLE_GUILD_ID`.
