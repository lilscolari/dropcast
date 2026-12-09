"""DropCast data pipeline.

  python run.py fetch --test               real Keepa API: 5 products, to check the key and format
  python run.py fetch --products 1000      real Keepa API: download until 1,000 products are saved
  python run.py fetch-sellers              real Keepa API: seller names for the Buy Box history
  python run.py clean                      raw batches -> DATA_DIR/clean (skips batches already cleaned)
  python run.py load --to postgres,mongo,duckdb
                                           cleaned batches -> warehouses (skips batches in each ingestion_log)
  python run.py train [--source duckdb|files] [--max-products N]
                                           train both models, write predictions to the warehouses
  python run.py status                     row counts in every warehouse it can reach
  python run.py all                        clean + load + train
  python run.py serve [--port 8000]       the web app (build the page first: cd web; npm install; npm run build)
  python run.py reset                      empty the warehouses and cleaned files (keeps raw downloads)
"""
import argparse, glob, json, os, sys
from datetime import datetime, timezone

from dropcast import config
from dropcast.clean import clean_batch, dim_date, file_sha256, write_tables

MANIFEST = os.path.join(config.CLEAN_DIR, "manifest.json")


def read_manifest():
    if os.path.exists(MANIFEST):
        with open(MANIFEST) as f:
            return json.load(f)
    return {}


def raw_files():
    return sorted(f for f in glob.glob(os.path.join(config.RAW_DIR, "*.json")) if not f.endswith("sellers.json"))


