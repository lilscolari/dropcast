# DropCast data pipeline

Keepa API → cleaned tables → three warehouses → price predictions.

```
Keepa API ──fetch──► raw/ ──clean──► clean/ ──load──► PostgreSQL  (system of record, 14 tables, foreign keys)
                      │                          └──► DuckDB      (same tables, columnar; local file or MotherDuck)
                      └──────────────load────────────► MongoDB     (Keepa product documents, one per ASIN)
                                     clean/ ──train──► predictions table (read by the web app)
```

Every step can be re-run safely. `fetch` never downloads a product twice, `clean` skips files
it has already cleaned, and each warehouse keeps an `ingestion_log`, so a batch is never loaded twice.

---

## One-time setup (Windows; no Docker needed)

1. **Python 3.11 or 3.12** from python.org. Tick **"Add python.exe to PATH"** on the first screen.
2. **PostgreSQL** (Windows installer from postgresql.org): keep the defaults (port 5432) and note the
   password you choose for the `postgres` user. Then open **SQL Shell (psql)**, log in as `postgres`, and run:
   ```sql
   CREATE USER dropcast WITH PASSWORD 'dropcast';
   CREATE DATABASE dropcast OWNER dropcast;
   ```
3. **MongoDB Community Server** (.msi from mongodb.com): keep "Install as a Service" checked, and also
   tick **MongoDB Compass** to browse the documents.
