"""Build the SQLite demo DB from schema.sql + seed.sql (Postgres syntax adapted)."""
import sqlite3, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[2]
def build(db_path=None):
    db_path = pathlib.Path(db_path) if db_path else ROOT / "semantic-demo" / "demo.db"
    if db_path.exists(): db_path.unlink()
    lines = [l for l in (ROOT/"semantic-demo/schema.sql").read_text().splitlines()
             if not l.startswith("DROP") and not l.startswith("CREATE INDEX")]
    db = sqlite3.connect(db_path)
    db.execute("PRAGMA journal_mode=MEMORY")
    db.execute("PRAGMA synchronous=OFF")
    db.executescript("\n".join(lines))
    db.executescript("BEGIN;\n" + (ROOT/"semantic-demo/seed.sql").read_text() + "\nCOMMIT;")
    db.commit(); db.close()
    return db_path
if __name__ == "__main__":
    print("built", build())
