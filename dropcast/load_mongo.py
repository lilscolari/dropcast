"""Load raw Keepa product documents into MongoDB, one document per product keyed by ASIN.

MongoDB keeps the data as Keepa sends it (price arrays, sales ranks, offers) so a
product page can be read in one lookup with no joins. Documents are upserted by
ASIN, so loading the same product twice replaces it instead of duplicating it,
and an ingestion_log collection records which batches are already in.
"""
import json
from datetime import datetime, timezone
from . import config
from pymongo import MongoClient
from pymongo import ReplaceOne


def connect():
    return MongoClient(config.MONGO_URL)[config.MONGO_DB]


def ensure_indexes(db):
    db.products.create_index("rootCategory")
    db.products.create_index("categories")
    db.products.create_index("brand")


def load_batch(db, batch_id, meta, raw_path):
    if db.ingestion_log.find_one({"_id": batch_id}):
        return None
    with open(raw_path) as f:
        batch = json.load(f)
    products = batch["products"] if isinstance(batch, dict) else batch
    now = datetime.now(timezone.utc)
    ops = []
    for p in products:
        if not p.get("asin"):
            continue
        doc = dict(p, _id=p["asin"], source_batch=batch_id, loaded_at=now)
        ops.append(ReplaceOne({"_id": doc["_id"]}, doc, upsert=True))
    for i in range(0, len(ops), 500):                    # keep each request a manageable size
        db.products.bulk_write(ops[i:i + 500], ordered=False)
    db.ingestion_log.insert_one({"_id": batch_id, "file_name": meta["file"], "category": meta.get("category"),
                                 "documents": len(ops), "loaded_at": now})
    return len(ops)


def counts(db):
    return {"products": db.products.estimated_document_count(),
            "ingestion_log": db.ingestion_log.estimated_document_count()}
