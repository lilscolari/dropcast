"""Clean one raw Keepa batch file into tables that every warehouse loads from.

What cleaning does:
  * Keepa minutes -> UTC timestamps
  * -1 ("no offer / no data") -> null, so averages are not dragged down by fake prices
  * prices stay integer cents; ratings 45 -> 4.5
  * Buy Box price = price + shipping (Keepa stores those entries as triplets)
  * placeholder rows for categories/sellers that are referenced but missing (keeps foreign keys valid)
"""
import hashlib, json, os
import numpy as np
import pandas as pd
from . import keepa as K
import pyarrow

TABLES = ["categories", "brands", "products", "product_categories", "sellers", "offers",
          "price_history", "sales_rank_history", "rating_history", "offer_count_history", "buybox_history"]
KEYS = { # primary keys to remove duplicate rows
    "categories": ["category_id"], "brands": ["brand_id"], "products": ["asin"],
    "product_categories": ["asin", "category_id"], "sellers": ["seller_id"], "offers": ["asin", "offer_id"],
    "price_history": ["asin", "ts", "price_type"], "sales_rank_history": ["asin", "category_id", "ts"],
    "rating_history": ["asin", "ts"], "offer_count_history": ["asin", "ts", "condition"],
    "buybox_history": ["asin", "ts"],
}


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def brand_id(name):
    """Use 13 hex digits of cleaned brand name"""
    clean = " ".join(str(name).split()).lower()
    return int(hashlib.md5(clean.encode()).hexdigest()[:13], 16)


def _ts(t):
    return pd.to_datetime(K.keepa_to_datetime(t))


def _image_url(p):
    """First product image. Older Keepa responses use imagesCSV ("a.jpg,b.jpg"),
    newer ones an images list of objects; both name files on Amazon's image server."""
    name = None
    if p.get("imagesCSV"):
        name = str(p["imagesCSV"]).split(",")[0].strip()
    elif p.get("images"):
        first = p["images"][0]
        name = first if isinstance(first, str) else (first.get("l") or first.get("m") or first.get("s"))
    return f"https://m.media-amazon.com/images/I/{name}" if name else None


def _series_df(asin, arr, width=2):
    t, v = K.split_series(arr, width)
    if len(t) == 0:
        return None
    return pd.DataFrame({"asin": asin, "ts": _ts(t), "value": v})


