"""Load cleaned batches into PostgreSQL.

Each batch loads inside one transaction: rows are COPYed into temporary staging
tables, then inserted with ON CONFLICT so re-running never creates duplicates.
The batch is recorded in ingestion_log in the same transaction, so a batch is
either fully loaded and logged, or not loaded at all.
"""
import io
import pandas as pd
from . import config
from .clean import TABLES, read_table

# load order respects foreign keys (parents before children)
ORDER = ["categories", "brands", "sellers", "products", "product_categories", "offers",
         "price_history", "sales_rank_history", "rating_history", "offer_count_history", "buybox_history"]
COLUMNS = {
    "categories": ["category_id", "parent_id", "name"],
    "brands": ["brand_id", "name"],
    "sellers": ["seller_id", "name", "is_amazon"],
    "products": ["asin", "title", "brand_id", "root_category_id", "release_date", "image_url"],
    "product_categories": ["asin", "category_id"],
    "offers": ["asin", "offer_id", "seller_id", "condition", "is_fba", "is_prime", "last_seen"],
    "price_history": ["asin", "ts", "price_type", "price_cents"],
    "sales_rank_history": ["asin", "category_id", "ts", "sales_rank"],
    "rating_history": ["asin", "ts", "rating", "review_count"],
    "offer_count_history": ["asin", "ts", "condition", "offer_count"],
    "buybox_history": ["asin", "ts", "seller_id"],
}
# directory rows may first arrive as placeholders (no name); fill them in later instead of ignoring
UPSERT = {
    "categories": ("category_id", "name = COALESCE(EXCLUDED.name, categories.name), "
                                  "parent_id = COALESCE(EXCLUDED.parent_id, categories.parent_id)"),
    "sellers": ("seller_id", "name = COALESCE(EXCLUDED.name, sellers.name)"),
    "products": ("asin", "title = COALESCE(EXCLUDED.title, products.title), "
                         "brand_id = COALESCE(EXCLUDED.brand_id, products.brand_id), "
                         "root_category_id = COALESCE(EXCLUDED.root_category_id, products.root_category_id), "
                         "release_date = COALESCE(EXCLUDED.release_date, products.release_date), "
                         "image_url = COALESCE(EXCLUDED.image_url, products.image_url)"),
}


class PgConn:
    """Thin wrapper over psycopg 3 so the loader only needs execute / scalar / copy_df / commit."""

    def __init__(self, url=None):
        import psycopg
        self.conn = psycopg.connect(url or config.PG_URL)

    def execute(self, sql, params=None):
        self.conn.execute(sql, params)

    def scalar(self, sql, params=None):
        row = self.conn.execute(sql, params).fetchone()
        return row[0] if row else None

    def copy_df(self, table, df):
        buf = io.StringIO()
        df.to_csv(buf, index=False, header=False, date_format="%Y-%m-%d %H:%M:%S")
        with self.conn.cursor() as cur:
            with cur.copy(f"COPY {table} FROM STDIN (FORMAT CSV)") as cp:
                cp.write(buf.getvalue())

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()


def ensure_schema(db):
    with open(f"{config.SQL_DIR}/postgres_schema.sql") as f:
        sql = "\n".join(l for l in f.read().splitlines() if not l.strip().startswith("--"))
    for stmt in sql.split(";"):
        if stmt.strip():
            db.execute(stmt)
    db.commit()


def load_dim_date(db, dim):
    if db.scalar("SELECT count(*) FROM dim_date"):
        return
    db.execute("CREATE TEMP TABLE stg_dim_date (LIKE dim_date) ON COMMIT DROP")
    db.copy_df("stg_dim_date", dim)
    db.execute("INSERT INTO dim_date SELECT * FROM stg_dim_date ON CONFLICT DO NOTHING")
    db.commit()


def load_batch(db, batch_id, meta, clean_dir):
    """Returns rows loaded, or None if this batch was already in ingestion_log."""
    if db.scalar("SELECT 1 FROM ingestion_log WHERE batch_id = %s", (batch_id,)):
        return None
    total = 0
    try:
        for t in ORDER:
            df = read_table(clean_dir, t)
            if not len(df):
                continue
            df = df[COLUMNS[t]]
            stg = f"stg_{t}"
            db.execute(f"CREATE TEMP TABLE {stg} (LIKE {t}) ON COMMIT DROP")
            db.copy_df(stg, df)
            cols = ", ".join(COLUMNS[t])
            if t in UPSERT:
                key, sets = UPSERT[t]
                db.execute(f"INSERT INTO {t} ({cols}) SELECT {cols} FROM {stg} ON CONFLICT ({key}) DO UPDATE SET {sets}")
            else:
                db.execute(f"INSERT INTO {t} ({cols}) SELECT {cols} FROM {stg} ON CONFLICT DO NOTHING")
            total += len(df)
        db.execute("INSERT INTO ingestion_log (batch_id, file_name, category, rows_loaded) VALUES (%s, %s, %s, %s)",
                   (batch_id, meta["file"], meta.get("category"), total))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return total


def write_predictions(db, preds):
    db.execute("CREATE TEMP TABLE stg_predictions (LIKE predictions) ON COMMIT DROP")
    db.copy_df("stg_predictions", preds)
    db.execute("INSERT INTO predictions SELECT * FROM stg_predictions ON CONFLICT DO NOTHING")
    db.commit()


def counts(db):
    return {t: db.scalar(f"SELECT count(*) FROM {t}") for t in ORDER + ["dim_date", "ingestion_log", "predictions"]}
