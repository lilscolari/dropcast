"""
Read-only queries for the web app's Advanced page.

  PostgreSQL  SQL, one statement, in a read-only transaction that is rolled back.
  DuckDB      SQL, on the file opened read-only with file access turned off.
  MongoDB     JSON: {"collection", "find", "projection", "sort", "limit"} or
              {"collection", "aggregate": [...]}; stages that write or run code are refused.

Every engine stops a query after 15 seconds and returns at most 500 rows.
"""
import decimal
import json
import threading
import time

import duckdb
import psycopg
from pymongo import MongoClient

from . import config

MAX_ROWS = 500
BLOCKED = ("$out", "$merge", "$where", "$function", "$accumulator")


def run(engine, text):
    start = time.time()
    columns, rows = {"postgres": postgres, "duckdb": duck, "mongo": mongo}[engine](text)
    return {"columns": columns, "rows": [[cell(v) for v in r] for r in rows[:MAX_ROWS]],
            "truncated": len(rows) > MAX_ROWS, "seconds": round(time.time() - start, 2)}


def postgres(sql):
    with psycopg.connect(config.PG_URL, options="-c statement_timeout=15s") as conn:
        conn.read_only = True
        cur = psycopg.RawCursor(conn)
        cur.execute(sql, [], prepare=True)    # prepared: the server refuses "a; b"
        rows = cur.fetchmany(MAX_ROWS + 1) if cur.description else []
        conn.rollback()
        return [c.name for c in cur.description or []], rows


def duck(sql):
    con = duckdb.connect(config.DUCKDB, read_only=True, config={"enable_external_access": False})
    timer = threading.Timer(15, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        return [c[0] for c in cur.description or []], cur.fetchmany(MAX_ROWS + 1)
    finally:
        timer.cancel()
        con.close()


def mongo(text):
    req = json.loads(text)
    if any(word in text for word in BLOCKED):
        raise ValueError("$out, $merge and JavaScript operators are not allowed")
    coll = MongoClient(config.MONGO_URL, serverSelectionTimeoutMS=2000)[config.MONGO_DB][req["collection"]]
    if "aggregate" in req:
        docs = list(coll.aggregate(req["aggregate"] + [{"$limit": MAX_ROWS + 1}], maxTimeMS=15000))
    else:
        cur = coll.find(req.get("find", {}), req.get("projection"), max_time_ms=15000)
        docs = list(cur.sort(list(req.get("sort", {}).items()) or [("_id", 1)]).limit(min(req.get("limit", 50), MAX_ROWS + 1)))
    columns = list(dict.fromkeys(k for d in docs for k in d))
    return columns, [[d.get(c) for c in columns] for d in docs]


def cell(v):
    """A value the page can show: numbers stay numbers, everything else becomes short text."""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    text = json.dumps(shorten(v), default=str) if isinstance(v, (dict, list)) else str(v)
    return text if len(text) <= 300 else text[:300] + "…"


def shorten(v):
    """Lists longer than 8 keep their first 8 items (Keepa documents hold huge arrays)."""
    if isinstance(v, dict):
        return {k: shorten(x) for k, x in v.items()}
    if isinstance(v, list):
        return [shorten(x) for x in v[:8]] + ([f"… {len(v) - 8} more"] if len(v) > 8 else [])
    return v


def schema(engine):
    """Tables (or collections) with row counts and columns, for the side panel."""
    if engine == "mongo":
        db = MongoClient(config.MONGO_URL, serverSelectionTimeoutMS=2000)[config.MONGO_DB]
        return [{"name": n, "rows": db[n].estimated_document_count(),
                 "columns": [[k, type(v).__name__] for k, v in (db[n].find_one() or {}).items()]}
                for n in sorted(db.list_collection_names())]
    sql = """SELECT table_name, column_name, data_type FROM information_schema.columns
             WHERE table_schema IN ('public', 'main') ORDER BY table_name, ordinal_position"""
    if engine == "postgres":
        with psycopg.connect(config.PG_URL) as conn:
            cols = conn.execute(sql).fetchall()
            counts = dict(conn.execute("SELECT relname, n_live_tup FROM pg_stat_user_tables").fetchall())
    else:
        con = duckdb.connect(config.DUCKDB, read_only=True)
        cols = con.execute(sql).fetchall()
        counts = dict(con.execute("SELECT table_name, estimated_size FROM duckdb_tables()").fetchall())
        con.close()
    tables = {}
    for table, col, dtype in cols:
        tables.setdefault(table, {"name": table, "rows": counts.get(table), "columns": []})["columns"].append([col, dtype])
    return list(tables.values())
