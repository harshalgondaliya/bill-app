#!/usr/bin/env python3
"""One-time, verified SQLite -> PostgreSQL migration for Bhumi Ice-Cream.

Usage:
  DATABASE_URL='postgresql://...' python migration/migrate_sqlite_to_postgres.py
  DATABASE_URL='postgresql://...' python migration/migrate_sqlite_to_postgres.py --source /path/to/ice_cream.db

The destination must be a new/empty Bhumi database. This script refuses to
merge into a non-empty destination. It preserves primary keys and all source
values; it does not recalculate settlements or renumber bills.
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TABLES = ["products", "distributors", "bills", "bill_items", "settings", "payments", "expenses"]
SEQUENCE_TABLES = ["products", "distributors", "bills", "bill_items", "payments", "expenses"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=str(ROOT / "database" / "ice_cream.db"))
    args = parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "")
    if not database_url.startswith(("postgres://", "postgresql://")):
        raise SystemExit("ERROR: Set DATABASE_URL to your managed PostgreSQL connection string first.")
    source_path = Path(args.source)
    if not source_path.exists():
        raise SystemExit(f"ERROR: SQLite source database not found: {source_path}")

    import psycopg
    from app.database import create_tables
    create_tables()

    src = sqlite3.connect(source_path)
    src.row_factory = sqlite3.Row
    integrity = src.execute("PRAGMA integrity_check").fetchone()[0]
    foreign_key_errors = src.execute("PRAGMA foreign_key_check").fetchall()
    if integrity != "ok" or foreign_key_errors:
        src.close()
        raise SystemExit(f"ERROR: source SQLite database failed integrity checks: {integrity}; FK errors={len(foreign_key_errors)}")
    dst = psycopg.connect(database_url)
    try:
        # Require an empty destination. roles are seeded by create_tables; the
        # one default settings row is also seeded and is replaced below.
        for table in TABLES:
            count = dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if table == "settings" and count == 1:
                seed = dst.execute("SELECT id,business_name,address,phone,email,gstin FROM settings").fetchone()
                if seed and seed[0] == 1 and seed[1] == "Bhumi Ice-Cream" and all(v is None for v in seed[2:]):
                    dst.execute("DELETE FROM settings")
                    continue
            if count != 0:
                raise RuntimeError(f"Destination table {table} is not empty ({count} rows). Refusing to merge.")

        source_counts = {}
        for table in TABLES:
            rows = src.execute(f"SELECT * FROM {table}").fetchall()
            source_counts[table] = len(rows)
            if not rows:
                continue
            columns = [r[1] for r in src.execute(f"PRAGMA table_info({table})").fetchall()]
            col_sql = ",".join('"' + c.replace('"', '""') + '"' for c in columns)
            placeholders = ",".join(["%s"] * len(columns))
            sql = f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders})"
            with dst.cursor() as cur:
                cur.executemany(sql, [tuple(row[c] for c in columns) for row in rows])

        for table in SEQUENCE_TABLES:
            dst.execute(
                "SELECT setval(pg_get_serial_sequence(%s,'id'), COALESCE((SELECT MAX(id) FROM " + table + "),1), (SELECT COUNT(*)>0 FROM " + table + "))",
                (table,),
            )
        dst.commit()

        # Re-open and compare every table count plus the key financial aggregates.
        failures = []
        for table in TABLES:
            actual = dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if actual != source_counts[table]:
                failures.append(f"{table}: source={source_counts[table]} destination={actual}")
        source_unique_bill_numbers = src.execute("SELECT COUNT(DISTINCT bill_number) FROM bills").fetchone()[0]
        destination_unique_bill_numbers = dst.execute("SELECT COUNT(DISTINCT bill_number) FROM bills").fetchone()[0]
        if source_unique_bill_numbers != destination_unique_bill_numbers:
            failures.append(f"unique bill numbers: source={source_unique_bill_numbers} destination={destination_unique_bill_numbers}")
        for table, col in [("bill_items", "amount"), ("bills", "our_share"), ("bills", "distributor_share"), ("bills", "final_amount"), ("bills", "online_payment")]:
            source_total = src.execute(f"SELECT COALESCE(SUM({col}),0) FROM {table}").fetchone()[0]
            dest_total = dst.execute(f"SELECT COALESCE(SUM({col}),0) FROM {table}").fetchone()[0]
            if round(float(source_total or 0), 2) != round(float(dest_total or 0), 2):
                failures.append(f"{table}.{col}: source={source_total} destination={dest_total}")
        if failures:
            raise RuntimeError("Migration verification failed: " + "; ".join(failures))
        print("MIGRATION PASSED")
        for table in TABLES:
            print(f"  {table}: {source_counts[table]} rows")
        print("Financial aggregate comparisons: passed")
        print("Bill numbers and settlement values were copied without recalculation.")
    except Exception:
        dst.rollback()
        raise
    finally:
        src.close()
        dst.close()


if __name__ == "__main__":
    main()