def clean_batch(raw_path, sellers_path=None):
    with open(raw_path) as f:
        batch = json.load(f)
    products = batch["products"] if isinstance(batch, dict) else batch
    out = {t: [] for t in TABLES}
    recs = {"products": [], "product_categories": [], "offers": []}
    cats, brands = {}, {}

    for p in products:
        asin = (p.get("asin") or "").strip()
        if len(asin) != 10:
            continue
        parent = None
        for node in p.get("categoryTree") or []:
            cats[int(node["catId"])] = (parent, node.get("name"))
            parent = int(node["catId"])
        b = (p.get("brand") or "").strip()
        bid = brand_id(b) if b else None
        if bid is not None:
            brands[bid] = " ".join(b.split())
        rd = p.get("releaseDate")
        release = pd.to_datetime(str(rd), format="%Y%m%d", errors="coerce") if rd and rd > 0 else pd.NaT
        root = p.get("rootCategory")
        root = int(root) if root not in (None, 0, -1) else None
        recs["products"].append({
            "asin": asin, "title": (p.get("title") or "").strip() or None, "brand_id": bid,
            "root_category_id": root, "release_date": release, "image_url": _image_url(p)})
        for c in p.get("categories") or []:
            recs["product_categories"].append({"asin": asin, "category_id": int(c)})

        csv = p.get("csv") or []
        for idx, (ptype, width) in K.PRICE_TYPES.items():
            if idx < len(csv) and csv[idx]:
                d = _series_df(asin, csv[idx], width)
                d["price_type"] = ptype
                d["price_cents"] = d.pop("value").where(lambda v: v >= 0)
                out["price_history"].append(d)

        for cat, arr in (p.get("salesRanks") or {}).items():
            d = _series_df(asin, arr)
            if d is not None:
                d["category_id"] = int(cat)
                d["sales_rank"] = d.pop("value").where(lambda v: v > 0)
                out["sales_rank_history"].append(d)

        r = _series_df(asin, csv[K.RATING]) if len(csv) > K.RATING and csv[K.RATING] else None
        n = _series_df(asin, csv[K.COUNT_REVIEWS]) if len(csv) > K.COUNT_REVIEWS and csv[K.COUNT_REVIEWS] else None
        if r is not None or n is not None:
            r = r.rename(columns={"value": "rating"}) if r is not None else pd.DataFrame(columns=["asin", "ts", "rating"])
            n = n.rename(columns={"value": "review_count"}) if n is not None else pd.DataFrame(columns=["asin", "ts", "review_count"])
            d = r.merge(n, on=["asin", "ts"], how="outer")
            d["rating"] = (d["rating"].where(d["rating"] >= 0) / 10).round(1)
            d["review_count"] = d["review_count"].where(d["review_count"] >= 0)
            out["rating_history"].append(d)

        for idx, cond in ((K.COUNT_NEW, "NEW"), (K.COUNT_USED, "USED")):
            if idx < len(csv) and csv[idx]:
                d = _series_df(asin, csv[idx])
                d["condition"] = cond
                d["offer_count"] = d.pop("value").where(lambda v: v >= 0)
                out["offer_count_history"].append(d)

        bb = p.get("buyBoxSellerIdHistory") or []
        if bb:
            t = np.array(bb[0::2], dtype=np.int64)
            s = pd.Series(bb[1::2][: len(t)], dtype="object")
            out["buybox_history"].append(pd.DataFrame({
                "asin": asin, "ts": _ts(t[: len(s)]),
                "seller_id": s.where(~s.isin(["-1", "-2"]))}))  # -1/-2 = no Buy Box / out of stock

        for o in p.get("offers") or []:
            recs["offers"].append({
                "asin": asin, "offer_id": int(o["offerId"]), "seller_id": str(o["sellerId"]),
                "condition": "NEW" if o.get("condition", 1) == 1 else "USED",
                "is_fba": bool(o.get("isFBA")), "is_prime": bool(o.get("isPrime")),
                "last_seen": _ts([o["lastSeen"]])[0] if o.get("lastSeen") else pd.NaT})

    t = {k: (pd.concat(v, ignore_index=True) if v else pd.DataFrame()) for k, v in out.items()}
    for k, rows in recs.items():
        df = pd.DataFrame(rows)
        for col in ("brand_id", "root_category_id", "category_id", "offer_id"):
            if col in df:
                df[col] = pd.array([None if v is None or v != v else int(v) for v in df[col].astype(object)], dtype="Int64")
        t[k] = df

    names = {}
    if sellers_path and os.path.exists(sellers_path):
        with open(sellers_path) as f:
            names = {s["sellerId"]: s.get("sellerName") for s in json.load(f)["sellers"]}
    used = set()
    for k in ("offers", "buybox_history"):
        if len(t[k]):
            used |= set(t[k]["seller_id"].dropna())
    t["sellers"] = pd.DataFrame({"seller_id": sorted(used)})
    t["sellers"]["name"] = t["sellers"]["seller_id"].map(names)
    t["sellers"]["is_amazon"] = t["sellers"]["seller_id"].eq("ATVPDKIKX0DER")

    for k, col in (("products", "root_category_id"), ("product_categories", "category_id"), ("sales_rank_history", "category_id")):
        if len(t[k]):
            for c in t[k][col].dropna().astype(int).unique():
                cats.setdefault(int(c), (None, None))
    t["categories"] = pd.DataFrame([{"category_id": c, "parent_id": pv, "name": nm} for c, (pv, nm) in cats.items()])
    t["brands"] = pd.DataFrame({"brand_id": pd.array(list(brands), dtype="Int64"), "name": list(brands.values())})
    t["categories"]["category_id"] = pd.array([int(x) for x in t["categories"]["category_id"]], dtype="Int64") if len(t["categories"]) else t["categories"].get("category_id")
    if len(t["categories"]):
        t["categories"]["parent_id"] = pd.array([None if v is None or v != v else int(v) for v in t["categories"]["parent_id"].astype(object)], dtype="Int64")

    cols = {
        "price_history": ["asin", "ts", "price_type", "price_cents"],
        "sales_rank_history": ["asin", "category_id", "ts", "sales_rank"],
        "rating_history": ["asin", "ts", "rating", "review_count"],
        "offer_count_history": ["asin", "ts", "condition", "offer_count"],
        "buybox_history": ["asin", "ts", "seller_id"],
    }
    report = {}
    for k in TABLES:
        df = t[k]
        if not len(df):
            report[k] = {"rows": 0}; continue
        if k in cols:
            df = df[cols[k]]
        before = len(df)
        df = df.drop_duplicates(subset=KEYS[k], keep="last").reset_index(drop=True)
        for c in df.columns:
            if c.endswith(("_cents", "_rank", "_count", "_id")) and c != "seller_id" and df[c].dtype.kind in "fi":
                df[c] = df[c].astype("Int64")
        t[k] = df
        report[k] = {"rows": len(df), "duplicates_dropped": before - len(df)}
        if "ts" in df:
            report[k]["null_values"] = int(df.iloc[:, -1].isna().sum())
    return t, report


