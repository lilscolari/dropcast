-- DropCast relational warehouse (PostgreSQL), 14 tables.
-- Safe to run repeatedly: every object is created only if missing.

-- Directory tables ---------------------------------------------------------
CREATE TABLE IF NOT EXISTS categories (
  category_id   BIGINT PRIMARY KEY,
  parent_id     BIGINT REFERENCES categories (category_id),
  name          TEXT
);
CREATE TABLE IF NOT EXISTS brands (
  brand_id      BIGINT PRIMARY KEY,           -- hash of the cleaned brand name (Keepa has no brand id)
  name          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
  asin              CHAR(10) PRIMARY KEY,
  title             TEXT,
  brand_id          BIGINT REFERENCES brands (brand_id),
  root_category_id  BIGINT REFERENCES categories (category_id),
  release_date      DATE,
  image_url         TEXT                        -- first product image (for the web app)
);
CREATE TABLE IF NOT EXISTS product_categories (   -- bridge: many products <-> many categories
  asin         CHAR(10) REFERENCES products (asin),
  category_id  BIGINT   REFERENCES categories (category_id),
  PRIMARY KEY (asin, category_id)
);
CREATE TABLE IF NOT EXISTS sellers (
  seller_id   TEXT PRIMARY KEY,
  name        TEXT,
  is_amazon   BOOLEAN NOT NULL DEFAULT FALSE
);

-- Offers: which seller lists which product ----------------------------------
CREATE TABLE IF NOT EXISTS offers (
  asin        CHAR(10) REFERENCES products (asin),
  offer_id    INTEGER,
  seller_id   TEXT REFERENCES sellers (seller_id),
  condition   TEXT,
  is_fba      BOOLEAN,
  is_prime    BOOLEAN,
  last_seen   TIMESTAMP,
  PRIMARY KEY (asin, offer_id)
);

-- History tables (almost all of the 10M+ rows) -----------------------------
CREATE TABLE IF NOT EXISTS price_history (
  asin         CHAR(10) REFERENCES products (asin),
  ts           TIMESTAMP NOT NULL,             -- UTC, converted from Keepa minutes
  price_type   TEXT NOT NULL,                  -- AMAZON, NEW, USED, LIST, NEW_FBA, BUY_BOX
  price_cents  INTEGER,                        -- NULL = no offer at that moment
  PRIMARY KEY (asin, ts, price_type)           -- price_type in the key: types share timestamps
);
CREATE TABLE IF NOT EXISTS sales_rank_history (
  asin         CHAR(10) REFERENCES products (asin),
  category_id  BIGINT   REFERENCES categories (category_id),
  ts           TIMESTAMP NOT NULL,
  sales_rank   INTEGER,
  PRIMARY KEY (asin, category_id, ts)
);
CREATE TABLE IF NOT EXISTS rating_history (
  asin          CHAR(10) REFERENCES products (asin),
  ts            TIMESTAMP NOT NULL,
  rating        NUMERIC(2,1),
  review_count  INTEGER,
  PRIMARY KEY (asin, ts)
);
CREATE TABLE IF NOT EXISTS offer_count_history (
  asin         CHAR(10) REFERENCES products (asin),
  ts           TIMESTAMP NOT NULL,
  condition    TEXT NOT NULL,                  -- NEW or USED
  offer_count  INTEGER,
  PRIMARY KEY (asin, ts, condition)
);
CREATE TABLE IF NOT EXISTS buybox_history (
  asin       CHAR(10) REFERENCES products (asin),
  ts         TIMESTAMP NOT NULL,
  seller_id  TEXT REFERENCES sellers (seller_id),   -- NULL = no Buy Box at that moment
  PRIMARY KEY (asin, ts)
);

-- Calendar, pipeline bookkeeping, model output ----------------------------
CREATE TABLE IF NOT EXISTS dim_date (
  date_key         DATE PRIMARY KEY,
  year             INTEGER,
  month            INTEGER,
  day_of_week      INTEGER,
  is_black_friday  BOOLEAN,
  is_prime_day     BOOLEAN
);
CREATE TABLE IF NOT EXISTS ingestion_log (
  batch_id     TEXT PRIMARY KEY,               -- SHA-256 of the raw export file
  file_name    TEXT NOT NULL,
  category     TEXT,
  rows_loaded  BIGINT,
  loaded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS predictions (
  asin                   CHAR(10) REFERENCES products (asin),
  created_at             TIMESTAMP NOT NULL,
  model_version          TEXT NOT NULL,
  horizon_days           INTEGER NOT NULL,
  drop_threshold_pct     NUMERIC NOT NULL,
  prob_drop              NUMERIC,              -- P(price falls >= threshold within horizon)
  predicted_price_cents  INTEGER,              -- linear-regression price forecast at the horizon
  current_price_cents    INTEGER,
  PRIMARY KEY (asin, created_at, model_version)
);

-- databases created by an earlier version of this script lack image_url
ALTER TABLE products ADD COLUMN IF NOT EXISTS image_url TEXT;

CREATE INDEX IF NOT EXISTS price_history_ts_idx ON price_history (ts);
CREATE INDEX IF NOT EXISTS sales_rank_history_ts_idx ON sales_rank_history (ts);
CREATE INDEX IF NOT EXISTS products_root_idx ON products (root_category_id);
