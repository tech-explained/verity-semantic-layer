"""Trial-mode + state-sync tests.

CI-safe part (no database, no network): the alias is the only way in, every
other DSN/path/type is 403, the demo is off, caps hold, the secret DSN never
appears in a response, and workspace state round-trips through a file-backed
store double (mutate -> persist -> wipe -> hydrate -> intact; stale writer
refused; credential tripwire fires).

Live part, only when VERITY_TRIAL_TEST_DSN points at a real read-only Pagila
Postgres: the whole hosted-trial flow through the API the UI calls — connect
by alias, draft counts, edit, preview, certify, ask, refuse, then wipe the
local directory, re-hydrate from state storage, and ask again.
Run: python3 -m apps.api.test_trial"""
import json, os, pathlib, shutil, sys, tempfile, time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
tmp = pathlib.Path(tempfile.mkdtemp(prefix="verity-trial-test-"))
LIVE_DSN = os.environ.get("VERITY_TRIAL_TEST_DSN")
FAKE_SECRET = "trial-test-secret-9f3a"
os.environ["VERITY_TRIAL"] = "1"
os.environ["VERITY_TRIAL_DATABASE_URL"] = LIVE_DSN or \
    f"postgresql://trial_ro:{FAKE_SECRET}@db.invalid.example:5432/pagila"
os.environ["VERITY_STATE_SYNC"] = "file"
os.environ["VERITY_STATE_FILE"] = str(tmp / "state" / "workspaces.zip")
os.environ["VERITY_STATE_CHECK_S"] = "0"  # tests want every request to re-check
os.environ.pop("VERITY_API_KEY", None)

import packages.connectors.workspaces as ws_mod
ws_mod.WS_ROOT = tmp / "workspaces"
from fastapi.testclient import TestClient
from apps.api import state_sync as ss
from apps.api import trial
from apps.api.main import app, _state_sync

c = TestClient(app)
RESPONSES = []

def call(method, path, **kw):
    r = c.request(method, path, **kw)
    RESPONSES.append(r.text)
    return r

def must(method, path, status=200, **kw):
    r = call(method, path, **kw)
    assert r.status_code == status, f"{method} {path}: {r.status_code} {r.text[:400]}"
    return r

checks = 0
def ok(cond, msg):
    global checks
    assert cond, msg
    checks += 1

# ---------------------------------------------------------------- the guards
h = must("GET", "/health").json()
ok(h["trial"] is True and h["trial_database_configured"] is True and h["state_sync"] == "file", h)

for body, why in [
    ({"name": "x", "type": "postgres", "dsn": "postgresql://u:p@evil.example:5432/db"}, "arbitrary DSN"),
    ({"name": "x", "type": "postgres", "dsn": "postgresql://verity_ro@localhost:55432/pagila"}, "real-looking DSN"),
    ({"name": "x", "type": "postgres", "dsn": "verity-trial://other"}, "wrong alias"),
    ({"name": "x", "type": "postgres", "dsn": trial.ALIAS + "?host=evil"}, "alias with extras"),
    ({"name": "x", "type": "postgres"}, "no DSN"),
    ({"name": "x", "type": "sqlite", "path": "/etc/passwd"}, "sqlite path"),
    ({"name": "x", "type": "sqlite", "path": "semantic-demo/demo.db"}, "sqlite demo path"),
    ({"name": "x", "type": "postgres", "dsn": trial.ALIAS, "path": "/etc/passwd"}, "alias + path"),
    ({"name": "x", "type": "bigquery", "dsn": trial.ALIAS}, "other type"),
    ({"name": "y" * 200, "type": "postgres", "dsn": trial.ALIAS}, "name cap"),
]:
    r = call("POST", "/v1/connections", json=body)
    ok(r.status_code == 403, f"{why}: {r.status_code} {r.text[:200]}")

for method, path, kw in [
    ("POST", "/v1/drafts/run", {}), ("POST", "/v1/crawl/demo", {}),
    ("POST", "/v1/ask", {"json": {"question": "net revenue"}}),
    ("GET", "/v1/metrics", {}), ("GET", "/v1/review-queue", {}), ("GET", "/v1/audit", {}),
    ("PATCH", "/v1/objects/metric/x", {"json": {"updates": {}, "editor": "t"}}),
    ("POST", "/v1/objects/metric/x/certify", {"json": {"certifier": "t"}}),
    ("POST", "/v1/objects/metric/x/reject", {"json": {"reviewer": "t", "reason": "r"}}),
    ("POST", "/v1/queries/abc/flag", {"json": {"reason": "r"}}),
]:
    r = call(method, path, **kw)
    ok(r.status_code == 403, f"demo {method} {path}: {r.status_code}")

