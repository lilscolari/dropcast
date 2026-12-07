"""Load cleaned batches into DuckDB: a local file, or MotherDuck when DUCKDB="md:<name>".

Same tables as PostgreSQL without foreign keys. INSERT OR IGNORE skips rows already
present, and ingestion_log (inside this database) stops a batch from loading twice
"""
import os
import pandas as pd
from . import config
from .clean import read_table
from .load_postgres import ORDER, COLUMNS

DIRECTORY_UPSERT = {
    "categories": ("category_id", "name = COALESCE(excluded.name, name), "
                                  "parent_id = COALESCE(excluded.parent_id, parent_id)"),
    "sellers": ("seller_id", "name = COALESCE(excluded.name, name)"),
}


def _run(con, sql, params=None):
    """Execute and read the whole result. Newer DuckDB versions refuse to run the next command
    while an earlier result is still unread ("connection has an unfinished result")."""
    res = con.execute(sql, params) if params is not None else con.execute(sql)
    try:
        return res.fetchall()
    except Exception as e: # statements with no result set (CREATE, BEGIN, ...)
        if "result" in str(e).lower():
            return []
        raise


def connect(target=None):
    import duckdb
    target = target or config.DUCKDB
    if target.startswith("md:"):
        name = target[3:] or "dropcast"
        con = duckdb.connect("md:") # uses MOTHERDUCK_TOKEN from the environment
        _run(con, f"CREATE DATABASE IF NOT EXISTS {name}")
        _run(con, f"USE {name}")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        con = duckdb.connect(target)
    return con


def ensure_schema(con):
    with open(f"{config.SQL_DIR}/duckdb_schema.sql") as f:
        sql = "\n".join(l for l in f.read().splitlines() if not l.strip().startswith("--"))
    for stmt in sql.split(";"):
        if stmt.strip():
            _run(con, stmt)
    # databases created by an earlier version lack image_url
    cols = [r[0] for r in _run(con, "SELECT column_name FROM information_schema.columns WHERE table_name = 'products'")]
    if "image_url" not in cols:
        _run(con, "ALTER TABLE products ADD COLUMN image_url VARCHAR")


def load_dim_date(con, dim):
    if _run(con, "SELECT count(*) FROM dim_date")[0][0]:
        return
    dim = dim.assign(date_key=pd.to_datetime(dim["date_key"]))
    con.register("dim_df", dim)
    _run(con, "INSERT OR IGNORE INTO dim_date SELECT CAST(date_key AS DATE), year, month, day_of_week, "
              "is_black_friday, is_prime_day FROM dim_df")
    con.unregister("dim_df")


def load_batch(con, batch_id, meta, clean_dir):
    if _run(con, "SELECT 1 FROM ingestion_log WHERE batch_id = ?", [batch_id]):
        return None
    total = 0
    _run(con, "BEGIN TRANSACTION")
    try:
        for t in ORDER:
            df = read_table(clean_dir, t)
            if not len(df):
                continue
            df = df[COLUMNS[t]]
            con.register("batch_df", df)
            cols = ", ".join(COLUMNS[t])
            if t in DIRECTORY_UPSERT:
                key, sets = DIRECTORY_UPSERT[t]
                _run(con, f"INSERT INTO {t} ({cols}) SELECT {cols} FROM batch_df ON CONFLICT ({key}) DO UPDATE SET {sets}")
            else:
                _run(con, f"INSERT OR IGNORE INTO {t} ({cols}) SELECT {cols} FROM batch_df")
            con.unregister("batch_df")
            total += len(df)
        _run(con, "INSERT INTO ingestion_log (batch_id, file_name, category, rows_loaded) VALUES (?, ?, ?, ?)",
             [batch_id, meta["file"], meta.get("category"), total])
        _run(con, "COMMIT")
    except Exception:
        try:
            con.unregister("batch_df")
        except Exception:
            pass
        _run(con, "ROLLBACK")
        raise
    return total


def write_predictions(con, preds):
    con.register("pred_df", preds)
    _run(con, "INSERT OR IGNORE INTO predictions SELECT * FROM pred_df")
    con.unregister("pred_df")


def counts(con):
    return {t: _run(con, f"SELECT count(*) FROM {t}")[0][0]
            for t in ORDER + ["dim_date", "ingestion_log", "predictions"]}