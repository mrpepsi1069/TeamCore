# Database backends

TeamCore stores its documents through one small API (`find`, `update_one`, `aggregate`, …). Two
backends implement it:

| Backend | Selected by | Used by |
|---|---|---|
| MongoDB (Motor / PyMongo async) | default | the Free multi-server build |
| MariaDB / MySQL (one database) | `DB_BACKEND=mysql` or a `MYSQL_HOST` | the Premium single-server build on hosts such as Voltra |

The switch is at runtime: `database/sqlstore.py` is the MariaDB store, and
`database/__init__.py` / `backend/db.py` pick it when the environment asks for MySQL. No cog, route
or query knows which backend is running.

## Settings

```bash
DB_BACKEND=mysql          # optional: a MYSQL_HOST also selects MySQL on its own
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_DB=teamcore
MYSQL_USER=teamcore
MYSQL_PASSWORD=…
# or one URL instead of the five values:
DATABASE_URL=mysql://user:password@host:3306/database
```

The bot and the dashboard API must use the **same** database. If the host only accepts MySQL
connections from its own machine, run the API on that machine too (a VPS) — the API cannot read a
database it cannot reach.

The user needs `CREATE`, `SELECT`, `INSERT`, `UPDATE`, `DELETE` on that one database. The store
creates three tables on first start and never creates or drops a database:

| Table | Holds |
|---|---|
| `tc_docs` | every document: `coll`, `id`, `guild`, `data` (JSON), `seq` (insertion order) |
| `tc_indexes` | the index declarations `create_index` was asked for |
| `tc_unique` | the keys of every unique index, enforced on write |

## What is stored

One row per document, JSON in `data`. Datetimes and ObjectIds keep their type across the round
trip (`{"$date": …}`, `{"$oid": …}`), so `expires_at <= now()` and `str(_id)` behave as they do on
Mongo. Ids are 24 hex characters, so `ObjectId(str(id))` keeps working.

Queries are matched in Python after a narrow SQL read (`coll`, plus `guild` when the filter names a
server; rows with no guild are always read). Aggregation stages the app uses (`$match`, `$group`,
`$sort`, `$limit`, `$skip`, `$project`, `$unwind`, `$count`) are implemented in
`database/sqlstore.py`. An unsupported operator or stage raises `NotImplementedError` with its name
instead of returning wrong data.

## Limits you should know

* **One database, one server.** A Premium deployment serves one Discord server, so the row counts
  stay small. Do not point two customers at one `MYSQL_DB`.
* **No Mongo TTL indexes.** Sessions, OAuth states and bot jobs carry an `expires_at` and are
  ignored once expired; rows are not deleted in the background. They can be cleared by hand with
  `DELETE FROM tc_docs WHERE coll='sessions' AND …` if a database grows for years.
* **Queries read per collection.** Every read loads the matching guild's documents for that
  collection, then filters, sorts and paginates in Python. That is fast for one server's teams,
  matches and members. A collection with hundreds of thousands of stat sheets is not what this
  backend is built for.
* **Writes are transactional.** `find_one_and_update` locks its row (`FOR UPDATE`), so `/daily`,
  `/pay` and the casino keep their exactly-once rules on MySQL as well as on Mongo.
* **Unique keys live in `tc_unique`.** A duplicate raises PyMongo's `DuplicateKeyError` (code 11000),
  which the existing code already catches.
* **Backups are yours.** `mysqldump` the one database, not the whole server.

## Checking a deployment

* `GET /health/db` on the API answers `backend: "mysql"`, the database name, a host hint and how many
  servers the bot has synced.
* The bot prints `✅ MariaDB connected` with the server version at startup, or stops with the values
  to check if it cannot connect.
* `scripts/check_mariadb.py` is a development test for the store; it is not shipped in the zips.

## Moving data from Mongo to MySQL

There is no copy tool in the release. A Premium deployment starts with an empty database; the first
`/setup`, roster and match in the new server create everything. To keep old data, export it (Data
export) and import it into the new deployment, or ask for a copy script.