r = call("POST", "/v1/connections", content=b'{"name":"' + b"x" * (trial.MAX_BODY_BYTES + 10) + b'"}',
         headers={"content-type": "application/json"})
ok(r.status_code == 413, f"body cap: {r.status_code}")

# workspace cap + locked schemas/samples, at the planning seam (no DB needed)
class Body: pass
b = Body(); b.name, b.type, b.dsn, b.path = "t", "postgres", trial.ALIAS, None
b.include_samples, b.schemas = True, ["secret_hr", "public"]
real, stored, notes = trial.plan_connection(b, [])
ok(stored == {"type": "postgres", "dsn": trial.ALIAS} and real["dsn"] != trial.ALIAS, (real, stored))
ok(any("locked" in n for n in notes), notes)
try:
    trial.plan_connection(b, [{"connection": stored}] * trial.MAX_WORKSPACES)
    ok(False, "workspace cap did not fire")
except trial.TrialForbidden:
    ok(True, "workspace cap")

# a foreign workspace already on disk is invisible and unusable
foreign = ws_mod.WS_ROOT / "foreign-1"; foreign.mkdir(parents=True)
(foreign / "connection.json").write_text(json.dumps(
    {"id": "foreign-1", "name": "foreign", "connection": {"type": "sqlite", "path": "/etc/x.db"}}))
ok(call("GET", "/v1/workspaces").json() == [], "foreign workspace listed in trial")
ok(call("GET", "/v1/workspaces/foreign-1/review-queue").status_code == 403, "foreign workspace usable")
ok(call("GET", "/v1/workspaces/..%2F..%2Fetc/review-queue").status_code in (403, 404), "path walk")
shutil.rmtree(foreign)

if not LIVE_DSN:
    # alias accepted past the guards, then the (fake) database refuses —
    # 400, not 403, and the driver error must not echo DSN/password/host
    r = call("POST", "/v1/connections", json={"name": "t", "type": "postgres", "dsn": trial.ALIAS})
    ok(r.status_code == 400, f"alias to dead DB: {r.status_code} {r.text[:300]}")
    ok(FAKE_SECRET not in r.text and "db.invalid.example" not in r.text, r.text[:300])

# ------------------------------------------------------- state round-trip
root = tmp / "unit-workspaces"; (root / "ws1" / "pack").mkdir(parents=True)
(root / "ws1" / "connection.json").write_text(json.dumps(
    {"id": "ws1", "connection": {"type": "postgres", "dsn": trial.ALIAS}}))
(root / "ws1" / "pack" / "metric.yml").write_text("name: revenue\nstatus: certified\n")
store = ss.FileStore(tmp / "unit-state.zip")
a = ss.StateSync(store, root, check_s=0); a.ensure_fresh()  # cold, no remote yet
ok(a.persist() == 1 and store.head(), "first persist")
shutil.rmtree(root)                                          # serverless /tmp dies
b2 = ss.StateSync(store, root, check_s=0); b2.ensure_fresh()
ok((root / "ws1" / "pack" / "metric.yml").read_text().startswith("name: revenue"), "hydrate lost files")
ok(b2.version == 1, b2.version)
# stale writer: a still holds the old etag after b2 writes
(root / "ws1" / "pack" / "metric.yml").write_text("name: revenue\nstatus: certified\nv: 2\n")
ok(b2.persist() == 2, "second persist")
try:
    a.persist(); ok(False, "stale writer clobbered remote state")
except ss.StateConflict:
    ok(True, "stale writer refused")
# credential tripwire
(root / "ws1" / "connection.json").write_text(json.dumps(
    {"id": "ws1", "connection": {"type": "postgres", "dsn": "postgresql://u:p@h/db"}}))
try:
    ss.pack(root, 3); ok(False, "real DSN packed into state archive")
except ss.StateUnavailable:
    ok(True, "credential tripwire")
# zip-slip
import io, zipfile
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z: z.writestr("../escape.txt", "x")
try:
    ss.unpack(buf.getvalue(), tmp / "slip"); ok(False, "zip-slip accepted")
except ss.StateUnavailable:
    ok(True, "zip-slip refused")

