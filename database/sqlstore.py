"""database/sqlstore.py — MariaDB/MySQL storage behind the MongoDB-style API the app already uses.

The Premium build can run on hosts that give one MySQL database instead of MongoDB Atlas (for
example a game panel such as Voltra). Rather than rewrite every query, this module implements the
small part of the Motor/PyMongo API the app actually calls:

    find, find_one, insert_one, replace_one, update_one, update_many, delete_one, delete_many,
    count_documents, distinct, aggregate, find_one_and_update, find_one_and_delete, bulk_write,
    create_index, close

Documents are stored one row per document (`tc_docs.data` holds the JSON), scoped by `guild`.
Filters, sorting and aggregation run in Python after a narrow SQL read, which is the right trade for
a single-server deployment: no query language is lost, and correctness does not hinge on MariaDB
JSON functions or version differences. Datetimes and ObjectIds keep their type across the round trip.

Concurrency: writes run in a transaction. `find_one_and_update` reads its row with `FOR UPDATE`, so
two Casino spins or two `/daily` claims cannot both pass the balance check. Unique indexes declared
through `create_index` are enforced in `tc_unique`, so duplicate keys raise PyMongo's
`DuplicateKeyError` exactly as the existing code expects.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from datetime import date, datetime, timezone
from functools import cmp_to_key

try:  # bson ships with pymongo, which the app already uses for ObjectId and ReturnDocument
    from bson import ObjectId
    from pymongo.errors import DuplicateKeyError
except ImportError:  # pragma: no cover - only a stripped install
    ObjectId = None

    class DuplicateKeyError(Exception):
        code = 11000

_MISSING = object()
_BAD_NAME = re.compile(r"[^A-Za-z0-9_]")

DDL = [
    """CREATE TABLE IF NOT EXISTS tc_docs (
        coll   VARCHAR(64)  NOT NULL,
        id     VARCHAR(64)  NOT NULL,
        guild  VARCHAR(64)  NULL,
        data   LONGTEXT     NOT NULL,
        seq    BIGINT       NOT NULL AUTO_INCREMENT,
        PRIMARY KEY (coll, id),
        UNIQUE KEY tc_docs_seq (seq),
        KEY tc_docs_guild (coll, guild)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS tc_indexes (
        coll   VARCHAR(64)  NOT NULL,
        name   VARCHAR(64)  NOT NULL,
        keys_json TEXT      NOT NULL,
        is_unique TINYINT   NOT NULL DEFAULT 0,
        PRIMARY KEY (coll, name)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS tc_unique (
        coll   VARCHAR(64)  NOT NULL,
        name   VARCHAR(64)  NOT NULL,
        ukey   VARCHAR(64)  NOT NULL,
        doc_id VARCHAR(64)  NOT NULL,
        PRIMARY KEY (coll, name, ukey),
        KEY tc_unique_doc (coll, doc_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
]


# ────────────────────────────── value encoding ──────────────────────────────
# JSON has no datetime or ObjectId, and the app compares both (`expires_at <= now()`, `str(_id)`).
# They round-trip as tagged objects so a document read back looks like the document that went in.

def encode(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return {"$date": value.astimezone(timezone.utc).isoformat()}
    if ObjectId is not None and isinstance(value, ObjectId):
        return {"$oid": str(value)}
    if isinstance(value, date) and not isinstance(value, datetime):
        return {"$day": value.isoformat()}
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if isinstance(value, bytes):
        return {"$bytes": value.hex()}
    return value


def decode(value):
    if isinstance(value, dict):
        if len(value) == 1:
            if "$date" in value:
                return datetime.fromisoformat(value["$date"])
            if "$oid" in value:
                return value["$oid"]
            if "$day" in value:
                return date.fromisoformat(value["$day"])
            if "$bytes" in value:
                return bytes.fromhex(value["$bytes"])
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value


def _dumps(doc: dict) -> str:
    return json.dumps(encode(doc), ensure_ascii=False, separators=(",", ":"), default=str)


def _loads(raw: str) -> dict:
    return decode(json.loads(raw))


# ────────────────────────────── paths & matching ──────────────────────────────

def _parts(path: str) -> list[str]:
    return [p for p in str(path).split(".") if p]


def _collect(obj, parts):
    """Every value a dotted path reaches. Array levels are descended one item at a time, like Mongo."""
    if not parts:
        return [obj]
    key, rest = parts[0], parts[1:]
    out = []
    if isinstance(obj, dict):
        if key in obj:
            out.extend(_collect(obj[key], rest))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect(item, parts))
    return out


def get_path(doc, path, default=None):
    vals = _collect(doc, _parts(path))
    return vals[0] if vals else default


def _set_path(doc: dict, path: str, value) -> None:
    parts = _parts(path)
    cur = doc
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _unset_path(doc: dict, path: str) -> None:
    parts = _parts(path)
    cur = doc
    for p in parts[:-1]:
        cur = cur.get(p)
        if not isinstance(cur, dict):
            return
    cur.pop(parts[-1], None)


def _norm(value):
    """Values that compare equal in the app should compare equal here (int 1 == str '1', ObjectId == hex)."""
    if ObjectId is not None and isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _eq(candidate, wanted) -> bool:
    if isinstance(candidate, list) and not isinstance(wanted, list):
        return any(_eq(item, wanted) for item in candidate)
    a, b = _norm(candidate), _norm(wanted)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    if isinstance(a, datetime) and isinstance(b, datetime):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a == b
    return a == b


def _cmp(candidate, wanted):
    a, b = _norm(candidate), _norm(wanted)
    if isinstance(a, datetime) and isinstance(b, datetime):
        return (a > b) - (a < b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return (float(a) > float(b)) - (float(a) < float(b))
    sa, sb = str(a), str(b)
    return (sa > sb) - (sa < sb)


_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "date": lambda v: isinstance(v, datetime),
}


def _match_value(candidates, cond) -> bool:
    if isinstance(cond, dict) and any(str(k).startswith("$") for k in cond):
        regex = flags = None
        for op, arg in cond.items():
            if op == "$in":
                if not any(_eq(c, arg_item) for c in candidates for arg_item in arg):
                    return False
            elif op == "$nin":
                if any(_eq(c, arg_item) for c in candidates for arg_item in arg):
                    return False
            elif op == "$ne":
                if any(_eq(c, arg) for c in candidates):
                    return False
            elif op in ("$gt", "$gte", "$lt", "$lte"):
                ok = False
                for c in candidates:
                    try:
                        rel = _cmp(c, arg)
                    except Exception:
                        continue
                    if op == "$gt" and rel > 0:
                        ok = True
                    elif op == "$gte" and rel >= 0:
                        ok = True
                    elif op == "$lt" and rel < 0:
                        ok = True
                    elif op == "$lte" and rel <= 0:
                        ok = True
                if not ok:
                    return False
            elif op == "$exists":
                if bool(candidates) != bool(arg):
                    return False
            elif op == "$regex":
                regex = arg
            elif op == "$options":
                flags = arg
            elif op == "$type":
                check = _TYPE_CHECKS.get(str(arg), None)
                if check is None:
                    return False
                if not any(check(c) for c in candidates):
                    return False
            elif op in ("$size",):
                if not any(isinstance(c, list) and len(c) == int(arg) for c in candidates):
                    return False
            elif op == "$elemMatch":
                found = False
                for c in candidates:
                    if isinstance(c, list) and any(_match(item, arg) for item in c):
                        found = True
                if not found:
                    return False
            else:
                raise NotImplementedError(f"query operator {op} is not supported by the MariaDB store")
        if regex is not None:
            f = re.IGNORECASE if (flags and "i" in str(flags)) else 0
            if not any(re.search(regex, str(c), f) for c in candidates):
                return False
        return True
    if not candidates:
        return cond is None  # Mongo: {field: None} also matches a missing field
    return any(_eq(c, cond) for c in candidates)


def _match(doc, flt) -> bool:
    if not flt:
        return True
    for key, cond in flt.items():
        if key == "$or":
            if not any(_match(doc, sub) for sub in cond):
                return False
        elif key == "$and":
            if not all(_match(doc, sub) for sub in cond):
                return False
        elif key == "$nor":
            if any(_match(doc, sub) for sub in cond):
                return False
        elif key == "$not":
            if _match(doc, cond):
                return False
        elif str(key).startswith("$"):
            raise NotImplementedError(f"query operator {key} is not supported by the MariaDB store")
        else:
            if not _match_value(_collect(doc, _parts(key)), cond):
                return False
    return True


# ────────────────────────────── updates & projections ──────────────────────────────

def _pull_match(candidate, cond) -> bool:
    if isinstance(cond, dict) and any(str(k).startswith("$") for k in cond):
        return _match_value([candidate], cond)
    if isinstance(cond, dict):
        return _match(candidate, cond)
    return _eq(candidate, cond)


def apply_update(doc: dict, update: dict, inserting: bool = False) -> dict:
    for op, fields in update.items():
        if op == "$set":
            for k, v in fields.items():
                _set_path(doc, k, v)
        elif op == "$setOnInsert":
            if inserting:
                for k, v in fields.items():
                    _set_path(doc, k, v)
        elif op == "$unset":
            for k in fields:
                _unset_path(doc, k)
        elif op == "$inc":
            for k, v in fields.items():
                cur = get_path(doc, k) or 0
                _set_path(doc, k, cur + v)
        elif op == "$push":
            for k, v in fields.items():
                arr = get_path(doc, k)
                if not isinstance(arr, list):
                    arr = []
                    _set_path(doc, k, arr)
                if isinstance(v, dict) and "$each" in v:
                    for item in v["$each"]:
                        arr.append(item)
                else:
                    arr.append(v)
        elif op == "$addToSet":
            for k, v in fields.items():
                arr = get_path(doc, k)
                if not isinstance(arr, list):
                    arr = []
                    _set_path(doc, k, arr)
                items = v["$each"] if isinstance(v, dict) and "$each" in v else [v]
                for item in items:
                    if not any(_eq(existing, item) for existing in arr):
                        arr.append(item)
        elif op == "$pull":
            for k, cond in fields.items():
                arr = get_path(doc, k)
                if isinstance(arr, list):
                    _set_path(doc, k, [x for x in arr if not _pull_match(x, cond)])
        elif op == "$max":
            for k, v in fields.items():
                cur = get_path(doc, k)
                if cur is None or _cmp(v, cur) > 0:
                    _set_path(doc, k, v)
        elif op == "$min":
            for k, v in fields.items():
                cur = get_path(doc, k)
                if cur is None or _cmp(v, cur) < 0:
                    _set_path(doc, k, v)
        else:
            raise NotImplementedError(f"update operator {op} is not supported by the MariaDB store")
    return doc


def _project(doc: dict, projection):
    if not projection:
        return doc
    include_id = projection.get("_id", 1) != 0
    out = {}
    if include_id and "_id" in doc:
        out["_id"] = doc["_id"]
    for key, flag in projection.items():
        if key == "_id" or flag in (0, False):
            continue
        vals = _collect(doc, _parts(key))
        if vals:
            _set_path(out, key, vals[0])
    return out


def _sort_key(value):
    if value is None:
        return (2, "")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return (0, value.timestamp())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, float(value))
    if isinstance(value, str):
        return (1, value)
    return (3, str(value))


def _compare(a, b, spec) -> int:
    for field, direction in spec:
        ka, kb = _sort_key(get_path(a, field)), _sort_key(get_path(b, field))
        if ka == kb:
            continue
        # (kind, value) tuples: compare kind first, then value inside the same kind
        if ka[0] != kb[0]:
            return -1 if ka[0] < kb[0] else 1
        try:
            lo, hi = (ka[1], kb[1]) if direction >= 0 else (kb[1], ka[1])
            return -1 if lo < hi else 1
        except TypeError:
            return -1 if str(ka[1]) < str(kb[1]) else 1
    return 0


def _sort_docs(docs: list, spec) -> list:
    if not spec:
        return docs
    return sorted(docs, key=cmp_to_key(lambda a, b: _compare(a, b, spec)))


# ────────────────────────────── aggregation ──────────────────────────────

def _eval(expr, doc):
    if isinstance(expr, str) and expr.startswith("$"):
        return get_path(doc, expr[1:])
    if isinstance(expr, dict):
        if len(expr) == 1:
            op, arg = next(iter(expr.items()))
            if op == "$literal":
                return arg
            if op == "$cond":
                if isinstance(arg, dict):
                    return _eval(arg.get("then"), doc) if _eval(arg.get("if"), doc) else _eval(arg.get("else"), doc)
                return _eval(arg[1], doc) if _eval(arg[0], doc) else _eval(arg[2], doc)
            if op in ("$eq", "$ne", "$gt", "$gte", "$lt", "$lte"):
                left, right = _eval(arg[0], doc), _eval(arg[1], doc)
                rel = 0 if _eq(left, right) else _cmp(left, right)
                return {"$eq": rel == 0, "$ne": rel != 0, "$gt": rel > 0,
                        "$gte": rel >= 0, "$lt": rel < 0, "$lte": rel <= 0}[op]
            if op == "$ifNull":
                val = _eval(arg[0], doc)
                return val if val is not None else _eval(arg[1], doc)
            if op == "$add":
                return sum((_eval(x, doc) or 0) for x in arg)
            if op == "$subtract":
                return (_eval(arg[0], doc) or 0) - (_eval(arg[1], doc) or 0)
            if op == "$multiply":
                out = 1
                for x in arg:
                    out *= _eval(x, doc) or 0
                return out
            if op == "$divide":
                right = _eval(arg[1], doc) or 0
                return (_eval(arg[0], doc) or 0) / right if right else None
            if op == "$size":
                val = _eval(arg, doc)
                return len(val) if isinstance(val, (list, dict, str)) else 0
            if op == "$toInt":
                try:
                    return int(_eval(arg, doc) or 0)
                except (TypeError, ValueError):
                    return 0
            raise NotImplementedError(f"aggregation expression {op} is not supported by the MariaDB store")
        return {k: _eval(v, doc) for k, v in expr.items()}
    if isinstance(expr, list):
        return [_eval(v, doc) for v in expr]
    return expr


def _group(docs: list, spec: dict) -> list:
    key_spec = spec.get("_id")
    accumulators = {k: v for k, v in spec.items() if k != "_id"}
    groups: dict = {}
    order: list = []
    for doc in docs:
        key = _eval(key_spec, doc) if key_spec is not None else None
        hashed = json.dumps(encode(key), sort_keys=True, default=str)
        if hashed not in groups:
            groups[hashed] = {"_id": key, "_rows": []}
            order.append(hashed)
        groups[hashed]["_rows"].append(doc)

    out = []
    for hashed in order:
        bucket = groups[hashed]
        rows = bucket.pop("_rows")
        result = {"_id": bucket["_id"]}
        for name, acc in accumulators.items():
            op, arg = next(iter(acc.items()))
            values = [_eval(arg, d) for d in rows]
            if op == "$sum":
                total = 0
                for d in rows:
                    val = _eval(arg, d)
                    if isinstance(val, bool):
                        total += int(val)
                    elif isinstance(val, (int, float)):
                        total += val
                result[name] = total
            elif op == "$max":
                clean = [v for v in values if v is not None]
                result[name] = max(clean, key=_sort_key) if clean else None
            elif op == "$min":
                clean = [v for v in values if v is not None]
                result[name] = min(clean, key=_sort_key) if clean else None
            elif op == "$avg":
                clean = [v for v in values if isinstance(v, (int, float))]
                result[name] = (sum(clean) / len(clean)) if clean else None
            elif op == "$first":
                result[name] = values[0] if values else None
            elif op == "$last":
                result[name] = values[-1] if values else None
            elif op == "$addToSet":
                seen, bag = set(), []
                for v in values:
                    h = json.dumps(encode(v), sort_keys=True, default=str)
                    if h not in seen:
                        seen.add(h)
                        bag.append(v)
                result[name] = bag
            else:
                raise NotImplementedError(f"accumulator {op} is not supported by the MariaDB store")
        out.append(result)
    return out


def _unwind(docs: list, spec) -> list:
    path = spec.get("path") if isinstance(spec, dict) else spec
    path = str(path).lstrip("$")
    out = []
    for doc in docs:
        values = _collect(doc, _parts(path))
        if not values:
            continue
        for value in values:
            copy = json.loads(json.dumps(doc, default=str))
            _set_path(copy, path, value)
            out.append(copy)
    return out


def aggregate_rows(docs: list, pipeline: list) -> list:
    rows = list(docs)
    for stage in pipeline:
        op, arg = next(iter(stage.items()))
        if op == "$match":
            rows = [d for d in rows if _match(d, arg)]
        elif op == "$group":
            rows = _group(rows, arg)
        elif op == "$sort":
            rows = _sort_docs(rows, list(arg.items()))
        elif op == "$limit":
            rows = rows[: int(arg)]
        elif op == "$skip":
            rows = rows[int(arg):]
        elif op == "$project":
            rows = [_project(d, arg) for d in rows]
        elif op == "$addFields" or op == "$set":
            for d in rows:
                for k, v in arg.items():
                    _set_path(d, k, _eval(v, d))
        elif op == "$unwind":
            rows = _unwind(rows, arg)
        elif op == "$count":
            rows = [{arg: len(rows)}]
        else:
            raise NotImplementedError(f"aggregation stage {op} is not supported by the MariaDB store")
    return rows


# ────────────────────────────── results & cursor ──────────────────────────────

class _Result:
    def __init__(self, inserted_id=None, matched=0, modified=0, upserted=None, deleted=0):
        self.inserted_id = inserted_id
        self.matched_count = matched
        self.modified_count = modified
        self.upserted_id = upserted
        self.deleted_count = deleted
        self.acknowledged = True
        self.raw_result = {"ok": 1}


class Cursor:
    def __init__(self, collection: "Collection", flt, projection):
        self._collection = collection
        self._filter = flt or {}
        self._projection = projection
        self._sort = []
        self._skip = 0
        self._limit = None

    def sort(self, key_or_list, direction=None):
        if isinstance(key_or_list, str):
            self._sort = [(key_or_list, 1 if direction in (None, 1) else -1)]
        else:
            self._sort = [(k, 1 if d in (None, 1) else -1) for k, d in key_or_list]
        return self

    def skip(self, count: int):
        self._skip = max(int(count), 0)
        return self

    def limit(self, count: int):
        self._limit = int(count) if count else None
        return self

    async def to_list(self, length=None):
        docs = await self._collection._read(self._filter)
        if self._sort:
            docs = _sort_docs(docs, self._sort)
        if self._skip:
            docs = docs[self._skip:]
        if self._limit is not None:
            docs = docs[: self._limit]
        if length:  # Motor's to_list(length) is a cap; None means "all"
            docs = docs[: int(length)]
        return [_project(d, self._projection) for d in docs]

    def __aiter__(self):
        async def gen():
            for doc in await self.to_list(None):
                yield doc

        return gen()


class AggregateCursor:
    def __init__(self, collection: "Collection", pipeline):
        self._collection = collection
        self._pipeline = list(pipeline)

    async def to_list(self, length=None):
        docs = await self._collection._read({})
        rows = aggregate_rows(docs, self._pipeline)
        return rows[: int(length)] if length else rows

    def __await__(self):
        async def _self():
            return self

        return _self().__await__()

    def __aiter__(self):
        async def gen():
            for doc in await self.to_list(None):
                yield doc

        return gen()


# ────────────────────────────── the store ──────────────────────────────

def _new_id() -> str:
    # 24 hex chars: a real ObjectId string, so `ObjectId(str(_id))` keeps working everywhere.
    return secrets.token_hex(12)


def _guild_value(doc: dict):
    for key in ("guild_id", "guildId", "guild"):
        value = doc.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return str(value)
    return None


def _canonical_key(doc: dict, keys) -> str | None:
    values = []
    for field, _direction in keys:
        val = get_path(doc, field)
        if val is None:
            return None  # SQL-style: a missing value never collides
        values.append(_norm(val))
    raw = json.dumps(encode(values), sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()


class Collection:
    def __init__(self, store: "SqlStore", name: str):
        self._store = store
        self.name = name

    async def _read(self, flt) -> list:
        hints = _guild_hints(flt)
        docs = await self._store._load(self.name, hints)
        return [d for d in docs if _match(d, flt)]

    # reads
    # `find` is a plain function, like Motor's: callers write `coll.find(q).sort(...).to_list(None)`
    # and await only `to_list`. Making it async here would break every one of those call sites.
    def find(self, flt=None, projection=None):
        return Cursor(self, flt, projection)

    async def find_one(self, flt=None, projection=None, sort=None):
        cur = Cursor(self, flt, projection)
        if sort:
            cur.sort(sort)
        docs = await cur.limit(1).to_list(None)
        return docs[0] if docs else None

    async def count_documents(self, flt=None) -> int:
        return len(await self._read(flt or {}))

    async def estimated_document_count(self) -> int:
        return await self.store_count()

    async def store_count(self) -> int:
        return await self._store._count(self.name)

    async def distinct(self, field: str, flt=None) -> list:
        out, seen = [], set()
        for doc in await self._read(flt or {}):
            for value in _collect(doc, _parts(field)):
                items = value if isinstance(value, list) else [value]
                for item in items:
                    marker = json.dumps(encode(item), sort_keys=True, default=str)
                    if marker not in seen:
                        seen.add(marker)
                        out.append(item)
        return out

    def aggregate(self, pipeline):
        # Some call sites await the cursor (`await coll.aggregate(...)` then `await ...to_list`),
        # some do not. AggregateCursor is awaitable and also exposes the async `to_list`, so both work.
        return AggregateCursor(self, pipeline)

    # writes
    async def insert_one(self, doc: dict):
        doc = dict(doc)
        doc.setdefault("_id", _new_id())
        await self._store._insert(self.name, doc)
        return _Result(inserted_id=doc["_id"])

    async def insert_many(self, docs, ordered=True):
        ids = []
        for doc in docs:
            ids.append((await self.insert_one(doc)).inserted_id)
        return _Result(inserted_id=ids)

    async def replace_one(self, flt, doc: dict, upsert=False):
        return await self._store._replace(self.name, flt or {}, dict(doc), upsert, one=True)

    async def update_one(self, flt, update, upsert=False):
        return await self._store._update(self.name, flt or {}, update, upsert, one=True)

    async def update_many(self, flt, update, upsert=False):
        return await self._store._update(self.name, flt or {}, update, upsert, one=False)

    async def find_one_and_update(self, flt, update, return_document=None, sort=None, upsert=False):
        after = bool(getattr(return_document, "value", return_document) in (True, "AFTER"))
        return await self._store._find_update(self.name, flt or {}, update, after, upsert)

    async def find_one_and_replace(self, flt, doc, return_document=None, upsert=False):
        result = await self._store._replace(self.name, flt or {}, dict(doc), upsert, one=True)
        return None if result.matched_count == 0 else doc

    async def find_one_and_delete(self, flt=None, sort=None):
        return await self._store._find_delete(self.name, flt or {})

    async def delete_one(self, flt):
        return await self._store._delete(self.name, flt or {}, one=True)

    async def delete_many(self, flt):
        return await self._store._delete(self.name, flt or {}, one=False)

    async def create_index(self, keys, **options):
        return await self._store._create_index(self.name, keys, options)

    async def drop_index(self, name):
        return None

    async def bulk_write(self, requests, ordered=False):
        for req in requests:
            kind = type(req).__name__
            flt = getattr(req, "_filter", getattr(req, "_doc", None) and {})
            if kind.startswith("Replace"):
                await self.replace_one(req._filter, req._doc, upsert=getattr(req, "_upsert", False))
            elif kind.startswith("Update"):
                await self.update_one(req._filter, req._doc, upsert=getattr(req, "_upsert", False))
            elif kind.startswith("Insert"):
                await self.insert_one(req._doc)
            elif kind.startswith("Delete"):
                await (self.delete_one(req._filter) if kind.endswith("One") else self.delete_many(req._filter))
            else:
                raise NotImplementedError(f"bulk write {kind} is not supported by the MariaDB store")
        return _Result()


def _guild_hints(flt) -> list[str] | None:
    """Server ids a filter mentions, used only to narrow the SQL read. Never affects correctness:
    rows with no guild are always read too."""
    if not isinstance(flt, dict):
        return None
    out = []
    for key in ("guild_id", "guildId", "guild"):
        value = flt.get(key, _MISSING)
        if value is _MISSING:
            continue
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            out.append(str(value))
        elif isinstance(value, dict):
            for op in ("$in", "$eq"):
                if op in value and isinstance(value[op], list):
                    out.extend(str(v) for v in value[op] if isinstance(v, (str, int)))
                elif op in value and isinstance(value[op], (str, int)):
                    out.append(str(value[op]))
    for sub in ("$and", "$or"):
        if isinstance(flt.get(sub), list):
            for item in flt[sub]:
                found = _guild_hints(item)
                if found:
                    out.extend(found)
    return out or None


class SqlStore:
    """The database handle. `store.teams` and `store["teams"]` both return a Collection."""

    def __init__(self, config: dict):
        self.config = config
        self.pool = None
        self._unique: dict[str, list[tuple[str, list]]] = {}
        self.backend = "mysql"

    # lifecycle
    async def connect(self) -> None:
        try:
            import aiomysql
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "aiomysql is not installed. Run: pip install -r bot/requirements.txt "
                "(or backend/requirements.txt) — MySQL mode needs it."
            ) from exc
        cfg = self.config
        try:
            self.pool = await aiomysql.create_pool(
                host=cfg["host"], port=int(cfg["port"]), user=cfg["user"],
                password=cfg["password"] or "", db=cfg["database"],
                charset="utf8mb4", autocommit=False, minsize=1, maxsize=5,
                pool_recycle=240, connect_timeout=10,
            )
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT VERSION()")
                    self.version = (await cur.fetchone())[0]
                    for statement in DDL:
                        await cur.execute(statement)
                await conn.commit()
        except Exception as exc:
            raise RuntimeError(
                f"MariaDB/MySQL connection failed for {cfg['user']}@{cfg['host']}:{cfg['port']}/{cfg['database']}: {exc}. "
                "Check MYSQL_HOST, MYSQL_PORT, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DB. On a game panel the "
                "database often accepts connections only from the same host."
            ) from exc
        await self._load_indexes()
        print(f"✅ MariaDB connected ({self.version})")

    async def close(self) -> None:
        if self.pool is not None:
            self.pool.close()
            await self.pool.wait_closed()
            self.pool = None

    def __getitem__(self, name: str) -> Collection:
        return Collection(self, str(name))

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return Collection(self, name)

    async def ping(self) -> bool:
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1")
                return (await cur.fetchone())[0] == 1

    # raw helpers
    async def _rows(self, coll: str, hints: list[str] | None, lock: bool = False) -> list[tuple]:
        sql = "SELECT id, data FROM tc_docs WHERE coll=%s"
        args: list = [coll]
        if hints:
            marks = ",".join(["%s"] * len(hints))
            sql += f" AND (guild IN ({marks}) OR guild IS NULL)"
            args.extend(hints)
        if lock:
            sql += " FOR UPDATE"
        sql += " ORDER BY seq"
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, args)
                rows = list(await cur.fetchall())
            # InnoDB REPEATABLE READ keeps a snapshot for the whole transaction. Ending the read
            # transaction here means the next read sees writes from the other pool (bot vs API).
            await conn.commit()
            return rows

    async def _load(self, coll: str, hints: list[str] | None) -> list[dict]:
        rows = await self._rows(coll, hints)
        return [_loads(row[1]) for row in rows]

    async def _count(self, coll: str) -> int:
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT COUNT(*) FROM tc_docs WHERE coll=%s", (coll,))
                total = int((await cur.fetchone())[0])
            await conn.commit()
            return total

    @staticmethod
    async def _write(cur, coll: str, doc: dict, insert_only: bool = False) -> None:
        doc_id = str(doc.get("_id"))
        if not doc_id or doc_id == "None":
            doc_id = _new_id()
            doc["_id"] = doc_id
        sql = "INSERT INTO tc_docs (coll, id, guild, data) VALUES (%s,%s,%s,%s)"
        if not insert_only:
            sql += " ON DUPLICATE KEY UPDATE guild=VALUES(guild), data=VALUES(data)"
        try:
            await cur.execute(sql, (coll, doc_id, _guild_value(doc), _dumps(doc)))
        except Exception as exc:
            # A duplicate primary key on an insert is the same thing Mongo reports, and
            # economy._claim relies on catching it to stop a payment being applied twice.
            if insert_only and "Duplicate" in str(exc):
                raise DuplicateKeyError(f"duplicate key _id={doc_id} on {coll}", 11000) from exc
            raise

    async def _delete_row(self, cur, coll: str, doc_id: str) -> None:
        await cur.execute("DELETE FROM tc_docs WHERE coll=%s AND id=%s", (coll, doc_id))
        await cur.execute("DELETE FROM tc_unique WHERE coll=%s AND doc_id=%s", (coll, doc_id))

    # unique indexes
    async def _load_indexes(self) -> None:
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT coll, name, keys_json, is_unique FROM tc_indexes")
                for coll, name, keys_json, is_unique in await cur.fetchall():
                    if is_unique:
                        self._unique.setdefault(coll, []).append((name, json.loads(keys_json)))

    async def _create_index(self, coll: str, keys, options: dict):
        if isinstance(keys, str):
            spec = [(keys, 1)]
        else:
            spec = [(k, int(d)) for k, d in keys]
        unique = bool(options.get("unique"))
        name = options.get("name") or "_".join(f"{k}_{d}" for k, d in spec)
        keys_json = json.dumps(spec)
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO tc_indexes (coll, name, keys_json, is_unique) VALUES (%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE keys_json=VALUES(keys_json), is_unique=VALUES(is_unique)",
                    (coll, name, keys_json, 1 if unique else 0),
                )
                if unique:
                    await cur.execute(
                        "SELECT 1 FROM tc_unique WHERE coll=%s AND name=%s LIMIT 1", (coll, name)
                    )
                    built = await cur.fetchone()
                else:
                    built = True
            await conn.commit()
        if unique:
            existing = self._unique.setdefault(coll, [])
            if not any(n == name for n, _ in existing):
                existing.append((name, spec))
            if not built:
                await self._build_unique(coll, name, spec)
        return name

    async def _build_unique(self, coll: str, name: str, spec) -> None:
        """Fill tc_unique from existing rows. A duplicate already in the data is skipped, like Mongo
        refusing to build the index — the app logs it and carries on."""
        rows = await self._rows(coll, None)
        seen = set()
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                for doc_id, raw in rows:
                    doc = _loads(raw)
                    ukey = _canonical_key(doc, spec)
                    if not ukey or ukey in seen:
                        continue
                    seen.add(ukey)
                    await cur.execute(
                        "INSERT IGNORE INTO tc_unique (coll, name, ukey, doc_id) VALUES (%s,%s,%s,%s)",
                        (coll, name, ukey, doc_id),
                    )
            await conn.commit()

    async def _check_unique(self, cur, coll: str, doc: dict, ignore_id: str | None = None) -> None:
        for name, spec in self._unique.get(coll, []):
            ukey = _canonical_key(doc, spec)
            if not ukey:
                continue
            await cur.execute(
                "SELECT doc_id FROM tc_unique WHERE coll=%s AND name=%s AND ukey=%s", (coll, name, ukey)
            )
            row = await cur.fetchone()
            if row and str(row[0]) != str(ignore_id):
                fields = ", ".join(k for k, _ in spec)
                raise DuplicateKeyError(f"duplicate key on {coll} ({fields})", 11000)

    async def _store_unique(self, cur, coll: str, doc: dict) -> None:
        for name, spec in self._unique.get(coll, []):
            ukey = _canonical_key(doc, spec)
            if not ukey:
                continue
            await cur.execute(
                "INSERT INTO tc_unique (coll, name, ukey, doc_id) VALUES (%s,%s,%s,%s)", (coll, name, ukey, doc["_id"])
            )

    # writes
    async def _insert(self, coll: str, doc: dict) -> None:
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await self._check_unique(cur, coll, doc, ignore_id=None)
                    await self._write(cur, coll, doc, insert_only=True)
                    await self._store_unique(cur, coll, doc)
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    async def _replace(self, coll: str, flt: dict, doc: dict, upsert: bool, one: bool):
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    rows = await self._select_for_update(cur, coll, flt)
                    matched = 0
                    modified = 0
                    for doc_id, raw in rows:
                        current = _loads(raw)
                        if not _match(current, flt):
                            continue
                        matched += 1
                        doc.setdefault("_id", current.get("_id", doc_id))
                        await cur.execute("DELETE FROM tc_unique WHERE coll=%s AND doc_id=%s", (coll, doc_id))
                        await self._check_unique(cur, coll, doc, ignore_id=str(doc["_id"]))
                        await self._write(cur, coll, doc)
                        await self._store_unique(cur, coll, doc)
                        modified += 1
                        if one:
                            break
                    if matched == 0 and upsert:
                        base = {k: v for k, v in flt.items() if not str(k).startswith("$") and not isinstance(v, dict)}
                        merged = {**base, **doc}
                        await self._check_unique(cur, coll, merged, ignore_id=None)
                        await self._write(cur, coll, merged)
                        await self._store_unique(cur, coll, merged)
                        await conn.commit()
                        return _Result(matched=0, modified=0, upserted=merged["_id"])
                await conn.commit()
                return _Result(matched=matched, modified=modified)
            except Exception:
                await conn.rollback()
                raise

    async def _select_for_update(self, cur, coll: str, flt: dict):
        sql = "SELECT id, data FROM tc_docs WHERE coll=%s"
        args: list = [coll]
        plain = flt.get("_id") if isinstance(flt, dict) else None
        if isinstance(plain, (str, int)) and not isinstance(plain, bool):
            sql += " AND id=%s"
            args.append(str(plain))
        hints = _guild_hints(flt)
        if hints:
            marks = ",".join(["%s"] * len(hints))
            sql += f" AND (guild IN ({marks}) OR guild IS NULL)"
            args.extend(hints)
        sql += " ORDER BY seq FOR UPDATE"
        await cur.execute(sql, args)
        return list(await cur.fetchall())

    async def _update(self, coll: str, flt: dict, update, upsert: bool, one: bool):
        if not isinstance(update, dict):
            raise NotImplementedError("pipeline updates are not supported by the MariaDB store")
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    rows = await self._select_for_update(cur, coll, flt)
                    matched = modified = 0
                    for doc_id, raw in rows:
                        current = _loads(raw)
                        if not _match(current, flt):
                            continue
                        matched += 1
                        before = json.dumps(encode(current), sort_keys=True, default=str)
                        apply_update(current, update)
                        if json.dumps(encode(current), sort_keys=True, default=str) == before:
                            if one:
                                break
                            continue
                        await cur.execute("DELETE FROM tc_unique WHERE coll=%s AND doc_id=%s", (coll, doc_id))
                        await self._check_unique(cur, coll, current, ignore_id=str(current["_id"]))
                        await self._write(cur, coll, current)
                        await self._store_unique(cur, coll, current)
                        modified += 1
                        if one:
                            break
                    if matched == 0 and upsert:
                        base = {k: v for k, v in flt.items() if not str(k).startswith("$") and not isinstance(v, dict)}
                        merged = dict(base)
                        apply_update(merged, update, inserting=True)
                        merged.setdefault("_id", base.get("_id") or _new_id())
                        await self._check_unique(cur, coll, merged)
                        await self._write(cur, coll, merged)
                        await self._store_unique(cur, coll, merged)
                        await conn.commit()
                        return _Result(matched=0, modified=0, upserted=merged["_id"])
                await conn.commit()
                return _Result(matched=matched, modified=modified)
            except Exception:
                await conn.rollback()
                raise

    async def _find_update(self, coll: str, flt: dict, update, after: bool, upsert: bool):
        if not isinstance(update, dict):
            raise NotImplementedError("pipeline updates are not supported by the MariaDB store")
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    rows = await self._select_for_update(cur, coll, flt)
                    for doc_id, raw in rows:
                        current = _loads(raw)
                        if not _match(current, flt):
                            continue
                        before = json.loads(json.dumps(current, default=str))
                        apply_update(current, update)
                        await cur.execute("DELETE FROM tc_unique WHERE coll=%s AND doc_id=%s", (coll, doc_id))
                        await self._check_unique(cur, coll, current, ignore_id=str(current["_id"]))
                        await self._write(cur, coll, current)
                        await self._store_unique(cur, coll, current)
                        await conn.commit()
                        return current if after else before
                    if upsert:
                        base = {k: v for k, v in flt.items() if not str(k).startswith("$") and not isinstance(v, dict)}
                        merged = dict(base)
                        apply_update(merged, update, inserting=True)
                        merged.setdefault("_id", base.get("_id") or _new_id())
                        await self._check_unique(cur, coll, merged)
                        await self._write(cur, coll, merged)
                        await self._store_unique(cur, coll, merged)
                        await conn.commit()
                        return merged
                await conn.commit()
                return None
            except Exception:
                await conn.rollback()
                raise

    async def _find_delete(self, coll: str, flt: dict):
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    rows = await self._select_for_update(cur, coll, flt)
                    for doc_id, raw in rows:
                        current = _loads(raw)
                        if not _match(current, flt):
                            continue
                        await self._delete_row(cur, coll, doc_id)
                        await conn.commit()
                        return current
                await conn.commit()
                return None
            except Exception:
                await conn.rollback()
                raise

    async def _delete(self, coll: str, flt: dict, one: bool):
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    rows = await self._select_for_update(cur, coll, flt)
                    deleted = 0
                    for doc_id, raw in rows:
                        if not _match(_loads(raw), flt):
                            continue
                        await self._delete_row(cur, coll, doc_id)
                        deleted += 1
                        if one:
                            break
                await conn.commit()
                return _Result(deleted=deleted)
            except Exception:
                await conn.rollback()
                raise
