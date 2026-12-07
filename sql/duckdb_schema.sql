-- DropCast columnar warehouse (DuckDB / MotherDuck).
-- Same tables as PostgreSQL but no foreign keys: this copy is for fast scans,
-- and relationships are already enforced in PostgreSQL. Primary keys are kept
-- only so a re-run can skip rows it already has (INSERT OR IGNORE).

CREATE TABLE IF NOT EXISTS categories (category_id BIGINT PRIMARY KEY, parent_id BIGINT, name VARCHAR);
CREATE TABLE IF NOT EXISTS brands (brand_id BIGINT PRIMARY KEY, name VARCHAR);
CREATE TABLE IF NOT EXISTS products (asin VARCHAR PRIMARY KEY, title VARCHAR, brand_id BIGINT,
  root_category_id BIGINT, release_date DATE, image_url VARCHAR);
CREATE TABLE IF NOT EXISTS product_categories (asin VARCHAR, category_id BIGINT, PRIMARY KEY (asin, category_id));
CREATE TABLE IF NOT EXISTS sellers (seller_id VARCHAR PRIMARY KEY, name VARCHAR, is_amazon BOOLEAN);
CREATE TABLE IF NOT EXISTS offers (asin VARCHAR, offer_id INTEGER, seller_id VARCHAR, condition VARCHAR,
  is_fba BOOLEAN, is_prime BOOLEAN, last_seen TIMESTAMP, PRIMARY KEY (asin, offer_id));
CREATE TABLE IF NOT EXISTS price_history (asin VARCHAR, ts TIMESTAMP, price_type VARCHAR, price_cents INTEGER,
  PRIMARY KEY (asin, ts, price_type));
CREATE TABLE IF NOT EXISTS sales_rank_history (asin VARCHAR, category_id BIGINT, ts TIMESTAMP, sales_rank INTEGER,
  PRIMARY KEY (asin, category_id, ts));
CREATE TABLE IF NOT EXISTS rating_history (asin VARCHAR, ts TIMESTAMP, rating DECIMAL(2,1), review_count INTEGER,
  PRIMARY KEY (asin, ts));
CREATE TABLE IF NOT EXISTS offer_count_history (asin VARCHAR, ts TIMESTAMP, condition VARCHAR, offer_count INTEGER,
  PRIMARY KEY (asin, ts, condition));
CREATE TABLE IF NOT EXISTS buybox_history (asin VARCHAR, ts TIMESTAMP, seller_id VARCHAR, PRIMARY KEY (asin, ts));
CREATE TABLE IF NOT EXISTS dim_date (date_key DATE PRIMARY KEY, year INTEGER, month INTEGER, day_of_week INTEGER,
  is_black_friday BOOLEAN, is_prime_day BOOLEAN);
CREATE TABLE IF NOT EXISTS ingestion_log (batch_id VARCHAR PRIMARY KEY, file_name VARCHAR, category VARCHAR,
  rows_loaded BIGINT, loaded_at TIMESTAMP DEFAULT current_timestamp);
CREATE TABLE IF NOT EXISTS predictions (asin VARCHAR, created_at TIMESTAMP, model_version VARCHAR,
  horizon_days INTEGER, drop_threshold_pct DECIMAL(5,2), prob_drop DOUBLE, predicted_price_cents INTEGER,
  current_price_cents INTEGER, PRIMARY KEY (asin, created_at, model_version));