# ------------------------------------------------------------------- live
live = "skipped (set VERITY_TRIAL_TEST_DSN to a read-only Pagila Postgres)"
if LIVE_DSN:
    t0 = time.time()
    ws = must("POST", "/v1/connections", json={
        "name": "trial smoke", "type": "postgres", "dsn": trial.ALIAS,
        "include_samples": True, "schemas": ["public", "pg_catalog"]}).json()
    connect_s = round(time.time() - t0, 2)
    wid = ws["id"]
    ok(ws["connection"]["dsn"] == "***", ws["connection"])
    ok(ws["connection_test"]["can_write"] is False, ws["connection_test"])
    ok(any("locked" in n for n in ws["crawl_notes"]), ws["crawl_notes"])
    on_disk = (ws_mod.WS_ROOT / wid / "connection.json").read_text()
    ok(trial.ALIAS in on_disk and LIVE_DSN not in on_disk, "secret DSN on disk")
    counts = ws["draft_counts"]
    queue = must("GET", f"/v1/workspaces/{wid}/review-queue").json()["queue"]
    pre = must("POST", f"/v1/workspaces/{wid}/ask", json={"question": "What was rental revenue?"}).json()
    ok(pre["status"] in ("refuse", "clarify"), f"answered before certification: {pre}")
    must("POST", f"/v1/workspaces/{wid}/review-queue/entity/payment/certify",
         json={"certifier": "trial-smoke@example.com"})
    must("PATCH", f"/v1/workspaces/{wid}/objects/metric/sum_payment_amount", json={
        "updates": {"label": "Rental Revenue", "format": "money", "filters": [],
                    "description": "Sum of all payment amounts, by payment date.",
                    "synonyms": ["payments total", "revenue"]},
        "editor": "trial-smoke@example.com"})
    preview = must("POST", f"/v1/workspaces/{wid}/objects/metric/sum_payment_amount/preview",
                   json={}).json()
    ok(preview["row_count"] >= 1 and "sum" in preview["sql"].lower(), preview)
    must("POST", f"/v1/workspaces/{wid}/review-queue/metric/sum_payment_amount/certify",
         json={"certifier": "trial-smoke@example.com"})
    ans = must("POST", f"/v1/workspaces/{wid}/ask", json={"question": "What was rental revenue?"}).json()
    ok(ans["status"] == "answer", ans)
    by_month = must("POST", f"/v1/workspaces/{wid}/ask", json={"question": "Rental revenue by month"}).json()
    ok(by_month["status"] == "answer" and len(by_month["rows"]) > 1, by_month.get("answer"))
    refused = must("POST", f"/v1/workspaces/{wid}/ask",
                   json={"question": "Show me customer email addresses"}).json()
    ok(refused["status"] == "refuse", refused)
    ok(call("POST", f"/v1/workspaces/{wid}/ask",
            json={"question": "x" * 501}).status_code == 413, "question cap")
    # the serverless moment: /tmp dies, state storage is the only truth
    state_bytes = pathlib.Path(os.environ["VERITY_STATE_FILE"]).stat().st_size
    sync = _state_sync(); version = sync.version
    shutil.rmtree(ws_mod.WS_ROOT); sync.hydrated = False; sync.etag = None
    again = must("POST", f"/v1/workspaces/{wid}/ask", json={"question": "What was rental revenue?"}).json()
    ok(again["status"] == "answer" and again["rows"] == ans["rows"],
       f"after wipe+hydrate: {again.get('status')} {again.get('rows')} vs {ans['rows']}")
    live = (f"connect {connect_s}s, drafts {counts}, queue {len(queue)}, "
            f"revenue {ans['rows']}, by-month {len(by_month['rows'])} groups, "
            f"PII refused, state {state_bytes} bytes v{version}, wipe+hydrate answer identical")

secret = LIVE_DSN or FAKE_SECRET
ok(all(secret not in t for t in RESPONSES), "secret DSN/password appeared in a response")
if LIVE_DSN:
    from urllib.parse import urlparse
    pw = urlparse(LIVE_DSN).password
    ok(not pw or all(pw not in t for t in RESPONSES), "DB password appeared in a response")

print(f"TRIAL TESTS PASSED: {checks} checks — alias-only connections, demo off, caps, "
      f"no secret in {len(RESPONSES)} responses, state round-trip/conflict/tripwire; live: {live}")
shutil.rmtree(tmp, ignore_errors=True)
