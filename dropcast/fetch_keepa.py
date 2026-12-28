"""Download real product history from the Keepa API into DATA_DIR/raw, in steps.

  python run.py fetch --test                 5 products: checks the key, the format and the token cost
  python run.py fetch --products 1000        download until 1,000 products are saved in total
  python run.py fetch --products 7300        later: tops up to 7,300 (only the 6,300 new ones are downloaded)
  python run.py fetch-sellers                seller names (only useful with --buybox)

Products are the best sellers of eachy category in CATEGORIES, split evenly.
Each best-seller list is requested once (about 50 tokens) and saved in raw/_keepa/asin_queue.json, 
so later runs continue down the same lists instead of starting over.

Products requested 100 at a time
"""
import argparse, json, math, os, time
from datetime import date
from . import config
import keepa

# Adding a category later is fine: its best-seller list is fetched on the next run, and
# --products fills the emptiest categories first, so new ones catch up with the old ones.
CATEGORIES = {
    172282: "Electronics",
    1055398: "Home & Kitchen",
    165793011: "Toys & Games",
    3375251: "Sports & Outdoors",
    3760911: "Beauty",
    2619533011: "Pet Supplies",
    1064954: "Office Products",
    228013: "Tools & Home Improvement",
    15684181: "Automotive",
    165796011: "Baby",
    3760901: "Health & Household",
    2617941011: "Arts & Crafts",
    468642: "Video Games",
    11091801: "Musical Instruments",
    2972638011: "Patio Lawn & Garden",
    16310091: "Industrial & Scientific",
}
# Every field Keepa sends is saved (so nothing has to be re-downloaded later), except
# "data", which the keepa library adds as a parsed copy of "csv" with non-JSON values.
DROP = {"data"}
STATE_DIR = lambda: os.path.join(config.RAW_DIR, "_keepa")


def _slug(name):
    # Replace spaces and ampersands with underscores, lowercase, so the filename is safe and readable.
    return name.lower().replace(" & ", "_").replace(" ", "_")


def _load(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default


def _save(path, obj):
    # writes data to a JSON file safely
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, default=str)
    os.replace(tmp, path)


def _product_dicts(result):
    """Accept what keepa.query returns with raw=True (HTTP responses or JSON dicts)
    or raw=False (product dicts) and return plain Keepa product dicts."""
    out = []
    for r in result or []:
        if hasattr(r, "json"):
            r = r.json()
        if isinstance(r, dict) and "products" in r:
            out.extend(r["products"] or [])
        elif isinstance(r, dict) and "asin" in r:
            out.append(r)
    return out


def _jsonable(p):
    out = {k: v for k, v in p.items() if k not in DROP and v is not None}
    if out.get("offers"):
        out["offers"] = [{k: o.get(k) for k in ("offerId", "sellerId", "condition", "isFBA", "isPrime", "lastSeen")}
                         for o in out["offers"]]
    return out


RETRY_WAITS = [15, 30, 60, 120, 300, 600]


def _retry(what, fn, *args, **kw):
    """Run fn, retrying on network errors (dropped connections, timeouts, Keepa server hiccups).
    Saved batches are never affected; if every retry fails, re-running the command resumes."""
    for attempt, wait in enumerate([0] + RETRY_WAITS):
        if wait:
            print(f"  {what}: network problem ({last}); retrying in {wait}s "
                  f"(attempt {attempt + 1} of {len(RETRY_WAITS) + 1})", flush=True)
            time.sleep(wait)
        try:
            return fn(*args, **kw)
        except (KeyboardInterrupt, SystemExit, TypeError):
            raise
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:120]}"
    raise SystemExit(f"{what} kept failing ({last}). Check your internet connection, then run the same "
                     f"command again: everything saved so far is kept and it resumes where it stopped.")


def _api(key=None):
    key = key or os.environ.get("KEEPA_KEY")
    if not key:
        raise SystemExit("KEEPA_KEY is not set: add it to .env")
    return _retry("connecting to Keepa", keepa.Keepa, key)


def build_queue(api, categories, queue_path):
    queue = _load(queue_path, {})
    for cat_id, name in categories.items():
        if str(cat_id) in queue:
            continue # skip categories already in the queue file.
        print(f"best-seller list for {name} (about 50 tokens) ...", flush=True)
        asins = [a for a in _retry(f"best-seller list for {name}", api.best_sellers_query, str(cat_id), domain="US") if a]
        queue[str(cat_id)] = {"name": name, "asins": asins} # save with cat_id as key
        _save(queue_path, queue)
        print(f"  {len(asins):,} ASINs queued")
    return queue


def query_products(api, asins, a):
    kw = dict(domain="US", history=True, rating=not a.no_rating, wait=True, progress_bar=False)
    if a.buybox:
        kw["buybox"] = True
    if a.days:
        kw["days"] = a.days
    try:
        products = _product_dicts(_retry("product request", api.query, asins, raw=True, **kw))
    except TypeError:
        products = []
    if not products or "csv" not in products[0]:
        products = _product_dicts(_retry("product request", api.query, asins, **kw))
    return products


