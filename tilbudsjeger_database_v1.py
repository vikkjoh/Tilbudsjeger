"""Isolert SQLite-grunnlag for kundeavispriser og kildesporing."""

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

MIGRATION_V1 = """
CREATE TABLE stores (
    id INTEGER PRIMARY KEY,
    chain TEXT NOT NULL,
    scope TEXT NOT NULL,
    UNIQUE (chain, scope)
) STRICT;

CREATE TABLE products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name TEXT NOT NULL,
    brand TEXT,
    variant TEXT,
    package TEXT,
    category TEXT
) STRICT;

CREATE TABLE source_records (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    catalog TEXT NOT NULL,
    record_key TEXT NOT NULL,
    source_url TEXT,
    raw_json TEXT NOT NULL CHECK (json_valid(raw_json)),
    UNIQUE (source, catalog, record_key, raw_json)
) STRICT;

CREATE TABLE product_aliases (
    source TEXT NOT NULL,
    alias TEXT NOT NULL,
    product_id INTEGER NOT NULL REFERENCES products(id),
    PRIMARY KEY (source, alias)
) STRICT;

CREATE TABLE observations (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    valid_from TEXT NOT NULL CHECK (date(valid_from, '+0 days') IS valid_from),
    valid_through TEXT NOT NULL CHECK (date(valid_through, '+0 days') IS valid_through),
    price_basis TEXT NOT NULL CHECK (price_basis IN ('package', 'piece', 'kg', 'litre')),
    member_only INTEGER NOT NULL CHECK (member_only IN (0, 1)),
    conditions_json TEXT NOT NULL DEFAULT '{}' CHECK (json_type(conditions_json) = 'object'),
    price_ore INTEGER NOT NULL CHECK (price_ore > 0),
    before_price_ore INTEGER CHECK (before_price_ore > 0),
    CHECK (valid_from <= valid_through)
) STRICT;

-- Førpris er del av identiteten. Motstridende kilder kan dermed bevares.
CREATE UNIQUE INDEX observation_identity ON observations (
    product_id, store_id, valid_from, valid_through, price_basis,
    member_only, conditions_json, price_ore, coalesce(before_price_ore, 0)
);

CREATE TABLE observation_sources (
    observation_id INTEGER NOT NULL REFERENCES observations(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    PRIMARY KEY (observation_id, source_record_id)
) STRICT;

CREATE TABLE campaigns (
    id INTEGER PRIMARY KEY,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    campaign_type TEXT NOT NULL,
    description TEXT NOT NULL,
    valid_from TEXT CHECK (valid_from IS NULL OR date(valid_from, '+0 days') IS valid_from),
    valid_through TEXT CHECK (valid_through IS NULL OR date(valid_through, '+0 days') IS valid_through),
    CHECK (valid_from <= valid_through)
) STRICT;

CREATE TABLE campaign_products (
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    PRIMARY KEY (campaign_id, product_id)
) STRICT;

CREATE TABLE identity_review (
    id INTEGER PRIMARY KEY,
    source_record_id INTEGER NOT NULL REFERENCES source_records(id),
    candidate_product_id INTEGER REFERENCES products(id),
    reason TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1))
) STRICT;
"""


def open_database(path: str | Path) -> sqlite3.Connection:
    """Åpne en V1-database med fremmednøkler og atomisk migrering."""
    path = Path(path)
    if path.name.casefold() == "offers.sqlite3" or path.resolve().name.casefold() == "offers.sqlite3":
        raise ValueError("Den gamle databasen offers.sqlite3 skal bevares urørt.")

    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError(f"Databasen har en nyere skjemaversjon ({version}).")
        if version == 0:
            existing = connection.execute(
                "SELECT name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
            if existing:
                raise ValueError("Databasen har ukjent skjema. Bruk en egen fil for V1.")
            # executescript ville ha avsluttet den aktive transaksjonen.
            for statement in MIGRATION_V1.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute("PRAGMA user_version = 1")
        connection.commit()
        connection.isolation_level = ""
    except BaseException:
        connection.close()
        raise
    return connection