4. **The project:** open a terminal in this folder and run
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   copy .env.example .env
   ```
5. **`.env`:** put your Keepa API key in `KEEPA_KEY`. The other defaults match steps 2 and 3.
   *Optional:* to use MotherDuck (DuckDB in the cloud) instead of a local DuckDB file, set
   `DUCKDB=md:dropcast` and put your token in `MOTHERDUCK_TOKEN`.

The scripts create everything else: folders, all 14 PostgreSQL tables and indexes, the MongoDB
database and indexes, and the DuckDB file. PostgreSQL and MongoDB run as Windows services, so
next time just `.venv\Scripts\activate` and run commands.

*(Mac: Postgres.app instead of the PostgreSQL installer, MongoDB via Homebrew,
`source .venv/bin/activate` and `cp` instead of `copy`.)*

---

## Getting the real data (Keepa API Starter, €49/month: 20 tokens/minute, 892,800 a month)

```
python run.py fetch --test               # 5 products: checks your key, the format and the token cost
python run.py clean                      # prints rows per batch -> rows per product
python run.py fetch --products 1000      # first 1,000 products (~1–2 hours)
python run.py all                        # clean + load into all three warehouses + train
```
Later, to reach 10M+ rows (≈8,600 products at ~1,160 history rows each; check after `--test`):
```
python run.py fetch --products 8600      # downloads only the new products (~6–13 hours)
python run.py all                        # cleans and loads only the new batches, then retrains
```
* **It's safe to stop.** Every 100 products are saved as their own file. Ctrl+C or a closed laptop
  loses at most the batch in progress; run the same command again to resume.
* **Keep the computer awake while it runs.** Keepa tokens expire after 60 minutes unused.
* Products are the best sellers of 8 categories (Electronics, Home & Kitchen, Toys & Games, Sports &
  Outdoors, Beauty, Pet Supplies, Office Products, Tools & Home Improvement), split evenly. Edit
  `CATEGORIES` in `dropcast/fetch_keepa.py` to change them.
* Each product costs about 1 token for history, possibly +1 for ratings. Buy Box history is **off**
  by default (it adds ~2 tokens per product); `--buybox` turns it on, and `fetch-sellers` then looks
  up the seller names. Without it, `buybox_history`, `sellers` and `offers` stay empty, which still
  leaves 11 filled tables. Other options: `--no-rating`, `--days 1095` (history kept per product;
  default 3 years).
* After the `--test` run, divide the rows `clean` printed by 5 to get rows per product, then
  10,000,000 ÷ that = how many products you need.

---

## Everyday commands

```
python run.py clean                              # new files in raw/ -> clean/
python run.py load --to postgres,duckdb,mongo    # clean/ -> warehouses (skips what's already loaded)
python run.py train                              # train both models, write predictions
python run.py status                             # row counts in each warehouse
python run.py all                                # clean + load + train
python run.py reset                              # empty the warehouses and clean/ (keeps raw/)
```
`train` options: `--window-days 730` (days of history used as training rows) and `--max-products N`
(train on fewer products for quick runs or low memory).

---

## Web app

A FastAPI backend (`dropcast/api.py`) and a React page (`web/`) that show the latest predictions: a ranked,
searchable product list, and a page per product with its price history chart and its raw MongoDB document.
The **Advanced** page runs your own queries against PostgreSQL or DuckDB (SQL) or MongoDB (a JSON find /
aggregate request). Queries are read-only: one statement, in a read-only transaction that is rolled back
(PostgreSQL); a read-only file with file access off (DuckDB); no `$out` / `$merge` / JavaScript (MongoDB).
Needs Node.js once, to build the page; PostgreSQL must be loaded and `train` run first.
```
cd web
npm install
npm run build
cd ..
python run.py serve                              # http://localhost:8000
```
While editing the page, `npm run dev` (in `web/`) gives a live-reloading copy that talks to the running backend.

---

## Expected sizes

Estimates assume ~1,160 history rows per product without Buy Box history. Products vary, so
`fetch --test` gives the real ratio.

| | 1,000 products | 8,600 products |
| --- | --- | --- |
| History rows | ~1.2M | ~10M |
| Keepa tokens (1–2 per product) | ~1,400–2,400 → ~1–2 h | ~7,600–15,200 more → ~6–13 h |
| Share of the 892,800 monthly tokens | under 0.3% | about 1–2% in total |
| Raw downloads (`raw/`) | ~25–45 MB | ~220–380 MB |
| Cleaned files (`clean/`) | ~6 MB | ~50 MB |
| PostgreSQL | ~180 MB | ~1.5 GB |
| MongoDB | ~25–55 MB | ~250–450 MB (estimate) |
| DuckDB | ~25–55 MB | ~200–400 MB (estimate) |
| Training memory | ~0.6 GB | ~4.5 GB (2-year window; use `--max-products` on a small laptop) |

Total disk: about 0.3 GB at 1,000 products, about 2.5–3 GB at 8,600.

---

## Schema (PostgreSQL, 14 tables)

| Group | Tables |
| --- | --- |
| Directory | `products` (PK asin, with `image_url`), `categories` (self-referencing tree), `brands`, `sellers`, `product_categories` (bridge) |
| Listings | `offers` (PK asin, offer_id; empty unless offers are downloaded, which costs extra tokens) |
| History (≈10M+ rows) | `price_history` (PK asin, ts, **price_type**), `sales_rank_history` (PK asin, category_id, ts), `rating_history`, `offer_count_history`, `buybox_history` |
| Running the system | `dim_date` (calendar + Black Friday / Prime Day flags), `ingestion_log`, `predictions` |

`price_history`'s key includes `price_type` because several prices (Amazon, new, Buy Box…) often
change at the same moment. DuckDB has the same tables without foreign keys. MongoDB stores each product
as Keepa sent it (`_id` = ASIN), with indexes on `rootCategory`, `categories` and `brand`.
`dim_date`'s Prime Day dates are placeholders (mid-July); edit them in `dropcast/clean.py`.

## Models (`dropcast/model.py`)

Daily snapshots per product (Buy Box price, else lowest new price) with features such as price vs.
its 7/30/90-day average and 90-day low/high, recent change, days since the last change, sales-rank
trend, seller count, rating, and days to Black Friday. Train on older days, test on the last 90, with
a 14-day gap so no label leaks.

1. **Price forecast (MVP):** linear regression for the price 14 days ahead.
2. **Drop classifier:** probability of a 10%+ drop within 14 days. Logistic regression baseline and a
   random forest; whichever scores better is kept.

`train` prints the test scores; `local/models/metrics.json` holds the latest numbers, and
`dropcast_models.joblib` is for the FastAPI service.
