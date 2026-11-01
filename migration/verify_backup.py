from pathlib import Path
import hashlib, json, sqlite3
BASE = Path(__file__).resolve().parents[1]
manifest = json.loads((BASE / "migration/database_manifest.json").read_text(encoding="utf-8"))
db = BASE / manifest["backup_file"]
actual = hashlib.sha256(db.read_bytes()).hexdigest()
assert actual == manifest["sha256"], "SHA-256 mismatch: backup changed"
con = sqlite3.connect(db)
assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
assert not con.execute("PRAGMA foreign_key_check").fetchall()
for table, expected in manifest["table_counts"].items():
    count = con.execute(f' SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    assert count == expected, f"{table}: expected {expected}, got {count}"
con.close()
print("PASS: backup checksum, SQLite integrity, foreign keys, and table counts verified.")
