"""API smoke test via TestClient. Run: python3 -m packages.query.test_api (needs fastapi+httpx)."""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from fastapi.testclient import TestClient
from apps.api.main import app
c = TestClient(app)
assert c.get("/health").json()["status"] == "ok"
assert c.get("/v1/metrics").json()["count"] == 10
r = c.post("/v1/ask", json={"question": "Revenue by region"}).json()
assert r["status"] == "answer" and r["definitions"][0]["name"] == "net_revenue", r
r = c.post("/v1/ask", json={"question": "What is our churn rate?"}).json()
assert r["status"] == "refuse", r
print("API SMOKE TEST PASSED")
