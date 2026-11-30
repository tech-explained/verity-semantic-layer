"""BigQuery connector (Sprint 5, spec §13: connector #2 = BigQuery).
Produces the SAME schema-graph format as the Postgres/SQLite crawler, so the draft
pipeline is connector-agnostic. BigQuery has no declared PK/FK constraints, so
primary_key=False / foreign_key=None throughout — the draft pipeline's name-inference
path (confidence 0.55) is what proposes joins here, exactly as designed.
The client is duck-typed (google.cloud.bigquery.Client satisfies it); tests inject a fake.
Live use: pip install google-cloud-bigquery, GOOGLE_APPLICATION_CREDENTIALS set."""
def crawl_bigquery(client, project, dataset):
    tables = []
    for tref in client.list_tables(f"{project}.{dataset}"):
        table = client.get_table(tref)
        cols = []
        for f in table.schema:
            cols.append({"name": f.name, "type": f.field_type, "nullable": f.mode != "REQUIRED",
                         "primary_key": False, "foreign_key": None})
        tables.append({"name": table.table_id, "row_count": table.num_rows, "columns": cols})
    return {"dialect": "bigquery", "project": project, "dataset": dataset, "tables": tables}

def profile_bigquery(client, graph):
    """One query job per column: distinct count, null count, min, max (BQ MIN/MAX work on strings too)."""
    project, dataset = graph["project"], graph["dataset"]
    for table in graph["tables"]:
        for col in table["columns"]:
            c, t = col["name"], table["name"]
            sql = f"SELECT COUNT(DISTINCT `{c}`), COUNT(*) - COUNT(`{c}`), MIN(`{c}`), MAX(`{c}`) FROM `{project}.{dataset}.{t}`"
            row = next(iter(client.query(sql).result()))
            distinct, nulls, mn, mx = row[0], row[1], row[2], row[3]
            total = table["row_count"]
            col["profile"] = {"distinct_count": distinct, "null_count": nulls,
                              "null_rate": round(nulls / total, 4) if total else 0.0,
                              "min": mn, "max": mx, "pii_suspected": any(h in c.lower() for h in ("email", "phone", "name", "address", "ssn"))}
    return graph

def connect(project):
    try:
        from google.cloud import bigquery
    except ImportError:
        raise RuntimeError("google-cloud-bigquery not installed: pip install google-cloud-bigquery")
    return bigquery.Client(project=project)
