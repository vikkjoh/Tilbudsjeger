"""Versioned SQLite foundation. No network or legacy database access."""
import sqlite3
from pathlib import Path

MIGRATIONS = {1: '''
CREATE TABLE stores(id INTEGER PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL DEFAULT '', UNIQUE(name,region));
CREATE TABLE products(id INTEGER PRIMARY KEY, name TEXT NOT NULL, brand TEXT, variant TEXT, package_amount TEXT, package_unit TEXT, category TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE source_records(id INTEGER PRIMARY KEY, source TEXT NOT NULL, external_key TEXT NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)), captured_at TEXT NOT NULL, UNIQUE(source,external_key,captured_at));
CREATE TABLE product_aliases(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), namespace TEXT NOT NULL, alias TEXT NOT NULL, UNIQUE(namespace,alias));
CREATE TABLE observations(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id), store_id INTEGER NOT NULL REFERENCES stores(id), source_id INTEGER NOT NULL REFERENCES source_records(id), price_ore INTEGER NOT NULL CHECK(price_ore>=0), before_ore INTEGER CHECK(before_ore>=0), currency TEXT NOT NULL DEFAULT 'NOK', basis TEXT NOT NULL CHECK(basis IN ('package','piece','kg','l')), member_required INTEGER NOT NULL CHECK(member_required IN (0,1)), valid_from TEXT NOT NULL, valid_to TEXT NOT NULL CHECK(valid_to>=valid_from), observed_at TEXT NOT NULL, conditions TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(conditions)), UNIQUE(product_id,store_id,price_ore,currency,basis,member_required,valid_from,valid_to,conditions));
CREATE INDEX observation_history ON observations(product_id,store_id,basis,member_required,valid_from);
CREATE TABLE observation_sources(observation_id INTEGER NOT NULL REFERENCES observations(id), source_id INTEGER NOT NULL REFERENCES source_records(id), PRIMARY KEY(observation_id,source_id));
CREATE TABLE campaigns(id INTEGER PRIMARY KEY, store_id INTEGER NOT NULL REFERENCES stores(id), source_id INTEGER NOT NULL REFERENCES source_records(id), name TEXT NOT NULL, kind TEXT NOT NULL, valid_from TEXT NOT NULL, valid_to TEXT NOT NULL CHECK(valid_to>=valid_from), terms TEXT NOT NULL CHECK(json_valid(terms)));
CREATE TABLE campaign_products(campaign_id INTEGER NOT NULL REFERENCES campaigns(id), product_id INTEGER NOT NULL REFERENCES products(id), PRIMARY KEY(campaign_id,product_id));
CREATE TABLE identity_review(id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES source_records(id), candidate_product_id INTEGER REFERENCES products(id), reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
'''}

def connect(path):
    path=Path(path)
    if path.name.lower()=='offers.sqlite3':
        raise ValueError('Legacy database is protected')
    db=sqlite3.connect(path)
    db.execute('PRAGMA foreign_keys=ON')
    try:
        version=db.execute('PRAGMA user_version').fetchone()[0]
        if version>max(MIGRATIONS): raise ValueError('Database version newer than code')
        if version==0 and db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]: raise ValueError('Unversioned nonempty database')
        for n in range(version+1,max(MIGRATIONS)+1):
            db.executescript('BEGIN IMMEDIATE;\n'+MIGRATIONS[n]+f'\nPRAGMA user_version={n};\nCOMMIT;')
        return db
    except Exception:
        db.close(); raise
