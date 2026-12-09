"""
Web app backend (FastAPI). Run with `python run.py serve`.

Prices, history, ratings and the latest predictions come from PostgreSQL. A
product page's details (title, brand, image, category path) come from that
product's MongoDB document in one read. Also serves the built page from
web/dist. The Advanced page's queries are handled in query.py.
"""
import datetime as dt
import os

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from pydantic import BaseModel
from pymongo import MongoClient

from . import config, query
from .clean import _image_url

app = FastAPI()
mongo = MongoClient(config.MONGO_URL, serverSelectionTimeoutMS=2000)[config.MONGO_DB]
DIST = os.path.join(config.ROOT, "web", "dist")
SPARK_DAYS = 90

# Every product with its newest prediction (the latest `train` run) and its price a week before the data ends.
PRODUCTS = """
    SELECT p.asin, p.title, p.image_url, b.name AS brand, c.name AS category, p.root_category_id,
           pr.prob_drop::float, pr.current_price_cents / 100.0 AS price,
           pr.predicted_price_cents / 100.0 AS forecast, w.week_price,
           round(100 * (pr.current_price_cents / 100.0 - w.week_price) / nullif(w.week_price, 0), 1)::float AS change_pct
    FROM products p
    LEFT JOIN brands b ON b.brand_id = p.brand_id
    LEFT JOIN categories c ON c.category_id = p.root_category_id
    LEFT JOIN predictions pr ON pr.asin = p.asin
         AND pr.created_at = (SELECT max(created_at) FROM predictions)
    LEFT JOIN LATERAL (
        SELECT price_cents / 100.0 AS week_price FROM price_history h
        WHERE h.asin = p.asin AND h.price_type = 'NEW' AND h.ts < (SELECT max(ts)::date - 6 FROM price_history)
        ORDER BY h.ts DESC LIMIT 1) w ON true
"""

# The list's tabs: ordering, plus which products qualify.
SORTS = {"drop": ("prob_drop DESC", ""),
         "fall": ("change_pct", "AND change_pct < 0"),
         "rise": ("change_pct DESC", "AND change_pct > 0")}


def db():
    return psycopg.connect(config.PG_URL, row_factory=dict_row)


@app.get("/api/categories")
def categories():
    """Root categories with at least 20 products, for the filter chips."""
    with db() as c:
        return c.execute("""
            SELECT c.category_id, c.name FROM products p
            JOIN categories c ON c.category_id = p.root_category_id
            GROUP BY 1, 2 HAVING count(*) >= 20 ORDER BY 2
        """).fetchall()


@app.get("/api/products")
def products(q: str = "", category: int = 0, sort: str = "drop", offset: int = 0):
    """One page (48) of products with a prediction, each with a 90-day sparkline; sort is drop, fall or rise."""
    order, only = SORTS.get(sort, SORTS["drop"])
    sql = f"""
        SELECT *, count(*) OVER () AS total FROM ({PRODUCTS}) x
        WHERE prob_drop IS NOT NULL {only}
          AND (%(q)s = '' OR title ILIKE %(like)s OR brand ILIKE %(like)s)
          AND (%(cat)s = 0 OR root_category_id = %(cat)s)
        ORDER BY {order} NULLS LAST, asin
        LIMIT 48 OFFSET %(offset)s
    """
    with db() as c:
        rows = c.execute(sql, {"q": q, "like": f"%{q}%", "cat": category, "offset": offset}).fetchall()
        as_of, spark = sparklines(c, [r["asin"] for r in rows])
    for r in rows:
        r["spark"] = spark.get(r["asin"], [])
    return {"total": rows[0]["total"] if rows else 0, "as_of": as_of, "items": rows}


def sparklines(c, asins):
    """The last day of data, and the lowest new price on each of the 90 days before it, per product."""
    if not asins:
        return None, {}
    points = c.execute("""
        SELECT asin, ts, price_cents / 100.0 AS price FROM price_history
        WHERE asin = ANY(%s) AND price_type = 'NEW' ORDER BY asin, ts
    """, [asins]).fetchall()
    end = c.execute("SELECT max(ts)::date AS d FROM price_history").fetchone()["d"]
    days = [end - dt.timedelta(days=i) for i in range(SPARK_DAYS, -1, -1)]
    out = {}
    for asin in asins:
        pts = [p for p in points if p["asin"] == asin]
        series, i, price = [], 0, None
        for day in days:                      # carry each price forward until it changes
            while i < len(pts) and pts[i]["ts"].date() <= day:
                price = pts[i]["price"]
                i += 1
            series.append(price)
        out[asin] = series
    return end, out


