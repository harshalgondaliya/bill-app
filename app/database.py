"""Database access for Bhumi Ice-Cream.

SQLite remains the safe local-development default. Set DATABASE_URL to a
PostgreSQL URL (Neon/Supabase, for example) for cloud deployment.
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_DIR = BASE_DIR / "database"
DATABASE_FILE = DATABASE_DIR / "ice_cream.db"
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
USE_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))


class CompatCursor:
    def __init__(self, cursor, buffered=None):
        self._cursor = cursor
        self._buffered = buffered
        self.lastrowid = buffered.get("id") if buffered else None

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def fetchone(self):
        if self._buffered is not None:
            row, self._buffered = self._buffered, None
            return row
        return self._cursor.fetchone()

    def fetchall(self):
        if self._buffered is not None:
            row, self._buffered = self._buffered, None
            return [row] + self._cursor.fetchall()
        return self._cursor.fetchall()


class PostgresConnection:
    """Small adapter retaining the existing sqlite-style execute API."""
    def __init__(self, connection):
        self._connection = connection

    def execute(self, sql: str, params=()):
        statement = sql.strip()
        upper = statement.upper()
        if upper.startswith("PRAGMA"):
            return CompatCursor(self._connection.cursor())
        if upper == "BEGIN IMMEDIATE":
            statement = "BEGIN"
        statement = statement.replace("?", "%s")
        wants_id = upper.startswith("INSERT INTO BILLS") and "RETURNING" not in upper
        if wants_id:
            statement += " RETURNING id"
        cur = self._connection.cursor()
        cur.execute(statement, tuple(params or ()))
        buffered = cur.fetchone() if wants_id else None
        return CompatCursor(cur, buffered)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


def get_connection():
    if USE_POSTGRES:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("PostgreSQL is configured but psycopg is missing. Install requirements.txt.") from exc
        conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=15)
        return PostgresConnection(conn)
    DATABASE_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_FILE, timeout=20)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def _create_sqlite_tables(con):
    con.execute("""CREATE TABLE IF NOT EXISTS settings(
        id INTEGER PRIMARY KEY CHECK(id=1), business_name TEXT NOT NULL DEFAULT 'Bhumi Ice-Cream',
        factory_name TEXT, address TEXT, phone TEXT, email TEXT, gstin TEXT,
        state TEXT, state_code TEXT, place_of_supply TEXT, logo_path TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS products(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, price REAL NOT NULL,
        hsn_code TEXT, unit TEXT NOT NULL DEFAULT 'PCS', active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("""CREATE TABLE IF NOT EXISTS distributors(
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, phone TEXT, address TEXT,
        aadhaar TEXT, gstin TEXT, state TEXT, state_code TEXT,
        opening_balance REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("""CREATE TABLE IF NOT EXISTS bills(
        id INTEGER PRIMARY KEY AUTOINCREMENT, bill_number TEXT NOT NULL UNIQUE,
        distributor_id INTEGER NOT NULL, bill_date TEXT NOT NULL, notes TEXT,
        online_payment REAL NOT NULL DEFAULT 0, payment_method TEXT, payment_reference TEXT,
        distributor_percent REAL NOT NULL DEFAULT 40,
        distributor_share REAL NOT NULL DEFAULT 0, our_share REAL NOT NULL DEFAULT 0,
        final_amount REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT, FOREIGN KEY(distributor_id) REFERENCES distributors(id))""")
    con.execute("""CREATE TABLE IF NOT EXISTS bill_items(
        id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
        quantity INTEGER NOT NULL, rate REAL NOT NULL, amount REAL NOT NULL,
        item_type TEXT NOT NULL DEFAULT 'outgoing',
        FOREIGN KEY(bill_id) REFERENCES bills(id), FOREIGN KEY(product_id) REFERENCES products(id))""")
    con.execute("""CREATE TABLE IF NOT EXISTS payments(
        id INTEGER PRIMARY KEY AUTOINCREMENT, distributor_id INTEGER NOT NULL,
        payment_date TEXT NOT NULL, amount REAL NOT NULL, payment_method TEXT,
        reference TEXT, notes TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(distributor_id) REFERENCES distributors(id))""")
    con.execute("""CREATE TABLE IF NOT EXISTS expenses(
        id INTEGER PRIMARY KEY AUTOINCREMENT, expense_date TEXT NOT NULL, category TEXT NOT NULL,
        description TEXT, amount REAL NOT NULL, payment_method TEXT, reference TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    # Add columns used by current releases to older local databases, without rewriting data.
    migrations = {
        "products": [("hsn_code", "TEXT"), ("unit", "TEXT NOT NULL DEFAULT 'PCS'"), ("active", "INTEGER NOT NULL DEFAULT 1")],
        "distributors": [("aadhaar", "TEXT"), ("gstin", "TEXT"), ("state", "TEXT"), ("state_code", "TEXT"), ("opening_balance", "REAL NOT NULL DEFAULT 0"), ("active", "INTEGER NOT NULL DEFAULT 1")],
        "bills": [("notes", "TEXT"), ("online_payment", "REAL NOT NULL DEFAULT 0"), ("payment_method", "TEXT"), ("payment_reference", "TEXT"), ("distributor_percent", "REAL NOT NULL DEFAULT 40"), ("distributor_share", "REAL NOT NULL DEFAULT 0"), ("our_share", "REAL NOT NULL DEFAULT 0"), ("final_amount", "REAL NOT NULL DEFAULT 0"), ("created_at", "TEXT"), ("updated_at", "TEXT")],
        "bill_items": [("item_type", "TEXT NOT NULL DEFAULT 'outgoing'")],
    }
    for table, columns in migrations.items():
        existing = {r["name"] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, definition in columns:
            if name not in existing:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    con.execute("INSERT OR IGNORE INTO settings(id,business_name) VALUES(1,'Bhumi Ice-Cream')")


def _create_postgres_tables(con):
    statements = [
        "CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), business_name TEXT NOT NULL DEFAULT 'Bhumi Ice-Cream', factory_name TEXT, address TEXT, phone TEXT, email TEXT, gstin TEXT, state TEXT, state_code TEXT, place_of_supply TEXT, logo_path TEXT)",
        "CREATE TABLE IF NOT EXISTS products(id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, price DOUBLE PRECISION NOT NULL, hsn_code TEXT, unit TEXT NOT NULL DEFAULT 'PCS', active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS distributors(id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, phone TEXT, address TEXT, aadhaar TEXT, gstin TEXT, state TEXT, state_code TEXT, opening_balance DOUBLE PRECISION NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS bills(id BIGSERIAL PRIMARY KEY, bill_number TEXT NOT NULL UNIQUE, distributor_id BIGINT NOT NULL REFERENCES distributors(id), bill_date TEXT NOT NULL, notes TEXT, online_payment DOUBLE PRECISION NOT NULL DEFAULT 0, payment_method TEXT, payment_reference TEXT, distributor_percent DOUBLE PRECISION NOT NULL DEFAULT 40, distributor_share DOUBLE PRECISION NOT NULL DEFAULT 0, our_share DOUBLE PRECISION NOT NULL DEFAULT 0, final_amount DOUBLE PRECISION NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT)",
        "CREATE TABLE IF NOT EXISTS bill_items(id BIGSERIAL PRIMARY KEY, bill_id BIGINT NOT NULL REFERENCES bills(id), product_id BIGINT NOT NULL REFERENCES products(id), quantity INTEGER NOT NULL, rate DOUBLE PRECISION NOT NULL, amount DOUBLE PRECISION NOT NULL, item_type TEXT NOT NULL DEFAULT 'outgoing')",
        "CREATE TABLE IF NOT EXISTS payments(id BIGSERIAL PRIMARY KEY, distributor_id BIGINT NOT NULL REFERENCES distributors(id), payment_date TEXT NOT NULL, amount DOUBLE PRECISION NOT NULL, payment_method TEXT, reference TEXT, notes TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS expenses(id BIGSERIAL PRIMARY KEY, expense_date TEXT NOT NULL, category TEXT NOT NULL, description TEXT, amount DOUBLE PRECISION NOT NULL, payment_method TEXT, reference TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
    ]
    for sql in statements:
        con.execute(sql)
    con.execute("ALTER TABLE bills ADD COLUMN IF NOT EXISTS distributor_percent DOUBLE PRECISION NOT NULL DEFAULT 40")
    con.execute("INSERT INTO settings(id,business_name) VALUES(1,'Bhumi Ice-Cream') ON CONFLICT(id) DO NOTHING")


def create_tables():
    """Create missing schema only. Never renumber bills or recalculate balances at startup."""
    con = get_connection()
    try:
        if USE_POSTGRES:
            _create_postgres_tables(con)
        else:
            _create_sqlite_tables(con)
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