def fetch(a, api=None):
    os.makedirs(STATE_DIR(), exist_ok=True)
    api = api or _api()
    cats = CATEGORIES
    queue = build_queue(api, cats, os.path.join(STATE_DIR(), "asin_queue.json"))
    fetched_path = os.path.join(STATE_DIR(), "fetched.json")
    fetched = _load(fetched_path, {"asins": {}, "batches": 0})
    target = 5 if a.test else a.products

    ids = [str(c) for c in cats]
    have = {cid: sum(1 for c in fetched["asins"].values() if c == cid) for cid in ids}
    avail = {cid: [x for x in queue[cid]["asins"] if x not in fetched["asins"]] for cid in ids}
    take = {cid: 0 for cid in ids}
    for _ in range(max(target - len(fetched["asins"]), 0)):
        open_ids = [c for c in ids if take[c] < len(avail[c])]
        if not open_ids:
            print("note: the best-seller lists have run out; add categories to get more products")
            break
        c = min(open_ids, key=lambda c: have[c] + take[c])
        take[c] += 1
    plan = [(cid, avail[cid][: take[cid]]) for cid in ids if take[cid]]
    if a.test:
        cid = str(next(iter(cats)))
        plan = [(cid, [x for x in queue[cid]["asins"] if x not in fetched["asins"]][:5])]
    total = sum(len(t) for _, t in plan)
    have_all = len(fetched["asins"])
    print(f"have {have_all:,} products; downloading {total:,} more "
          f"(about {total:,}-{total * (1 + (2 if a.buybox else 0) + (0 if a.no_rating else 1)):,} tokens, ~{total / 20 / 60:.1f}-{total * (1 + (2 if a.buybox else 0) + (0 if a.no_rating else 1)) / 20 / 60:.1f} h at 20 tokens/min)")
    if not total:
        return

    t0, done = time.time(), 0
    for cid, todo in plan:
        name = queue[cid]["name"]
        for i in range(0, len(todo), a.batch_size):
            chunk = todo[i:i + a.batch_size]
            products = query_products(api, chunk, a)
            fetched["batches"] += 1
            path = os.path.join(config.RAW_DIR, f"{_slug(name)}_k{fetched['batches']:04d}.json")
            _save(path, {"category": name, "exported_at": str(date.today()), "source": "keepa_api",
                         "products": [_jsonable(p) for p in products]})
            for asin in chunk:
                fetched["asins"][asin] = cid
            _save(fetched_path, fetched)
            done += len(chunk)
            rate = done / max(time.time() - t0, 1) * 3600
            eta = (total - done) / rate if rate else 0
            left = getattr(api, "tokens_left", "?")
            print(f"  {os.path.basename(path)}: {len(products)} products | {done:,}/{total:,} | "
                  f"{rate:,.0f}/hour | ~{eta:.1f} h left | tokens left {left}", flush=True)
            if a.test:
                p = products[0] if products else {}
                csv = p.get("csv") or []
                print("\nTEST RESULT")
                print(f"  fields: {sorted(p.keys())}")
                print(f"  history series present: {sum(1 for c in csv if c)} of {len(csv)}")
                if a.buybox:
                    print(f"  Buy Box seller history entries: {len(p.get('buyBoxSellerIdHistory') or []) // 2}")
                print("  next: python run.py clean, then check the row counts it prints per batch")
                return


def fetch_sellers(a, api=None):
    """sellers are found from offer and buy box history. We do not save those
    because they cost extra tokens and would take longer to download."""
    import glob
    api = api or _api()
    path = os.path.join(config.RAW_DIR, "sellers.json")
    known = {s["sellerId"]: s for s in _load(path, {"sellers": []})["sellers"]}
    ids = set()
    for f in glob.glob(os.path.join(config.RAW_DIR, "*.json")):
        if f.endswith("sellers.json"):
            continue
        for p in _load(f, {}).get("products", []):
            h = p.get("buyBoxSellerIdHistory") or []
            ids |= {s for s in h[1::2] if s and s not in ("-1", "-2")}
    todo = sorted(ids - set(known))
    print(f"{len(ids):,} sellers seen, {len(todo):,} without a name yet")
    for i in range(0, len(todo), 100):
        res = _retry("seller lookup", api.seller_query, todo[i:i + 100], domain="US")
        for sid, s in (res or {}).items():
            known[sid] = {"sellerId": sid, "sellerName": (s or {}).get("sellerName")}
        _save(path, {"sellers": list(known.values())})
        print(f"  {min(i + 100, len(todo)):,}/{len(todo):,} looked up", flush=True)


def add_args(p):
    p.add_argument("--products", type=int, default=1000, help="total products to have when done")
    p.add_argument("--test", action="store_true", help="download 5 products and show what came back")
    p.add_argument("--days", type=int, default=1095, help="history to keep per product (default 3 years; 0 = all)")
    p.add_argument("--batch-size", type=int, default=100)
    p.add_argument("--buybox", action="store_true", help="also get Buy Box history (+2 tokens/product)")
    p.add_argument("--no-rating", action="store_true", help="skip rating/review history")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_args(ap)
    fetch(ap.parse_args())