@app.get("/api/movers")
def movers():
    """The biggest lowest-new-price changes over the last 7 days of data, for the ticker."""
    with db() as c:
        return c.execute("""
            WITH week AS (SELECT max(ts) - interval '7 days' AS start FROM price_history),
            now AS (  -- latest price of every product that changed this week
                SELECT DISTINCT ON (asin) asin, price_cents FROM price_history, week
                WHERE price_type = 'NEW' AND ts > week.start ORDER BY asin, ts DESC)
            SELECT p.asin, p.title, n.price_cents / 100.0 AS price,
                   round(100.0 * (n.price_cents - w.price_cents) / w.price_cents) AS change_pct
            FROM now n JOIN products p USING (asin)
            CROSS JOIN LATERAL (  -- its price when the week began
                SELECT price_cents FROM price_history h, week
                WHERE h.asin = n.asin AND price_type = 'NEW' AND ts <= week.start
                ORDER BY ts DESC LIMIT 1) w
            WHERE n.price_cents > 0 AND w.price_cents > 0 AND n.price_cents <> w.price_cents
            ORDER BY abs(n.price_cents - w.price_cents)::float / w.price_cents DESC
            LIMIT 16
        """).fetchall()


@app.get("/api/products/{asin}")
def product(asin: str, days: int = 365):
    """One product: details from MongoDB; prediction, rating, rank and price history from PostgreSQL."""
    with db() as c:
        p = c.execute(f"SELECT * FROM ({PRODUCTS}) x WHERE asin = %s", [asin]).fetchone()
        if not p:
            raise HTTPException(404, "No such product")
        p.update(c.execute("""
            SELECT (SELECT rating::float FROM rating_history WHERE asin = %(a)s AND rating IS NOT NULL
                    ORDER BY ts DESC LIMIT 1) AS rating,
                   (SELECT review_count FROM rating_history WHERE asin = %(a)s AND review_count IS NOT NULL
                    ORDER BY ts DESC LIMIT 1) AS reviews,
                   (SELECT sales_rank FROM sales_rank_history WHERE asin = %(a)s AND sales_rank IS NOT NULL
                    ORDER BY ts DESC LIMIT 1) AS rank
        """, {"a": asin}).fetchone())
        history = c.execute("""
            SELECT price_type, ts, price_cents / 100.0 AS price FROM price_history
            WHERE asin = %(a)s AND price_type IN ('NEW', 'AMAZON')
              AND ts >= (SELECT max(ts) FROM price_history WHERE asin = %(a)s) - make_interval(days => %(d)s)
            ORDER BY ts
        """, {"a": asin, "d": days}).fetchall()
    p["history"] = {t: [[h["ts"], h["price"]] for h in history if h["price_type"] == t] for t in ("NEW", "AMAZON")}
    # the product's own details, as Keepa sent them; the PostgreSQL copies stay if MongoDB is not running
    try:
        doc = mongo.products.find_one(asin, {"title": 1, "brand": 1, "images": 1, "imagesCSV": 1, "categoryTree": 1})
    except Exception:
        doc = None
    if doc:
        path = [c["name"] for c in doc.get("categoryTree") or []]
        p.update(title=doc.get("title") or p["title"], brand=doc.get("brand") or p["brand"],
                 image_url=_image_url(doc) or p["image_url"], category=path[0] if path else p["category"],
                 category_path=path)
    else:
        p["category_path"] = [p["category"]]
    return p


@app.get("/api/products/{asin}/raw")
def product_raw(asin: str):
    """The product's MongoDB document as Keepa sent it, with long lists cut short."""
    doc = mongo.products.find_one(asin)
    if not doc:
        raise HTTPException(404, "No MongoDB document for this product")
    return query.shorten(doc)


class Query(BaseModel):
    engine: str
    query: str


@app.get("/api/schema")
def schema(engine: str):
    return query.schema(engine)


@app.post("/api/query")
def run_query(q: Query):
    """Run the Advanced page's query, read-only. Problems come back as {"error"}."""
    try:
        return query.run(q.engine, q.query)
    except Exception as e:
        return {"error": str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__}


# The built page; every other path gets index.html.
if os.path.isdir(DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")))


@app.get("/{path:path}", include_in_schema=False)
def page(path: str):
    return FileResponse(os.path.join(DIST, "index.html"))
