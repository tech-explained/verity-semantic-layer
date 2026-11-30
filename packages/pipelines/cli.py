"""CLI: python3 -m packages.pipelines.cli --sqlite semantic-demo/demo.db --out schema_graph.json [--samples]
       python3 -m packages.pipelines.cli --dsn postgresql://user:pass@host/db --out schema_graph.json (needs psycopg)"""
import argparse, json, pathlib, sqlite3, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from packages.pipelines.crawl import crawl_connection

ap = argparse.ArgumentParser()
ap.add_argument("--sqlite"); ap.add_argument("--dsn"); ap.add_argument("--out", required=True); ap.add_argument("--samples", action="store_true")
a = ap.parse_args()
if a.sqlite:
    con = sqlite3.connect(a.sqlite); graph = crawl_connection(con, "sqlite", a.samples)
else:
    try: import psycopg
    except ImportError: sys.exit("psycopg not installed: pip install 'psycopg[binary]'")
    con = psycopg.connect(a.dsn); graph = crawl_connection(con, "postgres", a.samples)
pathlib.Path(a.out).write_text(json.dumps(graph, indent=2, default=str))
cols = sum(len(t["columns"]) for t in graph["tables"])
fks = sum(1 for t in graph["tables"] for c in t["columns"] if c["foreign_key"])
print(f"crawled {len(graph['tables'])} tables, {cols} columns, {fks} foreign keys ({graph['dialect']}) -> {a.out}")