def write_tables(tables, out_dir):
    """Parquet when pyarrow is installed (normal case), gzip CSV otherwise."""
    os.makedirs(out_dir, exist_ok=True)
    try:
        fmt = "parquet"
    except ImportError:
        fmt = "csv.gz"
    for name, df in tables.items():
        if df is None or not len(df.columns):
            continue
        path = os.path.join(out_dir, f"{name}.{fmt}")
        if fmt == "parquet":
            df.to_parquet(path, index=False)
        else:
            df.to_csv(path, index=False, compression="gzip")
    return fmt


INT_COLS = ["category_id", "parent_id", "brand_id", "root_category_id", "offer_id", "price_cents",
            "sales_rank", "review_count", "offer_count", "year", "month", "day_of_week",
            "predicted_price_cents", "current_price_cents", "horizon_days"]


def read_table(clean_dir, name):
    for ext in (".parquet", ".csv.gz"):
        path = os.path.join(clean_dir, name + ext)
        if os.path.exists(path):
            if ext == ".parquet":
                df = pd.read_parquet(path)
            else:
                try:
                    head = pd.read_csv(path, nrows=0).columns
                except pd.errors.EmptyDataError:
                    return pd.DataFrame()
                df = pd.read_csv(path, dtype={c: "Int64" for c in INT_COLS if c in head})
            for c in ("ts", "release_date", "last_seen"):
                if c in df:
                    df[c] = pd.to_datetime(df[c])
            return df
    return pd.DataFrame()


def dim_date(start="2018-01-01", end="2027-12-31"):
    d = pd.DataFrame({"date_key": pd.date_range(start, end, freq="D")})
    d["year"] = d.date_key.dt.year
    d["month"] = d.date_key.dt.month
    d["day_of_week"] = d.date_key.dt.dayofweek + 1
    # Black Friday = 4th Thursday of November + 1 day; flag the surrounding week through Cyber Monday
    def black_friday(y):
        nov1 = pd.Timestamp(y, 11, 1)
        first_thu = nov1 + pd.Timedelta(days=(3 - nov1.weekday()) % 7)
        return first_thu + pd.Timedelta(days=22) # 4th Thursday + 1 day
    bf = {y: black_friday(y) for y in d.year.unique()}
    d["is_black_friday"] = [(x >= bf[x.year] - pd.Timedelta(days=4)) & (x <= bf[x.year] + pd.Timedelta(days=3)) for x in d.date_key]
    # Prime Day dates vary by year; this is a placeholder window (mid-July)
    d["is_prime_day"] = (d.month == 7) & d.date_key.dt.day.between(15, 17)
    d["date_key"] = d.date_key.dt.date
    return d