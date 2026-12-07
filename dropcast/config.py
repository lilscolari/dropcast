"""
DATA_DIR      folder holding raw/ and clean/
PG_URL        PostgreSQL connection string
MONGO_URL     MongoDB connection string
MONGO_DB      MongoDB database name
DUCKDB        a local file path (e.g. data/dropcast.duckdb) or "md:dropcast" for MotherDuck
MOTHERDUCK_TOKEN  needed only when DUCKDB starts with "md:"
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_dotenv(path):
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(os.path.join(ROOT, ".env"))

DATA_DIR = os.path.expanduser(os.environ.get("DATA_DIR", os.path.join(ROOT, "data")))
RAW_DIR = os.path.join(DATA_DIR, "raw")
CLEAN_DIR = os.path.join(DATA_DIR, "clean")
PG_URL = os.environ.get("PG_URL", "postgresql://dropcast:dropcast@localhost:5432/dropcast")
MONGO_URL = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
MONGO_DB = os.environ.get("MONGO_DB", "dropcast")
DUCKDB = os.environ.get("DUCKDB", os.path.join(ROOT, "local", "dropcast.duckdb"))
SQL_DIR = os.path.join(ROOT, "sql")
