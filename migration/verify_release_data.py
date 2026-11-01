#!/usr/bin/env python3
"""Verify the bundled local business database without modifying it."""
import sqlite3
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "database" / "ice_cream.db"
EXPECTED = {"products": 3, "distributors": 4, "bills": 108, "bill_items": 1484, "settings": 1, "payments": 0, "expenses": 0}
con = sqlite3.connect(DB)
try:
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    fk = con.execute("PRAGMA foreign_key_check").fetchall()
    actual = {table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in EXPECTED}
    assert integrity == "ok", integrity
    assert not fk, fk
    assert actual == EXPECTED, (actual, EXPECTED)
    print("PASS: integrity, foreign keys and original business row counts verified")
    for table, count in actual.items():
        print(f"  {table}: {count}")
finally:
    con.close()
