"""shared/dbconfig.py — which database backend this process uses, and how to reach it.

MongoDB is the default: it is what the free multi-server build runs on. MariaDB/MySQL is opt-in and
is what the single-server Premium build uses on hosts that give one MySQL database (for example a
game panel such as Voltra).

`DB_BACKEND` decides explicitly (`mongo` or `mysql`). If it is unset, setting `MYSQL_HOST` (or a
`mysql://` URL) selects MySQL, so a deployment cannot point at a MySQL host and silently keep talking
to Mongo. No secrets are logged.
"""

from __future__ import annotations

import os
from urllib.parse import unquote, urlparse

BACKENDS = ("mongo", "mysql")


def _env(name: str, default: str = "") -> str:
    return str(os.getenv(name, default) or "").strip()


def mysql_url() -> str:
    """A `mysql://` URL from MYSQL_URL or DATABASE_URL, if one is configured."""
    for name in ("MYSQL_URL", "MYSQL_URI", "DATABASE_URL"):
        raw = _env(name)
        if raw.lower().startswith(("mysql://", "mariadb://")):
            return raw
    return ""


def backend_name() -> str:
    """`mongo` or `mysql`. An explicit DB_BACKEND wins; otherwise a MySQL host means MySQL."""
    explicit = _env("DB_BACKEND").lower()
    if explicit in ("mysql", "mariadb"):
        return "mysql"
    if explicit in ("mongo", "mongodb"):
        return "mongo"
    if _env("MYSQL_HOST") or mysql_url():
        return "mysql"
    return "mongo"


def mysql_config() -> dict:
    """Connection settings for the MariaDB store.

    Either one URL in MYSQL_URL/DATABASE_URL, or the five separate values a game panel shows
    (host, port, database, username, password). The separate values win when both are present.
    """
    cfg = {
        "host": _env("MYSQL_HOST", "127.0.0.1"),
        "port": int(_env("MYSQL_PORT", "3306") or 3306),
        "user": _env("MYSQL_USER", "root"),
        "password": _env("MYSQL_PASSWORD"),
        "database": _env("MYSQL_DB") or _env("MYSQL_DATABASE") or "teamcore",
    }
    url = mysql_url()
    if url:
        u = urlparse(url)
        if not _env("MYSQL_HOST"):
            cfg["host"] = u.hostname or cfg["host"]
        if not _env("MYSQL_PORT") and u.port:
            cfg["port"] = u.port
        if not _env("MYSQL_USER") and u.username:
            cfg["user"] = unquote(u.username)
        if not _env("MYSQL_PASSWORD") and u.password:
            cfg["password"] = unquote(u.password)
        if not (_env("MYSQL_DB") or _env("MYSQL_DATABASE")) and u.path.strip("/"):
            cfg["database"] = u.path.strip("/")
    return cfg


def describe() -> str:
    """One safe line for startup logs: never includes the password."""
    if backend_name() == "mysql":
        c = mysql_config()
        return f"mysql {c['user']}@{c['host']}:{c['port']}/{c['database']}"
    return "mongodb"
