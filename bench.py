"""Time the same queries in PostgreSQL and DuckDB.

python bench.py             real data: sales_rank_history (~11.3M rows)
python bench.py --big       also builds a ~100M-row scale-test copy (9 x the real table) and times it
python bench.py --drop-big  removes the scale-test copies

Each query runs once to warm up, then 3 timed runs; the median is reported.
Results are printed and saved to bench_results.csv.
"""
import argparse
import csv
import os
import statistics
import time

from dropcast import config

QUERIES = [
    ("Q1 lookup: one product's rank history",
     "SELECT ts, sales_rank FROM {t} WHERE asin = '{asin}' ORDER BY ts"),
    ("Q2 scan: avg rank per category per month",
     "SELECT category_id, date_trunc('month', ts) AS m, avg(sales_rank) FROM {t} GROUP BY 1, 2"),
    ("Q3 join: rows in Black Friday windows",
     "SELECT count(*) FROM {t} s JOIN dim_date d ON d.date_key = CAST(s.ts AS DATE) WHERE d.is_black_friday"),
    ("Q4 scan: best rank per product",
     "SELECT asin, min(sales_rank) FROM {t} GROUP BY asin"),
]
BIG = "bench_rank_100m"
COPIES = 9


class PG:
    name = "PostgreSQL"

    def __init__(self):
        import psycopg
        self.con = psycopg.connect(config.PG_URL, autocommit=True)

    def run(self, sql):
        with self.con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall() if cur.description else None

    def build_big(self):
        if self.run(f"SELECT to_regclass('{BIG}')")[0][0]:
            return
        print(f"  PostgreSQL: building {BIG} (several minutes, ~10 GB disk)...")
        self.run(f"CREATE TABLE {BIG} AS SELECT s.* FROM sales_rank_history s CROSS JOIN generate_series(1, {COPIES})")
        print("  PostgreSQL: indexing asin...")
        self.run(f"CREATE INDEX ON {BIG} (asin)")
        self.run(f"ANALYZE {BIG}")

    def drop_big(self):
        self.run(f"DROP TABLE IF EXISTS {BIG}")

    def size(self, t):
        return self.run(f"SELECT pg_total_relation_size('{t}')")[0][0]


class Duck:
    name = "DuckDB"

    def __init__(self):
        from dropcast import load_duckdb
        self._run = load_duckdb._run
        self.con = load_duckdb.connect()          # local file or MotherDuck, as in .env

    def run(self, sql):
        return self._run(self.con, sql)

    def build_big(self):
        if self.run(f"SELECT count(*) FROM information_schema.tables WHERE table_name = '{BIG}'")[0][0]:
            return
        print(f"  DuckDB: building {BIG}...")
        self.run(f"CREATE TABLE {BIG} AS SELECT s.* FROM sales_rank_history s CROSS JOIN range({COPIES})")
        self.run("CHECKPOINT")

    def drop_big(self):
        self.run(f"DROP TABLE IF EXISTS {BIG}")
        self.run("CHECKPOINT")

    def size(self, t):
        # DuckDB has no per-table size function; report bytes from its storage info
        rows = self.run(f"SELECT count(DISTINCT block_id) FROM pragma_storage_info('{t}') WHERE block_id IS NOT NULL")
        return rows[0][0] * 262144  # DuckDB's default block size


def timed(db, sql, repeats=3):
    db.run(sql)                                   # warm-up: data into memory/cache
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        db.run(sql)
        times.append(time.perf_counter() - t0)
    return statistics.median(times)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--big", action="store_true", help="also time a ~100M-row scale-test copy")
    ap.add_argument("--drop-big", action="store_true", help="remove the scale-test copies and exit")
    a = ap.parse_args()

    dbs = [PG(), Duck()]
    if a.drop_big:
        for db in dbs:
            db.drop_big()
            print(f"{db.name}: dropped {BIG}")
        return

    asin = dbs[1].run("SELECT asin FROM sales_rank_history GROUP BY asin ORDER BY count(*) DESC LIMIT 1")[0][0]
    tables = ["sales_rank_history"]
    if a.big:
        for db in dbs:
            db.build_big()
        tables.append(BIG)

    results = []
    for t in tables:
        n = dbs[1].run(f"SELECT count(*) FROM {t}")[0][0]
        print(f"\n=== {t}: {n:,} rows ===")
        for db in dbs:
            try:
                print(f"  {db.name} storage: {db.size(t) / 1e9:.2f} GB")
            except Exception as e:
                print(f"  {db.name} storage: n/a ({e.__class__.__name__})")
        for label, q in QUERIES:
            sql = q.format(t=t, asin=asin)
            row = {"table": t, "rows": n, "query": label}
            for db in dbs:
                row[db.name] = round(timed(db, sql), 4)
            speed = row["PostgreSQL"] / row["DuckDB"] if row["DuckDB"] else float("nan")
            print(f"  {label:<44} Postgres {row['PostgreSQL']:>8.3f}s   DuckDB {row['DuckDB']:>8.3f}s   ({speed:.1f}x)")
            results.append(row)

    out = os.path.join(config.ROOT, "bench_results.csv")
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["table", "rows", "query", "PostgreSQL", "DuckDB"])
        w.writeheader()
        w.writerows(results)
    print(f"\nSaved {out}")


if __name__ == "__main__":
    main()