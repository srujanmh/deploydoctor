"""Deploy-readiness analysis for a repo snapshot.

`analyze()` is a pure function of (tree, files), so it's fully unit-testable without
the network. It finds every deployable component (monorepos included), runs the
checks that predict real deploy failures, scores the repo, and generates the
missing config: Dockerfile, .env.example, render.yaml, vercel.json.
"""
from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field

from .redact import _RULES as SECRET_RULES

SEVERITY_PENALTY = {"critical": 22, "high": 12, "medium": 6, "low": 3}
BUILTIN_ENV = {"PORT", "NODE_ENV", "PATH", "HOME", "PWD", "CI", "HOSTNAME", "PYTHONPATH", "TZ", "LANG",
               "VERCEL", "VERCEL_URL", "VERCEL_ENV", "RENDER", "RENDER_EXTERNAL_URL", "BASE_URL", "MODE", "DEV",
               "PROD", "SSR", "NEXT_RUNTIME", "USER", "SHELL", "TERM"}
HEAVY_ML = {"torch", "tensorflow", "tensorflow-cpu", "ultralytics", "transformers", "opencv-python",
            "opencv-contrib-python", "keras", "mediapipe", "easyocr", "paddleocr", "sentence-transformers", "dlib"}
MODEL_EXT = (".pt", ".pth", ".onnx", ".h5", ".pkl", ".joblib", ".ckpt", ".safetensors", ".bin", ".tflite")

CONFIG_FILE = re.compile(r"(^|/)[\w.-]*\.config\.(?:js|mjs|cjs|ts)$|(^|/)setupProxy\.js$")

