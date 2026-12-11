"""Fetch just enough of a public GitHub repo to judge whether it will deploy.

Two API calls (repo metadata + recursive tree), then raw file downloads from
raw.githubusercontent.com, which doesn't count against the API rate limit.
Results are cached in memory so repeated demo scans are instant.
"""
from __future__ import annotations

import asyncio
import io
import os
import tarfile
import posixpath
import re
import time
from dataclasses import dataclass, field

import httpx

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
CACHE_TTL = 600
MAX_SOURCE_FILES = 40
MAX_FILE_BYTES = 200_000
MAX_TARBALL_BYTES = 80_000_000

SKIP_DIRS = {"node_modules", ".git", "dist", "build", ".next", ".venv", "venv", "env", "__pycache__",
             "site-packages", ".cache", "coverage", "vendor", "migrations", ".turbo", "out", "public", "static"}
MANIFESTS = {"package.json", "requirements.txt", "pyproject.toml", "Pipfile"}
CONFIG_FILES = MANIFESTS | {
    "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "Procfile", "render.yaml", "vercel.json",
    "netlify.toml", "railway.json", "nixpacks.toml", "fly.toml", "app.json", ".env.example", ".env.sample",
    ".env.template", "runtime.txt", ".python-version", ".nvmrc", ".node-version", ".gitignore", ".dockerignore",
    "next.config.js", "next.config.mjs", "next.config.ts", "vite.config.js", "vite.config.ts", "manage.py",
}
SOURCE_EXT = (".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx")
ENTRY_NAMES = {"main.py", "app.py", "server.py", "wsgi.py", "asgi.py", "settings.py", "config.py", "db.py",
               "database.py", "server.js", "index.js", "app.js", "main.js", "server.ts", "index.ts", "app.ts",
               "main.ts", "config.js", "config.ts", "db.js", "api.js", "api.ts", "client.js", "client.ts",
               "streamlit_app.py", "Home.py", "main.jsx", "main.tsx", "App.jsx", "App.tsx"}

_cache: dict[str, tuple[float, "RepoSnapshot"]] = {}


class RepoError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class RepoSnapshot:
    owner: str
    repo: str
    branch: str
    tree: list[dict]                      # [{"path": str, "size": int}]
    files: dict[str, str] = field(default_factory=dict)
    truncated: bool = False
    description: str | None = None
    stars: int = 0
    language: str | None = None


def parse_repo_url(url: str) -> tuple[str, str, str | None]:
    url = url.strip().rstrip("/")
    m = re.match(r"^(?:https?://)?(?:www\.)?github\.com/([\w.\-]+)/([\w.\-]+?)(?:\.git)?(?:/tree/([^?#]+))?(?:[?#].*)?$", url)
    if not m:
        m2 = re.match(r"^([\w.\-]+)/([\w.\-]+?)(?:\.git)?$", url)
        if not m2:
            raise RepoError("That doesn't look like a GitHub repo URL (expected github.com/owner/repo).")
        return m2.group(1), m2.group(2), None
    return m.group(1), m.group(2), m.group(3)


def _skip(path: str) -> bool:
    return any(part in SKIP_DIRS for part in path.split("/")[:-1])


def select_files(tree: list[dict]) -> list[str]:
    """Pick config files (any depth <= 3) plus the most relevant source files."""
    configs, entries, others = [], [], []
    for item in tree:
        path, size = item["path"], item.get("size", 0)
        if _skip(path) or size > MAX_FILE_BYTES:
            continue
        name = posixpath.basename(path)
        depth = path.count("/")
        if name in CONFIG_FILES and depth <= 3:
            configs.append(path)
        elif name.endswith(SOURCE_EXT) and depth <= 5 and "test" not in path.lower():
            (entries if name in ENTRY_NAMES else others).append((depth, size, path))
    entries.sort()
    others.sort()
    sources = [p for _, _, p in entries + others][:MAX_SOURCE_FILES]
    return configs + sources


def snapshot_from_tarball(data: bytes, owner: str, repo: str, branch: str) -> RepoSnapshot:
    """Build a snapshot from a GitHub tar.gz archive, in memory (nothing is extracted to disk)."""
    tree: list[dict] = []
    members: dict[str, tarfile.TarInfo] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            path = m.name.split("/", 1)[1] if "/" in m.name else m.name  # strip "<repo>-<sha>/"
            tree.append({"path": path, "size": m.size})
            members[path] = m
        snap = RepoSnapshot(owner, repo, branch, tree)
        for path in select_files(tree):
            fh = tar.extractfile(members[path])
            if fh:
                snap.files[path] = fh.read().decode("utf-8", errors="replace")
    return snap


async def _fetch_tarball(client: httpx.AsyncClient, owner: str, repo: str, branch: str | None) -> RepoSnapshot:
    ref = branch or "HEAD"
    buf = bytearray()
    async with client.stream("GET", f"https://codeload.github.com/{owner}/{repo}/tar.gz/{ref}") as r:
        if r.status_code == 404:
            raise RepoError("Repo not found. Is it public?", 404)
        if r.status_code >= 400:
            raise RepoError(f"GitHub returned {r.status_code} for the repo archive.", 502)
        async for chunk in r.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > MAX_TARBALL_BYTES:
                raise RepoError("Repo is too large to scan without a GITHUB_TOKEN on the server (archive > 80 MB).", 413)
    return snapshot_from_tarball(bytes(buf), owner, repo, ref)


async def fetch_repo(url: str) -> RepoSnapshot:
    owner, repo, branch = parse_repo_url(url)
    cache_key = f"{owner}/{repo}@{branch or ''}".lower()
    hit = _cache.get(cache_key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "DeployDoctor"}
    if token := os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"

    async with httpx.AsyncClient(timeout=20.0, headers=headers, follow_redirects=True) as client:
        try:
            meta = await client.get(f"{API}/repos/{owner}/{repo}")
        except httpx.HTTPError:
            meta = None
        if meta is not None and meta.status_code == 404:
            raise RepoError("Repo not found. Is it public?", 404)
        if meta is None or meta.status_code in (403, 429) or meta.status_code >= 500:
            # API rate-limited or unreachable: fall back to the archive (no API quota used)
            snap = await _fetch_tarball(client, owner, repo, branch)
            _cache[cache_key] = (time.time(), snap)
            return snap
        meta.raise_for_status()
        info = meta.json()
        branch = branch or info.get("default_branch", "main")

        tree_resp = await client.get(f"{API}/repos/{owner}/{repo}/git/trees/{branch}", params={"recursive": "1"})
        if tree_resp.status_code == 404:
            raise RepoError(f"Branch '{branch}' not found.", 404)
        tree_resp.raise_for_status()
        tree_json = tree_resp.json()
        tree = [{"path": t["path"], "size": t.get("size", 0)} for t in tree_json.get("tree", []) if t.get("type") == "blob"]

        snap = RepoSnapshot(owner, repo, branch, tree, truncated=bool(tree_json.get("truncated")),
                            description=info.get("description"), stars=info.get("stargazers_count", 0),
                            language=info.get("language"))

        sem = asyncio.Semaphore(10)

        async def get(path: str) -> None:
            async with sem:
                try:
                    r = await client.get(f"{RAW}/{owner}/{repo}/{branch}/{path}")
                    if r.status_code == 200:
                        snap.files[path] = r.text
                except httpx.HTTPError:
                    pass

        await asyncio.gather(*(get(p) for p in select_files(tree)))

    _cache[cache_key] = (time.time(), snap)
    return snap
