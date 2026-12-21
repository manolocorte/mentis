"""HTTP endpoints for rules/hooks/skills (no model calls)."""
import os
import tempfile

os.environ["STORE_PATH"] = os.path.join(tempfile.mkdtemp(), "api.db")
os.environ.pop("AUTH_PASSWORD", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import server  # noqa: E402
from app.store import Store  # noqa: E402


def test_policy_api():
    server.store = Store(os.environ["STORE_PATH"])
    c = TestClient(server.app)
    pid = c.post("/projects", json={"name": "P"}).json()["id"]
    assert {t["type"] for t in c.get("/hook-types").json()["types"]} >= {"block_domains", "year_range"}
    r = c.post(f"/projects/{pid}/policies", json={"kind": "hook", "hook_type": "year_range", "value": "soon"})
    assert r.status_code == 400 and "year range" in r.text
    h = c.post(f"/projects/{pid}/policies", json={"kind": "hook", "hook_type": "exclude_venues", "value": "MDPI"}).json()
    assert h["status"] == "active" and h["author"] == "user" and "mdpi" in h["body"]
    g = c.post(f"/projects/{pid}/policies", json={"kind": "rule", "body": "Kelvin too", "scope": "global"}).json()
    assert g["global"]
    assert c.post(f"/projects/{pid}/policies", json={"kind": "rule"}).status_code == 400
    assert c.patch(f"/policies/{h['id']}", json={"status": "approved"}).status_code == 400
    c.patch(f"/policies/{h['id']}", json={"status": "off"})
    pol = c.get(f"/projects/{pid}/policies").json()["policies"]
    assert {p["status"] for p in pol} == {"off", "active"}
    assert server._load_policy(pid)["hooks"] == []  # off = not enforced
    other = c.post("/projects", json={"name": "Q"}).json()["id"]
    assert [p["body"] for p in c.get(f"/projects/{other}/policies").json()["policies"]] == ["Kelvin too"]
    c.delete(f"/policies/{g['id']}")
    assert c.get(f"/projects/{other}/policies").json()["policies"] == []
    # the rules reach the agent prompt
    c.patch(f"/policies/{h['id']}", json={"status": "active"})
    conv = c.post(f"/projects/{pid}/conversations", json={}).json()
    _, _, prompt, _ = server._prepare_turn("hello", conv["id"])
    assert "USER RULES" in prompt and "mdpi" in prompt


if __name__ == "__main__":
    test_policy_api()
    print("ok")