def cmd_clean(a):
    man = read_manifest()
    sellers = os.path.join(config.RAW_DIR, "sellers.json")
    done = {v["file"]: k for k, v in man.items()}
    for path in raw_files():
        bid = file_sha256(path)
        name = os.path.basename(path)
        if bid in man:
            print(f"skip  {name} (already cleaned)")
            continue
        if name in done:
            print(f"note  {name} changed since it was cleaned; cleaning the new version as a new batch")
        tables, report = clean_batch(path, sellers)
        out = os.path.join(config.CLEAN_DIR, bid[:16])
        fmt = write_tables(tables, out)
        with open(path) as f:
            category = json.load(f).get("category")
        man[bid] = {"file": name, "category": category, "dir": bid[:16], "format": fmt,
                    "cleaned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "report": report}
        rows = sum(v["rows"] for v in report.values())
        print(f"clean {name}: {rows:,} rows")
        os.makedirs(config.CLEAN_DIR, exist_ok=True)
        with open(MANIFEST, "w") as f: # save after every batch
            json.dump(man, f, indent=1)
    write_tables({"dim_date": dim_date()}, config.CLEAN_DIR)


def _batches():
    man = read_manifest()
    if not man:
        sys.exit("no cleaned batches yet: run `python run.py clean` first")
    return [(bid, meta, os.path.join(config.CLEAN_DIR, meta["dir"])) for bid, meta in man.items()]


def cmd_load(a):
    targets = [t.strip() for t in a.to.split(",") if t.strip()]
    batches = _batches()
    dim = dim_date()
    if "postgres" in targets:
        from dropcast import load_postgres as pg
        db = pg.PgConn(); pg.ensure_schema(db); pg.load_dim_date(db, dim)
        for bid, meta, d in batches:
            n = pg.load_batch(db, bid, meta, d)
            print(f"postgres {meta['file']}: " + ("already loaded, skipped" if n is None else f"{n:,} rows"))
    if "duckdb" in targets:
        from dropcast import load_duckdb as dk
        con = dk.connect(); dk.ensure_schema(con); dk.load_dim_date(con, dim)
        for bid, meta, d in batches:
            n = dk.load_batch(con, bid, meta, d)
            print(f"duckdb   {meta['file']}: " + ("already loaded, skipped" if n is None else f"{n:,} rows"))
    if "mongo" in targets:
        from dropcast import load_mongo as mg
        db = mg.connect(); mg.ensure_indexes(db)
        for bid, meta, d in batches:
            n = mg.load_batch(db, bid, meta, os.path.join(config.RAW_DIR, meta["file"]))
            print(f"mongo    {meta['file']}: " + ("already loaded, skipped" if n is None else f"{n:,} documents"))


def cmd_train(a):
    from dropcast import model
    if a.source == "duckdb":
        from dropcast import load_duckdb as dk
        src = dk.connect()
    else:
        src = [d for _, _, d in _batches()]
    print("building daily panel ...")
    hist = model.load_history(src)
    if a.max_products: # quicker / lower-memory practice runs
        keep = sorted(hist[0].asin.unique())[: a.max_products]
        hist = [h[h.asin.isin(keep)] for h in hist]
    panel = model.build_panel(*hist, window_days=a.window_days)
    print(f"panel: {len(panel):,} product-days, {panel.asin.nunique():,} products")
    reg, clf, metrics = model.train(panel, os.path.join(config.ROOT, "local", "models"))
    print(json.dumps(metrics, indent=2))
    version = "v1-" + datetime.now(timezone.utc).strftime("%Y%m%d")
    preds = model.score_latest(panel, reg, clf, version)
    out = os.path.join(config.DATA_DIR, "predictions")
    write_tables({f"predictions_{version}": preds}, out)
    print(f"{len(preds):,} predictions written to {out}")
    for t in [t.strip() for t in a.write_to.split(",") if t.strip()]:
        try:
            if t == "postgres":
                from dropcast import load_postgres as pg
                db = pg.PgConn(); pg.ensure_schema(db); pg.write_predictions(db, preds)
            elif t == "duckdb":
                from dropcast import load_duckdb as dk
                con = src if a.source == "duckdb" else dk.connect()
                dk.ensure_schema(con); dk.write_predictions(con, preds)
            print(f"predictions -> {t}")
        except Exception as e: # a warehouse that is not running should not lose the model
            print(f"could not write predictions to {t}: {e}")


def cmd_fetch(a):
    from dropcast import fetch_keepa
    fetch_keepa.fetch(a)


def cmd_fetch_sellers(a):
    from dropcast import fetch_keepa
    fetch_keepa.fetch_sellers(a)


def cmd_serve(a):
    import uvicorn
    print(f"DropCast web app: http://localhost:{a.port}")
    uvicorn.run("dropcast.api:app", port=a.port)


def cmd_reset(a):
    """Empty every warehouse and the cleaned files so the pipeline can be re-run from the raw downloads."""
    import shutil
    what = "warehouses (postgres, duckdb, mongo), clean/, predictions/, local/models"
    if not a.yes and input(f"This empties: {what}. Type 'reset' to continue: ").strip() != "reset":
        sys.exit("cancelled")
    tables = ["predictions", "ingestion_log", "dim_date", "buybox_history", "offer_count_history", "rating_history",
              "sales_rank_history", "price_history", "offers", "product_categories", "products", "sellers",
              "brands", "categories"]
    try:
        from dropcast import load_postgres as pg
        db = pg.PgConn()
        db.execute("DROP TABLE IF EXISTS " + ", ".join(tables) + " CASCADE"); db.commit()
        print("postgres: tables dropped")
    except Exception as e:
        print(f"postgres: skipped ({type(e).__name__}: {e})")
    try:
        if config.DUCKDB.startswith("md:"):
            from dropcast import load_duckdb as dk
            con = dk.connect()
            for t in tables:
                dk._run(con, f"DROP TABLE IF EXISTS {t}")
            print("duckdb (MotherDuck): tables dropped")
        else:
            for p in (config.DUCKDB, config.DUCKDB + ".wal"):
                if os.path.exists(p):
                    os.remove(p)
            print("duckdb: local file deleted")
    except Exception as e:
        print(f"duckdb: skipped ({type(e).__name__}: {e})")
    try:
        from pymongo import MongoClient
        MongoClient(config.MONGO_URL, serverSelectionTimeoutMS=3000).drop_database(config.MONGO_DB)
        print("mongo: database dropped")
    except Exception as e:
        print(f"mongo: skipped ({type(e).__name__}: {e})")
    for d in [config.CLEAN_DIR, os.path.join(config.DATA_DIR, "predictions"), os.path.join(config.ROOT, "local", "models")]:
        shutil.rmtree(d, ignore_errors=True)
    print("cleaned files removed (raw kept)")


def cmd_status(a):
    print(f"DATA_DIR = {config.DATA_DIR}")
    print(f"cleaned batches: {len(read_manifest())}  raw batches: {len(raw_files())}")
    for name, fn in (("postgres", lambda: __import__("dropcast.load_postgres", fromlist=["x"])),
                     ("duckdb", lambda: __import__("dropcast.load_duckdb", fromlist=["x"])),
                     ("mongo", lambda: __import__("dropcast.load_mongo", fromlist=["x"]))):
        try:
            mod = fn()
            conn = mod.PgConn() if name == "postgres" else mod.connect()
        except Exception as e:
            print(f"\n{name}: not reachable ({type(e).__name__}: {e})")
            continue
        try:
            c = mod.counts(conn)
            total = sum(v for k, v in c.items() if k.endswith("history"))
            print(f"\n{name}: " + (f"{total:,} history rows" if total else ""))
            for k, v in c.items():
                print(f"  {k:<22}{v:>14,}")
        except Exception:
            print(f"\n{name}: connected, no tables yet (run `python run.py load --to {name}`)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    from dropcast.fetch_keepa import add_args
    f = sub.add_parser("fetch"); add_args(f)
    sub.add_parser("fetch-sellers")
    rs = sub.add_parser("reset"); rs.add_argument("--yes", action="store_true")
    sub.add_parser("clean")
    l = sub.add_parser("load"); l.add_argument("--to", default="postgres,duckdb,mongo")
    t = sub.add_parser("train"); t.add_argument("--source", choices=["duckdb", "files"], default="duckdb")
    t.add_argument("--write-to", default="postgres,duckdb")
    t.add_argument("--max-products", type=int, default=0, help="train on the first N products only")
    t.add_argument("--window-days", type=int, default=730, help="days of history used as training rows")
    sub.add_parser("status")
    sv = sub.add_parser("serve"); sv.add_argument("--port", type=int, default=8000)
    al = sub.add_parser("all"); al.add_argument("--to", default="postgres,duckdb,mongo")
    al.add_argument("--source", default="duckdb"); al.add_argument("--write-to", default="postgres,duckdb")
    al.add_argument("--max-products", type=int, default=0)
    al.add_argument("--window-days", type=int, default=730)
    a = ap.parse_args()
    if a.cmd == "all":
        cmd_clean(a); cmd_load(a); cmd_train(a)
    else:
        {"clean": cmd_clean, "load": cmd_load, "train": cmd_train, "status": cmd_status,
         "fetch": cmd_fetch, "fetch-sellers": cmd_fetch_sellers, "reset": cmd_reset,
         "serve": cmd_serve}[a.cmd](a)


if __name__ == "__main__":
    main()