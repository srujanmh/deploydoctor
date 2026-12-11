from fastapi.testclient import TestClient

import app.main as main
from app.github import RepoError, RepoSnapshot

client = TestClient(main.app)


def test_health_and_index():
    h = client.get("/api/health").json()
    assert h["ok"] and h["signatures"] >= 30
    assert "DeployDoctor" in client.get("/").text


def test_diagnose_rules_only(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    r = client.post("/api/diagnose", json={"log": "ImportError: libGL.so.1: cannot open shared object file"}).json()
    assert r["findings"][0]["id"] == "opencv_libgl"
    assert r["engine"] == "rules" and r["ai"] is None


def test_diagnose_with_ai_merges(monkeypatch):
    async def fake_explain(rules, ctx=""):
        return {"model": "fake", "summary": "s", "root_cause": "rc", "fix_steps": ["a"], "patch": None,
                "confidence": 0.9, "agrees_with_rules": True}
    monkeypatch.setattr(main.llm, "llm_available", lambda: True)
    monkeypatch.setattr(main.llm, "explain", fake_explain)
    r = client.post("/api/diagnose", json={"log": "KeyError: 'MONGO_URI'"}).json()
    assert r["engine"] == "rules+ai" and r["ai"]["model"] == "fake"


def test_diagnose_rejects_empty():
    assert client.post("/api/diagnose", json={"log": ""}).status_code == 422


def test_scan(monkeypatch):
    async def fake_fetch(url):
        files = {"requirements.txt": "fastapi==1\n", "main.py": "from fastapi import FastAPI\napp = FastAPI()\n"}
        return RepoSnapshot("o", "r", "main", [{"path": p, "size": 1} for p in files], files)
    monkeypatch.setattr(main, "fetch_repo", fake_fetch)
    r = client.post("/api/scan", json={"repo_url": "github.com/o/r"}).json()
    assert r["repo"] == "o/r" and r["url"] == "https://github.com/o/r"
    assert any(c["id"] == "asgi_server" for c in r["checks"])


def test_scan_error_status(monkeypatch):
    async def boom(url):
        raise RepoError("Repo not found. Is it public?", 404)
    monkeypatch.setattr(main, "fetch_repo", boom)
    r = client.post("/api/scan", json={"repo_url": "github.com/o/missing"})
    assert r.status_code == 404 and "public" in r.json()["detail"]