ENV_PATTERNS = [
    re.compile(r"os\.environ\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\]"),
    re.compile(r"os\.(?:environ\.get|getenv)\(\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]"),
    re.compile(r"process\.env\.([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"process\.env\[\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\]"),
    re.compile(r"import\.meta\.env\.([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"config\(\s*['\"]([A-Z_][A-Z0-9_]*)['\"]"),  # python-decouple
]


@dataclass
class Check:
    id: str
    title: str
    status: str            # pass | warn | fail | info
    severity: str          # critical | high | medium | low
    detail: str
    fix: str = ""
    component: str = "repo"
    files: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Component:
    root: str              # "" for repo root
    stack: str             # node | python
    framework: str
    kind: str              # frontend | backend | fullstack | app
    deps: set[str]
    manifest: dict | list | None
    start_cmd: str | None = None
    build_cmd: str | None = None
    target: str = ""

    @property
    def label(self) -> str:
        return self.root or "(root)"


# ------------------------------------------------------------------ helpers

def _in(root: str, path: str) -> bool:
    return path.startswith(root + "/") if root else True


def _file(files: dict, root: str, name: str) -> str | None:
    return files.get(posixpath.join(root, name) if root else name)


def _req_names(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if not line or line.startswith(("-", "git+", "http")):
            continue
        m = re.match(r"([A-Za-z0-9_.\-\[\]]+)\s*(.*)", line)
        if m:
            out.append((re.sub(r"\[.*\]", "", m.group(1)).lower().replace("_", "-"), m.group(2)))
    return out


def _pyproject_deps(text: str) -> list[str]:
    block = re.search(r"dependencies\s*=\s*\[([\s\S]*?)\]", text)
    names = re.findall(r"['\"]([A-Za-z0-9_.\-]+)", block.group(1)) if block else []
    poetry = re.search(r"\[tool\.poetry\.dependencies\]([\s\S]*?)(?:\n\[|$)", text)
    if poetry:
        names += re.findall(r"^([A-Za-z0-9_.\-]+)\s*=", poetry.group(1), re.M)
    return [n.lower().replace("_", "-") for n in names if n.lower() != "python"]


def _sources(files: dict, root: str = "", ext: tuple = (".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx")) -> dict:
    return {p: c for p, c in files.items() if _in(root, p) and p.endswith(ext)}


def _line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


# ------------------------------------------------------------------ components

def find_components(tree: list[dict], files: dict) -> list[Component]:
    roots: dict[str, set[str]] = {}
    for item in tree:
        name = posixpath.basename(item["path"])
        if item["path"] in files and name in {"package.json", "requirements.txt", "pyproject.toml", "Pipfile"}:
            roots.setdefault(posixpath.dirname(item["path"]), set()).add(name)

    comps: list[Component] = []
    for root, manifests in sorted(roots.items(), key=lambda kv: (kv[0].count("/"), kv[0])):
        if "package.json" in manifests:
            try:
                pkg = json.loads(_file(files, root, "package.json") or "{}")
            except json.JSONDecodeError:
                pkg = {}
            deps = set((pkg.get("dependencies") or {}).keys()) | set((pkg.get("devDependencies") or {}).keys())
            scripts = pkg.get("scripts") or {}
            # a root package.json that only holds workspaces/tooling is not a deployable app
            if not root and pkg.get("workspaces") and not {"next", "vite", "express", "react-scripts"} & deps:
                continue
            if "next" in deps:
                fw, kind = "Next.js", "fullstack"
            elif "react-scripts" in deps:
                fw, kind = "Create React App", "frontend"
            elif "vite" in deps and not ({"express", "fastify", "@nestjs/core"} & deps):
                fw, kind = ("Vite + React" if "react" in deps else "Vite"), "frontend"
            elif "@nestjs/core" in deps:
                fw, kind = "NestJS", "backend"
            elif "express" in deps:
                fw, kind = "Express", "backend"
            elif "fastify" in deps:
                fw, kind = "Fastify", "backend"
            elif {"discord.js", "telegraf", "node-telegram-bot-api"} & deps:
                fw, kind = "Node bot", "backend"
            else:
                fw, kind = "Node.js", "backend" if scripts.get("start") else "app"
            c = Component(root, "node", fw, kind, deps, pkg)
            c.build_cmd = "npm run build" if "build" in scripts else None
            c.start_cmd = "npm start" if "start" in scripts else None
            comps.append(c)
        if manifests & {"requirements.txt", "pyproject.toml", "Pipfile"}:
            reqs = _req_names(_file(files, root, "requirements.txt") or "")
            deps = {n for n, _ in reqs}
            if py := _file(files, root, "pyproject.toml"):
                deps |= set(_pyproject_deps(py))
            if pf := _file(files, root, "Pipfile"):
                deps |= {m.lower() for m in re.findall(r"^([A-Za-z0-9_.\-]+)\s*=", pf, re.M)}
            fw = next((name for key, name in [("django", "Django"), ("fastapi", "FastAPI"), ("flask", "Flask"),
                                              ("streamlit", "Streamlit"), ("gradio", "Gradio")] if key in deps), "Python")
            comps.append(Component(root, "python", fw, "backend" if fw in {"Django", "FastAPI", "Flask"} else "app",
                                   deps, reqs))
    return comps


def infer_python_start(comp: Component, files: dict) -> str | None:
    srcs = _sources(files, comp.root, (".py",))

    def module_of(path: str) -> str:
        rel = path[len(comp.root) + 1:] if comp.root else path
        return rel[:-3].replace("/", ".")

    if comp.framework == "FastAPI":
        for p, c in srcs.items():
            if m := re.search(r"^(\w+)\s*=\s*FastAPI\(", c, re.M):
                return f"uvicorn {module_of(p)}:{m.group(1)} --host 0.0.0.0 --port $PORT"
    if comp.framework == "Flask":
        for p, c in srcs.items():
            if m := re.search(r"^(\w+)\s*=\s*Flask\(", c, re.M):
                return f"gunicorn {module_of(p)}:{m.group(1)} --bind 0.0.0.0:$PORT --workers 1 --timeout 120"
    if comp.framework == "Django":
        for p in srcs:
            if p.endswith("/wsgi.py"):
                return f"gunicorn {module_of(p)}:application --bind 0.0.0.0:$PORT"
    if comp.framework in {"Streamlit", "Gradio"}:
        for p, c in srcs.items():
            if f"import {comp.framework.lower()}" in c:
                rel = p[len(comp.root) + 1:] if comp.root else p
                if comp.framework == "Streamlit":
                    return f"streamlit run {rel} --server.port $PORT --server.address 0.0.0.0"
                return f"python {rel}"
    for name in ("main.py", "app.py", "server.py", "bot.py"):
        if (posixpath.join(comp.root, name) if comp.root else name) in files:
            return f"python {name}"
    return None


# ------------------------------------------------------------------ checks

def _node_checks(c: Component, tree_paths: set[str], files: dict) -> list[Check]:
    out: list[Check] = []
    pkg = c.manifest if isinstance(c.manifest, dict) else {}
    j = lambda n: posixpath.join(c.root, n) if c.root else n  # noqa: E731
    locks = [n for n in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb") if j(n) in tree_paths]
    if not locks:
        out.append(Check("lockfile", "No lockfile committed", "warn", "medium",
                         "Without a lockfile the host may install newer, untested dependency versions than you tested with.",
                         "Run `npm install` and commit package-lock.json.", c.label))
    elif len(locks) > 1:
        out.append(Check("lockfile", "Multiple lockfiles", "warn", "medium",
                         f"Found {', '.join(locks)}. Hosts pick one package manager, and the other lockfile drifts.",
                         "Keep one package manager and delete the other lockfiles.", c.label))
    else:
        out.append(Check("lockfile", f"Lockfile present ({locks[0]})", "pass", "low", "", "", c.label))

    if c.kind in {"frontend", "fullstack"} and not c.build_cmd:
        out.append(Check("build_script", "No build script", "fail", "high",
                         "Frontend hosts run `npm run build`, but package.json has no 'build' script.",
                         "Add \"build\": \"vite build\" (or your framework's build).", c.label))
    if c.kind == "backend" and not c.start_cmd:
        out.append(Check("start_script", "No start script", "fail", "high",
                         "The host doesn't know how to launch the server.",
                         "Add \"start\": \"node server.js\" to package.json scripts.", c.label))
    elif c.kind == "backend":
        out.append(Check("start_script", "Start script defined", "pass", "low", "", "", c.label))

    if not ((pkg.get("engines") or {}).get("node") or j(".nvmrc") in tree_paths or j(".node-version") in tree_paths):
        out.append(Check("node_version", "Node version not pinned", "warn", "low",
                         "The host's default Node may differ from yours, which can surface syntax or engine errors at build time.",
                         "Add .nvmrc with `20` and \"engines\": {\"node\": \">=20\"}.", c.label))

    srcs = _sources(files, c.root)
    if c.kind == "backend":
        uses_port = any(re.search(r"process\.env\.PORT|process\.env\[['\"]PORT", s) for s in srcs.values())
        hard = [(p, m) for p, s in srcs.items() for m in [re.search(r"\.listen\(\s*(\d{2,5})\s*[,)]", s)] if m]
        if hard and not uses_port:
            p, m = hard[0]
            out.append(Check("port", f"Hardcoded port {m.group(1)}", "fail", "critical",
                             f"{p}:{_line_of(srcs[p], m.start())} listens on a fixed port. Render, Railway and Heroku assign the port through $PORT and kill apps that don't use it.",
                             "const PORT = process.env.PORT || 3000; app.listen(PORT, '0.0.0.0')", c.label, [p]))
        elif uses_port:
            out.append(Check("port", "Reads $PORT", "pass", "low", "", "", c.label))

    if c.kind in {"frontend", "fullstack"}:
        hits = []
        for p, s in _sources(files, c.root, (".js", ".mjs", ".ts", ".jsx", ".tsx")).items():
            if CONFIG_FILE.search(p):  # dev-server proxies in vite.config etc. are fine
                continue
            for m in re.finditer(r"https?://(?:localhost|127\.0\.0\.1):\d+", s):
                line = s[s.rfind("\n", 0, m.start()) + 1: s.find("\n", m.end()) if s.find("\n", m.end()) != -1 else len(s)]
                if re.search(r"import\.meta\.env|process\.env|\?\?|\|\|", line):  # env var with a localhost fallback
                    continue
                hits.append((p, m))
                break
        if hits:
            p, m = hits[0]
            out.append(Check("localhost_api", "Frontend calls localhost", "fail", "high",
                             f"{p}:{_line_of(srcs[p], m.start())} fetches {m.group(0)}. In production that points at the visitor's own computer"
                             + (f" ({len(hits)} files)." if len(hits) > 1 else "."),
                             "Use an env var: const API = import.meta.env.VITE_API_URL (Vite) / process.env.NEXT_PUBLIC_API_URL (Next).",
                             c.label, [h[0] for h in hits[:5]]))
        if "react-router-dom" in c.deps and c.framework != "Next.js" and j("vercel.json") not in tree_paths \
                and "vercel.json" not in tree_paths and j("netlify.toml") not in tree_paths and j("public/_redirects") not in tree_paths:
            out.append(Check("spa_routing", "Client-side routes will 404 on refresh", "warn", "medium",
                             "React Router is used, but there's no rewrite rule, so deep links like /dashboard return 404 on Vercel/Netlify.",
                             "Add the generated vercel.json (rewrites everything to /index.html).", c.label))
    return out


def _python_checks(c: Component, tree_paths: set[str], files: dict) -> list[Check]:
    out: list[Check] = []
    j = lambda n: posixpath.join(c.root, n) if c.root else n  # noqa: E731
    reqs = c.manifest if isinstance(c.manifest, list) else []
    if reqs:
        unpinned = [n for n, spec in reqs if not re.search(r"[=<>~]", spec)]
        if len(unpinned) > max(2, len(reqs) // 2):
            out.append(Check("pinning", f"{len(unpinned)}/{len(reqs)} dependencies unpinned", "warn", "medium",
                             f"Unpinned: {', '.join(unpinned[:8])}{'…' if len(unpinned) > 8 else ''}. A new release can break the build on deploy day.",
                             "Pin versions: `pip freeze | grep -i <name>` → name==x.y.z.", c.label))
        else:
            out.append(Check("pinning", "Dependencies pinned", "pass", "low", "", "", c.label))
    elif j("requirements.txt") not in tree_paths:
        out.append(Check("requirements", "No requirements.txt", "warn", "medium",
                         "Many hosts (Render, Heroku-style buildpacks) look for requirements.txt by default.",
                         "pip freeze > requirements.txt (from a clean venv).", c.label))

    if c.framework == "FastAPI" and not ({"uvicorn", "gunicorn", "hypercorn"} & c.deps):
        out.append(Check("asgi_server", "FastAPI without uvicorn", "fail", "critical",
                         "FastAPI needs an ASGI server to run, and uvicorn isn't in the dependencies.",
                         "Add uvicorn[standard] to requirements.txt.", c.label))
    if c.framework in {"Flask", "Django"} and "gunicorn" not in c.deps and "waitress" not in c.deps:
        out.append(Check("wsgi_server", f"{c.framework} without a production server", "warn", "high",
                         f"Without gunicorn the app runs {c.framework}'s single-threaded dev server, or doesn't start at all.",
                         "Add gunicorn to requirements.txt.", c.label))

    if "opencv-python" in c.deps or "opencv-contrib-python" in c.deps:
        out.append(Check("opencv", "Desktop OpenCV build on a server", "fail", "critical",
                         "opencv-python links libGL, which server images don't have. The app crashes on `import cv2` with libGL.so.1.",
                         "Replace with opencv-python-headless.", c.label))
    heavy = sorted(HEAVY_ML & c.deps - {"opencv-python", "opencv-contrib-python"})
    if heavy:
        out.append(Check("heavy_ml", f"Heavy ML stack: {', '.join(heavy)}", "warn", "high",
                         "These dependencies are hundreds of MB to several GB, so they won't fit Vercel functions (250 MB) and can run out of memory on 512 MB free tiers.",
                         "Deploy as a container on Render/Railway/HF Spaces; use CPU-only torch (--index-url https://download.pytorch.org/whl/cpu) and small models.",
                         c.label))

    pinned_py = j(".python-version") in tree_paths or j("runtime.txt") in tree_paths or \
        bool(re.search(r"requires-python|python\s*=", _file(files, c.root, "pyproject.toml") or ""))
    if not pinned_py:
        out.append(Check("python_version", "Python version not pinned", "warn", "low",
                         "Hosts default to their own Python version (often the newest). Some ML wheels lag behind new Python releases.",
                         "Add .python-version containing 3.11.", c.label))

    srcs = _sources(files, c.root, (".py",))
    uses_port = any(re.search(r"(?:environ\.get|getenv|environ\[)\(?\s*['\"]PORT['\"]", s) for s in srcs.values())
    has_proc = any(p in tree_paths for p in (j("Procfile"), j("Dockerfile"), "render.yaml", j("render.yaml")))
    for p, s in srcs.items():
        if m := re.search(r"uvicorn\.run\([^)]*host\s*=\s*['\"](127\.0\.0\.1|localhost)['\"]", s):
            out.append(Check("bind_host", "Server bound to localhost", "fail", "critical",
                             f"{p}:{_line_of(s, m.start())} binds {m.group(1)}, which is unreachable from outside the container.",
                             "Use host='0.0.0.0', port=int(os.getenv('PORT', 8000)), or a start command.", c.label, [p]))
            break
        if m := re.search(r"\.run\([^)]*debug\s*=\s*True", s):
            out.append(Check("debug", "debug=True in app.run()", "warn", "medium",
                             f"{p}:{_line_of(s, m.start())} enables the debugger. Anyone who can trigger an error can execute code on your server.",
                             "Drive it from an env var: debug=os.getenv('DEBUG') == '1'.", c.label, [p]))
            break
    if c.kind == "backend" and not uses_port and not has_proc:
        out.append(Check("start_command", "No start command or $PORT handling", "warn", "high",
                         "There's no Procfile/Dockerfile/render.yaml and the code never reads PORT, so the host can't know how to start the server or which port it listens on.",
                         f"Use the generated config. Start command: {c.start_cmd or 'see Dockerfile'}", c.label))
    elif c.kind == "backend":
        out.append(Check("start_command", "Start command / $PORT handled", "pass", "low", "", "", c.label))
    return out


def _repo_checks(tree: list[dict], files: dict, used_env: dict[str, list[str]], documented: set[str]) -> list[Check]:
    out: list[Check] = []
    paths = [t["path"] for t in tree]
    env_files = [p for p in paths if re.search(r"(^|/)\.env(\.(local|production|prod|development|dev))?$", p)]
    if env_files:
        out.append(Check("env_committed", ".env file committed to git", "fail", "critical",
                         f"{', '.join(env_files[:3])} is in the repo. Any secrets in it are public and stay in git history even after you delete the file.",
                         "Rotate every key in it, then `git rm --cached .env`, add .env to .gitignore, and commit.", "repo", env_files))
    gi = files.get(".gitignore", "")
    if not env_files and ".env" not in gi:
        out.append(Check("gitignore_env", ".env not in .gitignore", "warn", "medium",
                         "One `git add .` away from leaking your keys.", "Add `.env` to .gitignore.", "repo"))

    leaks = []
    for p, text in files.items():
        if not p.endswith((".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".json", ".yml", ".yaml", ".toml")) \
                or p.endswith(("package-lock.json",)):
            continue
        for name, rx, _ in SECRET_RULES:
            if name in {"url_password", "bearer", "jwt"}:
                continue
            for m in rx.finditer(text):
                val = m.group(0)
                if name == "secret_assignment" and re.search(r"(os\.|process\.env|getenv|environ|\$\{|<|your|xxx|example|changeme|placeholder|\.\.\.)", val, re.I):
                    continue
                leaks.append(f"{p}:{_line_of(text, m.start())} ({name.replace('_', ' ')})")
                break
    if leaks:
        out.append(Check("hardcoded_secrets", f"{len(leaks)} hardcoded secret(s) in source", "fail", "critical",
                         "Found: " + "; ".join(leaks[:5]) + ". Bots scrape GitHub for keys within minutes.",
                         "Move them to environment variables and rotate the exposed keys now.", "repo",
                         [lk.split(":")[0] for lk in leaks[:5]]))
    else:
        out.append(Check("hardcoded_secrets", "No hardcoded secrets in scanned files", "pass", "low", "", "", "repo"))

    junk = sorted({p.split("/")[0] if p.split("/")[0] in {"node_modules", "venv", ".venv", "__pycache__"} else
                   next((d for d in p.split("/") if d in {"node_modules", "venv", ".venv", "__pycache__"}), "")
                   for p in paths} - {""})
    if junk:
        out.append(Check("junk_committed", f"Committed: {', '.join(junk)}", "warn", "medium",
                         "Installed dependencies or bytecode are in git. This bloats the repo, can break builds with platform-specific binaries, and slows every clone.",
                         f"git rm -r --cached {' '.join(junk)} && add them to .gitignore", "repo"))

    big = [(t["path"], t["size"]) for t in tree if t.get("size", 0) > 40_000_000 or
           (t["path"].endswith(MODEL_EXT) and t.get("size", 0) > 15_000_000)]
    if big:
        out.append(Check("large_files", f"{len(big)} large file(s) / model weights in repo", "warn", "medium",
                         "; ".join(f"{p} ({s / 1e6:.0f} MB)" for p, s in big[:4]) + ". This slows deploys and counts toward image size limits.",
                         "Host weights on HF Hub or GitHub Releases and download them at startup, or use Git LFS.", "repo",
                         [p for p, _ in big[:4]]))

    # vars only read in build config files (vite.config.ts etc.) are optional build flags
    runtime_env = {v for v, ps in used_env.items() if not all(CONFIG_FILE.search(p) for p in ps)}
    undocumented = sorted(v for v in runtime_env if v not in documented and v not in BUILTIN_ENV)
    if undocumented:
        out.append(Check("env_documented", f"{len(undocumented)} env var(s) used but not in .env.example", "warn", "high",
                         "Code reads: " + ", ".join(undocumented[:12]) + ". The host needs each one set, or the app crashes or misbehaves at runtime.",
                         "Use the generated .env.example, then set each variable in your host's dashboard.", "repo"))
    elif used_env:
        out.append(Check("env_documented", "All env vars documented", "pass", "low", "", "", "repo"))

    if not any(posixpath.basename(p).lower() == "readme.md" for p in paths):
        out.append(Check("readme", "No README", "warn", "low", "Judges and teammates land here first.",
                       "Add setup + deploy steps.", "repo"))
    return out


# ------------------------------------------------------------------ generators

def _dockerfile(c: Component) -> str:
    if c.stack == "python":
        start = (c.start_cmd or "python main.py").replace("$PORT", "${PORT}")
        apt = "\nRUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*" \
            if {"opencv-python", "opencv-python-headless", "ultralytics", "mediapipe"} & c.deps else ""
        torch = "\n# CPU-only torch keeps the image ~1.5 GB smaller\nRUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu" \
            if "torch" in c.deps else ""
        return f"""FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
WORKDIR /app{apt}{torch}
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
CMD {start}
"""
    if c.kind == "frontend":
        out_dir = "build" if c.framework == "Create React App" else "dist"
        return f"""FROM node:20-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /app/{out_dir} /usr/share/nginx/html
RUN printf 'server {{ listen 80; location / {{ root /usr/share/nginx/html; try_files $uri /index.html; }} }}' > /etc/nginx/conf.d/default.conf
EXPOSE 80
"""
    build = "RUN npm run build\n" if c.build_cmd else ""
    return f"""FROM node:20-alpine
ENV NODE_ENV=production PORT=3000
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
COPY . .
{build}EXPOSE 3000
CMD ["npm", "start"]
"""


def _render_yaml(comps: list[Component], env_vars: list[str]) -> str | None:
    services = [c for c in comps if c.kind in {"backend", "app", "fullstack"} and c.target.startswith("Render")]
    if not services:
        return None
    lines = ["services:"]
    for c in services:
        name = (c.root or "app").replace("/", "-").lower()
        lines += [f"  - type: web", f"    name: {name}", f"    runtime: {'python' if c.stack == 'python' else 'node'}",
                  "    plan: free"]
        if c.root:
            lines.append(f"    rootDir: {c.root}")
        if c.stack == "python":
            lines += ["    buildCommand: pip install -r requirements.txt",
                      f"    startCommand: {c.start_cmd or 'python main.py'}"]
        else:
            lines += [f"    buildCommand: npm ci{' && npm run build' if c.build_cmd else ''}",
                      f"    startCommand: {c.start_cmd or 'node server.js'}"]
        if c.stack == "python":
            lines += ["    envVars:", "      - key: PYTHON_VERSION", "        value: 3.11.9"]
        else:
            lines += ["    envVars:", "      - key: NODE_VERSION", "        value: 20"]
        for v in env_vars[:20]:
            lines += [f"      - key: {v}", "        sync: false"]
    return "\n".join(lines) + "\n"


def _target(c: Component) -> str:
    if c.kind == "frontend":
        return "Vercel (static)"
    if c.framework == "Next.js":
        return "Vercel"
    if HEAVY_ML & c.deps:
        return "Render (Docker) / Hugging Face Spaces"
    if c.framework in {"Streamlit", "Gradio"}:
        return "Render / Streamlit Community Cloud" if c.framework == "Streamlit" else "Hugging Face Spaces"
    return "Render (web service)"


# ------------------------------------------------------------------ entrypoint

def analyze(tree: list[dict], files: dict[str, str], repo_name: str = "") -> dict:
    tree_paths = {t["path"] for t in tree}
    comps = find_components(tree, files)

    used_env: dict[str, list[str]] = {}
    for p, text in _sources(files).items():
        for rx in ENV_PATTERNS:
            for m in rx.finditer(text):
                used_env.setdefault(m.group(1), [])
                if p not in used_env[m.group(1)]:
                    used_env[m.group(1)].append(p)
    documented: set[str] = set()
    for p, text in files.items():
        if re.search(r"(^|/)\.env\.(example|sample|template)$", p):
            documented |= set(re.findall(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", text, re.M))

    checks: list[Check] = []
    for c in comps:
        if c.stack == "python":
            c.start_cmd = infer_python_start(c, files)
            checks += _python_checks(c, tree_paths, files)
        else:
            checks += _node_checks(c, tree_paths, files)
        c.target = _target(c)
    checks += _repo_checks(tree, files, used_env, documented)

    if not comps:
        checks.insert(0, Check("no_manifest", "No deployable app found", "fail", "critical",
                               "There's no package.json, requirements.txt or pyproject.toml, so the host can't tell how to build this.",
                               "Add a dependency manifest at the app's root.", "repo"))

    score = 100
    for ch in checks:
        if ch.status == "fail":
            score -= SEVERITY_PENALTY[ch.severity]
        elif ch.status == "warn":
            score -= SEVERITY_PENALTY[ch.severity] // 2
    score = max(0, score)
    grade = "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "F"

    env_list = sorted(v for v in used_env if v not in BUILTIN_ENV)
    generated: list[dict] = []
    if env_list:
        generated.append({"path": ".env.example",
                          "content": "# Generated by DeployDoctor: variables your code reads\n" +
                                     "".join(f"{v}=\n" for v in env_list),
                          "note": "Commit this file (no values). Set the real values in your host's dashboard."})
    for c in comps:
        if c.kind in {"backend", "app"} or c.stack == "python" or (c.kind == "frontend" and len(comps) == 1):
            if (posixpath.join(c.root, "Dockerfile") if c.root else "Dockerfile") not in tree_paths:
                generated.append({"path": posixpath.join(c.root, "Dockerfile") if c.root else "Dockerfile",
                                  "content": _dockerfile(c),
                                  "note": f"{c.framework} container: binds $PORT and keeps the image slim."})
    if ry := _render_yaml(comps, env_list):
        generated.append({"path": "render.yaml", "content": ry,
                          "note": "Render Blueprint: New → Blueprint → pick this repo. Secrets are prompted (sync: false)."})
    if any(ch.id == "spa_routing" for ch in checks):
        fe = next(c for c in comps if c.kind == "frontend")
        generated.append({"path": posixpath.join(fe.root, "vercel.json") if fe.root else "vercel.json",
                          "content": '{\n  "rewrites": [{ "source": "/(.*)", "destination": "/index.html" }]\n}\n',
                          "note": "Fixes 404s on page refresh for client-side routes."})
    if any(ch.id == "opencv" for ch in checks):
        c = next(c for c in comps if {"opencv-python", "opencv-contrib-python"} & c.deps)
        req = _file(files, c.root, "requirements.txt") or ""
        new = re.sub(r"(?im)^opencv-(?:contrib-)?python(?=\s*(?:[=<>~!]|$))", "opencv-python-headless", req)
        generated.append({"path": posixpath.join(c.root, "requirements.txt") if c.root else "requirements.txt",
                          "content": new, "note": "opencv-python → opencv-python-headless."})

    order = {"fail": 0, "warn": 1, "info": 2, "pass": 3}
    sev = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    checks.sort(key=lambda ch: (order[ch.status], sev[ch.severity]))
    return {
        "repo": repo_name,
        "score": score,
        "grade": grade,
        "components": [{"root": c.label, "stack": c.stack, "framework": c.framework, "kind": c.kind,
                        "start": c.start_cmd, "build": c.build_cmd, "target": c.target,
                        "deps": len(c.deps)} for c in comps],
        "checks": [ch.as_dict() for ch in checks],
        "counts": {s: sum(1 for ch in checks if ch.status == s) for s in ("fail", "warn", "pass")},
        "env_vars": [{"name": v, "files": used_env[v][:3], "documented": v in documented} for v in env_list],
        "generated": generated,
        "files_scanned": len(files),
        "tree_size": len(tree),
    }
