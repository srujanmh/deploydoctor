import io
import json
import tarfile

from app.github import parse_repo_url, select_files, snapshot_from_tarball
from app.repo_scan import analyze


def make(files: dict, extra_tree: dict | None = None):
    tree = [{"path": p, "size": len(c)} for p, c in files.items()]
    tree += [{"path": p, "size": s} for p, s in (extra_tree or {}).items()]
    return tree, files


def check(report, cid):
    return next((c for c in report["checks"] if c["id"] == cid), None)


def test_express_hardcoded_port_fails():
    tree, files = make({
        "package.json": json.dumps({"scripts": {"start": "node server.js"}, "dependencies": {"express": "^4"}}),
        "package-lock.json": "{}",
        "server.js": "const app = require('express')();\napp.listen(3000, () => {});\n",
        "README.md": "x", ".gitignore": ".env\nnode_modules\n",
    })
    r = analyze(tree, files)
    port = check(r, "port")
    assert port["status"] == "fail" and "server.js:2" in port["detail"]
    assert r["components"][0]["framework"] == "Express"


def test_fastapi_opencv_repo():
    tree, files = make({
        "requirements.txt": "fastapi==0.115.0\nopencv-python==4.10.0.84\nnumpy==2.1.1\n",
        "app/main.py": "import os\nfrom fastapi import FastAPI\napi = FastAPI()\nKEY = os.getenv('GEMINI_API_KEY')\n",
        ".gitignore": ".env\n", "README.md": "",
    })
    r = analyze(tree, files)
    assert check(r, "asgi_server")["status"] == "fail"
    assert check(r, "opencv")["status"] == "fail"
    assert r["components"][0]["start"] == "uvicorn app.main:api --host 0.0.0.0 --port $PORT"
    req = next(g for g in r["generated"] if g["path"] == "requirements.txt")
    assert "opencv-python-headless==4.10.0.84" in req["content"]
    env = next(g for g in r["generated"] if g["path"] == ".env.example")
    assert "GEMINI_API_KEY=" in env["content"]
    assert any(g["path"] == "Dockerfile" and "libgl1" in g["content"] for g in r["generated"])


def test_committed_env_and_hardcoded_key():
    tree, files = make({
        "requirements.txt": "flask==3.0.0\n",
        "app.py": "from flask import Flask\napp = Flask(__name__)\nOPENAI_KEY = 'sk-proj-abcdefghijklmnopqrstuvwxyz0123'\napp.run(debug=True)\n",
    }, {".env": 120})
    r = analyze(tree, files)
    assert check(r, "env_committed")["status"] == "fail"
    assert check(r, "hardcoded_secrets")["status"] == "fail"
    assert "app.py:3" in check(r, "hardcoded_secrets")["detail"]
    assert check(r, "debug")["status"] == "warn"
    assert check(r, "wsgi_server")["status"] == "warn"
    assert r["grade"] in {"D", "F"}


def test_env_reads_are_not_secrets():
    tree, files = make({
        "requirements.txt": "fastapi==1\nuvicorn==1\n",
        "main.py": "import os\nfrom fastapi import FastAPI\napp = FastAPI()\nAPI_KEY = os.environ['API_KEY']\nPORT=os.getenv('PORT')\n",
        ".env.example": "API_KEY=\n", ".gitignore": ".env", "README.md": "", ".python-version": "3.11",
    })
    r = analyze(tree, files)
    assert check(r, "hardcoded_secrets")["status"] == "pass"
    assert check(r, "env_documented")["status"] == "pass"


def test_monorepo_frontend_localhost_and_spa_routing():
    tree, files = make({
        "backend/requirements.txt": "fastapi==1\nuvicorn==1\n",
        "backend/main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "frontend/package.json": json.dumps({"scripts": {"build": "vite build"},
                                             "dependencies": {"react": "18", "react-router-dom": "6"},
                                             "devDependencies": {"vite": "5"}}),
        "frontend/vite.config.js": "export default { server: { proxy: { '/api': 'http://localhost:8000' } } }",
        "frontend/src/api.js": "export const get = () => fetch('http://localhost:8000/items')\n",
        "frontend/src/ok.js": "const API = import.meta.env.VITE_API_URL || 'http://localhost:8000'\n",
    })
    r = analyze(tree, files)
    roots = {c["root"]: c for c in r["components"]}
    assert set(roots) == {"backend", "frontend"}
    assert roots["frontend"]["target"].startswith("Vercel")
    loc = check(r, "localhost_api")
    assert loc["status"] == "fail" and loc["files"] == ["frontend/src/api.js"]  # config proxy + env fallback ignored
    assert check(r, "spa_routing")["status"] == "warn"
    paths = {g["path"] for g in r["generated"]}
    assert {"backend/Dockerfile", "render.yaml", "frontend/vercel.json"} <= paths
    assert "rootDir: backend" in next(g for g in r["generated"] if g["path"] == "render.yaml")["content"]


def test_clean_repo_scores_well():
    tree, files = make({
        "package.json": json.dumps({"scripts": {"start": "node index.js"}, "dependencies": {"express": "4"},
                                    "engines": {"node": ">=20"}}),
        "package-lock.json": "{}",
        "index.js": "const p = process.env.PORT || 3000; app.listen(p)",
        ".gitignore": ".env\nnode_modules", "README.md": "hi", "Dockerfile": "FROM node",
    })
    r = analyze(tree, files)
    assert r["counts"]["fail"] == 0 and r["grade"] == "A"


def test_no_manifest():
    r = analyze(*make({"notes.txt": "hello"}))
    assert check(r, "no_manifest")["status"] == "fail"


def test_large_model_and_junk_dirs():
    tree, files = make({"requirements.txt": "torch==2.4.1\n", "main.py": "print(1)"},
                       {"weights/best.pt": 52_000_000, "venv/lib/x.py": 10})
    r = analyze(tree, files)
    assert check(r, "large_files")["status"] == "warn"
    assert check(r, "junk_committed")["status"] == "warn"
    assert check(r, "heavy_ml")["status"] == "warn"


def test_parse_repo_url_variants():
    assert parse_repo_url("https://github.com/a/b") == ("a", "b", None)
    assert parse_repo_url("github.com/a/b.git") == ("a", "b", None)
    assert parse_repo_url("https://github.com/a/b/tree/dev") == ("a", "b", "dev")
    assert parse_repo_url("a/b") == ("a", "b", None)


def test_select_files_skips_vendor_dirs():
    tree = [{"path": "node_modules/x/package.json", "size": 10}, {"path": "package.json", "size": 10},
            {"path": "src/server.js", "size": 10}, {"path": "src/__tests__/a.test.js", "size": 10}]
    sel = select_files(tree)
    assert "package.json" in sel and "src/server.js" in sel
    assert not any("node_modules" in p or "test" in p for p in sel)


def test_tarball_snapshot():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, content in {"repo-abc/requirements.txt": b"flask==3\n", "repo-abc/app.py": b"x=1\n"}.items():
            info = tarfile.TarInfo(path)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    snap = snapshot_from_tarball(buf.getvalue(), "o", "r", "HEAD")
    assert {t["path"] for t in snap.tree} == {"requirements.txt", "app.py"}
    assert snap.files["requirements.txt"] == "flask==3\n"
