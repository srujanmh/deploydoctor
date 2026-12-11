"""Failure-signature knowledge base.

Each Signature describes one well-known way a build or deploy fails: the log
patterns that identify it, why it happens, how to fix it, and (where possible) a
generator that writes the patch file. Named regex groups (e.g. ``(?P<mod>...)``)
are pulled out of the log and substituted into the explanation and the patch.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

Patch = dict  # {"path": str, "content": str, "mode": "create" | "append", "note": str}

# import name -> pip package name, for "No module named X"
PY_IMPORT_TO_PACKAGE = {
    "cv2": "opencv-python-headless",
    "PIL": "Pillow",
    "sklearn": "scikit-learn",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
    "bs4": "beautifulsoup4",
    "jwt": "PyJWT",
    "psycopg2": "psycopg2-binary",
    "MySQLdb": "mysqlclient",
    "google.generativeai": "google-generativeai",
    "google": "google-generativeai",
    "dateutil": "python-dateutil",
    "magic": "python-magic",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "fitz": "PyMuPDF",
    "Crypto": "pycryptodome",
    "serial": "pyserial",
    "telegram": "python-telegram-bot",
    "multipart": "python-multipart",
    "jose": "python-jose",
    "ultralytics": "ultralytics",
    "torch": "torch",
    "skimage": "scikit-image",
    "attr": "attrs",
}


def pip_package_for(module: str) -> str:
    if module in PY_IMPORT_TO_PACKAGE:
        return PY_IMPORT_TO_PACKAGE[module]
    root = module.split(".")[0]
    return PY_IMPORT_TO_PACKAGE.get(root, root.replace("_", "-"))


def npm_package_for(spec: str) -> str:
    """'lodash/merge' -> 'lodash', '@scope/pkg/sub' -> '@scope/pkg'. Relative paths -> ''."""
    if spec.startswith((".", "/")):
        return ""
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") else parts[0]


@dataclass
class Signature:
    id: str
    title: str
    category: str          # dependency | build | runtime | config | network | resources | docker | platform | git
    severity: str          # critical | high | medium | low
    priority: int          # higher = more likely to be the ROOT cause when several match
    patterns: list[str]
    cause: str             # may reference named groups, e.g. {mod}
    fixes: list[str]       # may reference named groups
    patch: Callable[[dict], list[Patch]] | None = None
    stack: str = "any"     # any | node | python | docker
    symptom: bool = False  # True = usually a knock-on effect of another failure (ranked below real causes)
    refine: Callable[[dict], dict] | None = None  # optional overrides of cause/fixes based on captured values
    compiled: list[re.Pattern[str]] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self.compiled = [re.compile(p, re.IGNORECASE) for p in self.patterns]


# ---------------------------------------------------------------- patch makers

def _patch_python_dep(v: dict) -> list[Patch]:
    mod = v.get("mod", "")
    if not mod:
        return []
    pkg = pip_package_for(mod)
    return [{"path": "requirements.txt", "mode": "append", "content": f"{pkg}\n",
             "note": f"Python import '{mod}' is provided by the pip package '{pkg}'."}]


def _patch_node_dep(v: dict) -> list[Patch]:
    pkg = npm_package_for(v.get("mod", ""))
    if not pkg:
        return []
    return [{"path": "terminal", "mode": "command", "content": f"npm install {pkg} --save\n",
             "note": "Run locally, then commit both package.json and package-lock.json."}]


def _patch_port_python(_: dict) -> list[Patch]:
    return [{"path": "Procfile", "mode": "create",
             "content": "web: uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}\n",
             "note": "Swap 'main:app' for your module:variable. Flask: gunicorn app:app --bind 0.0.0.0:$PORT"}]


def _patch_port_generic(_: dict) -> list[Patch]:
    return [{"path": "server.js (snippet)", "mode": "snippet",
             "content": "const PORT = process.env.PORT || 3000;\napp.listen(PORT, '0.0.0.0', () => console.log(`listening on ${PORT}`));\n",
             "note": "Node/Express. Python: uvicorn main:app --host 0.0.0.0 --port $PORT"}]


def _patch_env_example(v: dict) -> list[Patch]:
    var = v.get("var", "")
    if not var:
        return []
    return [{"path": ".env.example", "mode": "append", "content": f"{var}=\n",
             "note": f"Document it here, then set the real value of {var} in your host's Environment settings (never commit .env)."}]


def _patch_npmrc(_: dict) -> list[Patch]:
    return [{"path": ".npmrc", "mode": "create", "content": "legacy-peer-deps=true\n",
             "note": "Stop-gap. The real fix is aligning the conflicting package versions."}]


def _patch_nvmrc(_: dict) -> list[Patch]:
    return [{"path": ".nvmrc", "mode": "create", "content": "20\n",
             "note": "Also add \"engines\": {\"node\": \">=20\"} to package.json; Vercel and Render read it."}]


def _patch_python_version(_: dict) -> list[Patch]:
    return [{"path": ".python-version", "mode": "create", "content": "3.11\n",
             "note": "Render reads .python-version; Heroku-style hosts read runtime.txt (python-3.11.9)."}]


def _patch_opencv_headless(_: dict) -> list[Patch]:
    return [{"path": "requirements.txt", "mode": "replace-line",
             "content": "opencv-python-headless\n",
             "note": "Replace opencv-python with opencv-python-headless. Servers have no display, so the GUI build needs libGL."}]


def _patch_gitattributes(_: dict) -> list[Patch]:
    return [{"path": ".gitattributes", "mode": "create",
             "content": "* text=auto\n*.sh text eol=lf\nDockerfile text eol=lf\n",
             "note": "Then run: git add --renormalize . && git commit -m 'normalize line endings'"}]


def _patch_heap(_: dict) -> list[Patch]:
    return [{"path": "Environment variable", "mode": "env",
             "content": "NODE_OPTIONS=--max-old-space-size=4096\n",
             "note": "Set in your host's build environment. Keep it below the plan's RAM limit."}]


def _patch_ci_false(_: dict) -> list[Patch]:
    return [{"path": "package.json (scripts)", "mode": "snippet",
             "content": "\"build\": \"CI=false react-scripts build\"\n",
             "note": "Better long-term: fix the lint warnings it lists."}]


def _patch_vercel_spa(_: dict) -> list[Patch]:
    return [{"path": "vercel.json", "mode": "create",
             "content": '{\n  "rewrites": [{ "source": "/(.*)", "destination": "/index.html" }]\n}\n',
             "note": "Sends every client-side route to index.html so React Router can handle it."}]


def _patch_vite_output(_: dict) -> list[Patch]:
    return [{"path": "vercel.json", "mode": "create",
             "content": '{\n  "buildCommand": "npm run build",\n  "outputDirectory": "dist"\n}\n',
             "note": "Vite builds to dist/, Create React App to build/. Match whatever your build writes."}]


def _patch_sqlalchemy_url(_: dict) -> list[Patch]:
    return [{"path": "database.py (snippet)", "mode": "snippet",
             "content": "url = os.environ['DATABASE_URL']\nif url.startswith('postgres://'):\n    url = url.replace('postgres://', 'postgresql://', 1)\n",
             "note": "SQLAlchemy 1.4+ dropped the 'postgres://' alias that Heroku/Render URLs still use."}]


def _patch_cors(_: dict) -> list[Patch]:
    return [{"path": "main.py (FastAPI snippet)", "mode": "snippet",
             "content": ("from fastapi.middleware.cors import CORSMiddleware\n"
                         "app.add_middleware(CORSMiddleware,\n"
                         "    allow_origins=[os.getenv('FRONTEND_URL', 'http://localhost:5173')],\n"
                         "    allow_methods=['*'], allow_headers=['*'])\n"),
             "note": "Express: app.use(cors({ origin: process.env.FRONTEND_URL })). Avoid '*' when sending credentials."}]


def _patch_prisma(_: dict) -> list[Patch]:
    return [{"path": "package.json (scripts)", "mode": "snippet",
             "content": "\"postinstall\": \"prisma generate\"\n",
             "note": "Hosts cache node_modules, so the Prisma client must be regenerated on every build."}]


def _patch_dockerignore(_: dict) -> list[Patch]:
    return [{"path": ".dockerignore", "mode": "create",
             "content": "node_modules\n.git\n.env\n__pycache__\n*.pyc\n.venv\nvenv\ndist\nbuild\n",
             "note": "Also check that the COPY source path is relative to the build context (the folder you run docker build in)."}]


def _patch_exec_permission(v: dict) -> list[Patch]:
    path = v.get("path") or "start.sh"
    return [{"path": "terminal", "mode": "command",
             "content": f"git update-index --chmod=+x {path}\ngit commit -m 'make {path} executable'\n",
             "note": "Windows checkouts drop the executable bit; this records it in git."}]


def _patch_large_file(_: dict) -> list[Patch]:
    return [{"path": "terminal", "mode": "command",
             "content": "git lfs install\ngit lfs track \"*.pt\" \"*.onnx\" \"*.h5\" \"*.pth\"\ngit add .gitattributes\n",
             "note": "Or keep weights out of git: upload to a release/HF Hub and download at startup."}]


def _refine_relative_import(v: dict) -> dict:
    mod = v.get("mod", "")
    if not mod.startswith((".", "/")):
        return {}
    name = mod.rstrip("/").split("/")[-1]
    return {
        "title": "Local import path doesn't match a file (case-sensitive)",
        "cause": (f"'{mod}' is a local file import, not a package. It resolves on Windows/macOS but not on the "
                  f"Linux build server, almost always because the file name's letter case differs (e.g. {name}.jsx vs "
                  f"{name[:1].lower() + name[1:]}.jsx), or the file was never committed."),
        "fixes": [f"Compare the import '{mod}' with the real file name character by character.",
                  "If you only changed the case of a file name, git may not have noticed: "
                  "`git mv src/components/old.jsx src/components/New.jsx`.",
                  "Run `git ls-files | grep -i " + name + "` to see what's actually committed."],
        "patches": [{"path": "terminal", "mode": "command",
                     "content": f"git ls-files | grep -i {name}\ngit config core.ignorecase false\n",
                     "note": "Shows the committed spelling; disabling ignorecase makes git track case renames."}],
    }


# ---------------------------------------------------------------- the library

SIGNATURES: list[Signature] = [
    # ---------- dependencies
    Signature(
        "py_module_missing", "Python module not installed", "dependency", "critical", 90,
        [r"ModuleNotFoundError: No module named ['\"](?P<mod>[\w.]+)['\"]",
         r"ImportError: No module named (?P<mod>[\w.]+)"],
        "The code imports '{mod}' but it isn't listed in requirements.txt, so the host never installs it. It works on your machine because it's installed there globally.",
        ["Add the package that provides '{mod}' to requirements.txt.",
         "Run `pip freeze > requirements.txt` inside a clean virtualenv to catch others.",
         "Check the import isn't a local file that's been gitignored or misnamed."],
        _patch_python_dep, "python"),
    Signature(
        "node_module_missing", "Node module cannot be resolved", "dependency", "critical", 90,
        [r"Cannot find module ['\"](?P<mod>[^'\"]+)['\"]",
         r"Module not found: (?:Error: )?Can't resolve ['\"](?P<mod>[^'\"]+)['\"]",
         r"Failed to resolve import ['\"](?P<mod>[^'\"]+)['\"]",
         r"Could not resolve ['\"](?P<mod>[^'\"]+)['\"]"],
        "The build can't find '{mod}'. Either it's missing from package.json, or the import path's letter case doesn't match the file on disk. Windows and macOS ignore case, but Linux build servers don't.",
        ["If '{mod}' is a package: `npm install` it so it lands in package.json.",
         "If it's a local file: make the import's case match the file name exactly.",
         "If it's in devDependencies but needed at runtime, move it to dependencies."],
        _patch_node_dep, "node", refine=lambda v: _refine_relative_import(v)),
    Signature(
        "npm_eresolve", "npm peer dependency conflict", "dependency", "high", 80,
        [r"npm ERR! code ERESOLVE", r"ERESOLVE (?:unable to resolve|could not resolve)"],
        "Two packages need incompatible versions of the same peer dependency. npm 7+ refuses to install instead of warning.",
        ["Read the 'Found:' / 'Could not resolve dependency:' lines and align those versions.",
         "Stop-gap: add an .npmrc with legacy-peer-deps=true."],
        _patch_npmrc, "node"),
    Signature(
        "lockfile_out_of_sync", "Lockfile out of sync with package.json", "dependency", "high", 82,
        [r"npm ci.{0,40}can only install packages when your package\.json and package-lock\.json",
         r"ERR_PNPM_OUTDATED_LOCKFILE", r"frozen-lockfile", r"Your lockfile needs to be updated",
         r"lockfile .{0,30}(?:is )?out of date"],
        "package.json was edited without regenerating the lockfile. CI installs from the lockfile and refuses the mismatch.",
        ["Run `npm install` (or pnpm/yarn install) locally.",
         "Commit the updated lockfile together with package.json.",
         "Use only one package manager: delete stray yarn.lock or pnpm-lock.yaml."],
        None, "node"),
    Signature(
        "pip_no_distribution", "pip can't find a matching version", "dependency", "high", 85,
        [r"No matching distribution found for (?P<pkg>[\w.\-\[\]=<>~!]+)",
         r"Could not find a version that satisfies the requirement (?P<pkg>[\w.\-\[\]=<>~!]+)"],
        "'{pkg}' has no release for this host's Python version and platform, or the pinned version doesn't exist.",
        ["Check the package's PyPI page for wheels matching the host's Python version.",
         "Loosen the pin, or set the host's Python version to one the package supports (see .python-version).",
         "Look for typos in the package name."],
        _patch_python_version, "python"),
    Signature(
        "pip_build_failed", "Native package failed to compile", "dependency", "high", 78,
        [r"Failed building wheel for (?P<pkg>[\w.\-]+)", r"Failed to build (?P<pkg>[\w.\-]+)",
         r"error: subprocess-exited-with-error", r"Microsoft Visual C\+\+ [\d.]+ or greater is required",
         r"pg_config executable not found", r"legacy-install-failure"],
        "A dependency ('{pkg}') ships as source and needs a C compiler or system headers that the build image doesn't have.",
        ["Use a binary wheel instead, e.g. psycopg2 -> psycopg2-binary.",
         "Pin a version that publishes wheels for the host's Python.",
         "In Docker: `apt-get install -y build-essential` (plus libpq-dev etc.) before pip install."],
        None, "python"),
    Signature(
        "python_version_mismatch", "Python version not supported", "config", "high", 84,
        [r"requires a different Python: (?P<have>[\d.]+) not in ['\"](?P<want>[^'\"]+)['\"]",
         r"Requires-Python (?P<want>[><=~!\d., ]+)", r"Ignored the following versions that require a different python version"],
        "The host runs Python {have}, but a dependency needs {want}.",
        ["Pin the host's Python version (.python-version or runtime.txt).",
         "Or choose package versions that support the host's Python."],
        _patch_python_version, "python"),
    Signature(
        "node_version_mismatch", "Node.js version incompatible", "config", "high", 83,
        [r"The engine \"node\" is incompatible", r"npm WARN EBADENGINE", r"Unsupported engine",
         r"requires (?:a )?Node(?:\.js)? (?:version )?[>=^~ ]*\d+",
         r"SyntaxError: Unexpected token '\?\?='", r"Node\.js v1[0-6]\.\d+ is (?:not supported|no longer supported)"],
        "The host's Node.js is older or newer than your dependencies expect.",
        ["Pin Node with .nvmrc and package.json 'engines'.",
         "Match the version you use locally (`node -v`)."],
        _patch_nvmrc, "node"),

    # ---------- build
    Signature(
        "typescript_error", "TypeScript type error fails the build", "build", "high", 70,
        [r"error TS(?P<code>\d{4,5}):", r"Type error: ", r"Failed to compile\.\s*$"],
        "Production builds type-check strictly. A type error that dev mode only warned about now stops the build.",
        ["Run `npx tsc --noEmit` locally to see every error.",
         "Fix the file:line shown in the evidence; don't silence the whole build."],
        None, "node"),
    Signature(
        "ci_warnings_as_errors", "Lint warnings treated as errors (CI=true)", "build", "medium", 72,
        [r"Treating warnings as errors because process\.env\.CI = true"],
        "Create React App fails the build on any ESLint warning when CI=true, which most hosts set.",
        ["Fix the warnings listed above this line (unused vars, missing deps in useEffect).",
         "Or prefix the build script with CI=false."],
        _patch_ci_false, "node"),
    Signature(
        "js_heap_oom", "Node ran out of memory during build", "resources", "high", 76,
        [r"JavaScript heap out of memory", r"Reached heap limit Allocation failed",
         r"FATAL ERROR: .{0,40}Ineffective mark-compacts"],
        "The bundler exceeded Node's default heap limit. This is common with big Next/Vite builds and source maps.",
        ["Raise the heap: NODE_OPTIONS=--max-old-space-size=4096.",
         "Turn off production source maps, or split large dependencies."],
        _patch_heap, "node"),
    Signature(
        "vite_output_dir", "Build output directory not found", "platform", "high", 74,
        [r"No Output Directory named \"(?P<dir>[\w./-]+)\" found",
         r"Error: The (?:publish|output) directory .{0,40}does not exist"],
        "The host looks for the build in '{dir}', but your build writes elsewhere (Vite: dist/, CRA: build/, Next: .next).",
        ["Set the Output Directory in the project settings or vercel.json.",
         "Check the build command actually ran: the root directory may point at the wrong folder in a monorepo."],
        _patch_vite_output, "node"),
    Signature(
        "next_dynamic_usage", "Next.js static rendering bailout", "build", "medium", 68,
        [r"Dynamic server usage", r"useSearchParams\(\) should be wrapped in a suspense boundary",
         r"Error occurred prerendering page \"(?P<page>[^\"]+)\""],
        "Next tried to prerender a page ('{page}') that reads request-time data (cookies, headers, search params).",
        ["Wrap the client component using useSearchParams in <Suspense>.",
         "Or mark the route dynamic: export const dynamic = 'force-dynamic'."],
        None, "node"),
    Signature(
        "prisma_client", "Prisma client not generated", "build", "high", 77,
        [r"PrismaClientInitializationError", r"Prisma has detected that this project was built on Vercel",
         r"@prisma/client did not initialize yet"],
        "The host restored a cached node_modules, so `prisma generate` never ran for this build.",
        ["Add \"postinstall\": \"prisma generate\" to package.json scripts."],
        _patch_prisma, "node"),

    # ---------- runtime / config
    Signature(
        "missing_env_var", "Required environment variable not set", "config", "critical", 88,
        [r"KeyError: ['\"](?P<var>(?-i:[A-Z][A-Z0-9_]{2,}))['\"]",
         r"(?:missing|required|undefined|not set)[^\n]{0,40}?(?:environment variable|env var)s?[:\s'\"`]+(?P<var>(?-i:[A-Z][A-Z0-9_]{2,}))",
         r"environment variable[:\s'\"`]+(?P<var>(?-i:[A-Z][A-Z0-9_]{2,}))[^\n]{0,30}(?:missing|not set|required|undefined)",
         r"The (?P<var>(?-i:[A-Z][A-Z0-9_]*API_KEY)) environment variable is missing",
         r"(?P<var>(?-i:[A-Z][A-Z0-9_]{2,})) (?:is not set|is undefined|must be set)",
         r"api_key client option must be set"],
        "The app reads {var} at startup, but it was never set on the host. Your local .env file isn't deployed (and shouldn't be).",
        ["Add {var} in the host's dashboard (Vercel: Settings -> Environment Variables; Render: Environment).",
         "Redeploy after adding it, because most hosts only read env vars at build or boot.",
         "List it in .env.example so teammates and judges know it's required."],
        _patch_env_example),
    Signature(
        "db_localhost", "Database URL points at localhost", "network", "critical", 86,
        [r"ECONNREFUSED (?:127\.0\.0\.1|::1|localhost):(?P<port>\d+)",
         r"connection to server at \"(?:localhost|127\.0\.0\.1)\"", r"Can't connect to MySQL server on '(?:localhost|127\.0\.0\.1)'",
         r"could not connect to server: Connection refused", r"connect ECONNREFUSED 127\.0\.0\.1"],
        "In production the app is trying to reach a database on localhost:{port}. Your laptop's database doesn't exist on the server.",
        ["Create a managed database (Neon, Supabase, Render Postgres, MongoDB Atlas).",
         "Read the connection string from DATABASE_URL instead of hardcoding localhost.",
         "Set DATABASE_URL in the host's environment settings."],
        lambda v: _patch_env_example({"var": "DATABASE_URL"})),
    Signature(
        "mongo_unreachable", "MongoDB cluster unreachable", "network", "high", 81,
        [r"MongoServerSelectionError", r"MongoNetworkError", r"querySrv E(?:NOTFOUND|CONNREFUSED)",
         r"Could not connect to any servers in your MongoDB Atlas cluster"],
        "The server can't reach Atlas. Usually the cluster's IP Access List doesn't include the host's (changing) IPs, or MONGODB_URI is wrong.",
        ["Atlas -> Network Access -> add 0.0.0.0/0 (or the host's static egress IPs).",
         "Check MONGODB_URI is set on the host, and URL-encode special characters in the password."],
        lambda v: _patch_env_example({"var": "MONGODB_URI"})),
    Signature(
        "sqlalchemy_postgres_scheme", "SQLAlchemy rejects postgres:// URL", "config", "high", 87,
        [r"Can't load plugin: sqlalchemy\.dialects:postgres\b"],
        "Your host hands out 'postgres://' URLs, but SQLAlchemy 1.4+ only accepts 'postgresql://'.",
        ["Rewrite the scheme before creating the engine (see patch)."],
        _patch_sqlalchemy_url, "python"),
    Signature(
        "cors_blocked", "Browser blocked the API call (CORS)", "network", "high", 60,
        [r"blocked by CORS policy", r"No 'Access-Control-Allow-Origin' header",
         r"CORS (?:request did not succeed|header .{0,30}missing)"],
        "The frontend's deployed origin isn't in the backend's CORS allowlist. Localhost worked because it was allowed, or the request went through a dev proxy.",
        ["Add the deployed frontend URL to the backend's allowed origins (via an env var).",
         "Make sure the frontend calls the deployed API URL, not http://localhost."],
        _patch_cors),
    Signature(
        "gunicorn_app_path", "WSGI/ASGI app path is wrong", "runtime", "critical", 89,
        [r"Failed to find attribute '(?P<attr>\w+)' in '(?P<module>[\w.]+)'",
         r"Error loading ASGI app\. (?:Could not import module|Attribute) ['\"](?P<module>[\w.:]+)['\"]",
         r"Worker failed to boot"],
        "The start command points at the wrong module or variable ('{module}'), so the server process exits immediately.",
        ["The format is module:variable. app/main.py with app = FastAPI() -> `app.main:app`.",
         "Run the exact start command locally from the repo root to confirm."],
        _patch_port_python, "python"),

    # ---------- network / ports
    Signature(
        "port_not_bound", "Server never opened the expected port", "network", "critical", 92,
        [r"No open (?:HTTP )?ports? (?:detected|found)", r"Port scan timeout", r"Error R10 \(Boot timeout\)",
         r"Web process failed to bind to \$PORT", r"failed to bind to \$PORT",
         r"Application failed to respond", r"did not respond to (?:the )?health ?check"],
        "The host health-checks the port in $PORT, but your server listens on a hardcoded port or on 127.0.0.1, so it looks dead and gets killed.",
        ["Read the port from the PORT env var.",
         "Bind to 0.0.0.0, not localhost/127.0.0.1.",
         "Make sure the start command launches the web server, not a one-off script."],
        _patch_port_generic, symptom=True),
    Signature(
        "bound_to_localhost", "Server bound to localhost only", "network", "medium", 55,
        [r"(?:Uvicorn running on|Listening on|Running on|Serving on|listening at) https?://(?:127\.0\.0\.1|localhost)(?::(?P<port>\d+))?"],
        "The server listens on 127.0.0.1:{port}, which the platform's router can't reach from outside the container.",
        ["Bind to 0.0.0.0 and use $PORT."],
        _patch_port_python, symptom=True),
    Signature(
        "port_in_use", "Port already in use", "network", "medium", 50,
        [r"EADDRINUSE.{0,40}?:(?P<port>\d+)", r"\[Errno 98\] (?:error while attempting to bind|Address already in use)",
         r"address already in use"],
        "Two processes are trying to listen on port {port}: often a duplicate server start, or a dev server left running in the start command.",
        ["Start exactly one server process in your start command.",
         "Don't run `npm run dev` and `node server.js` concurrently in production."],
        None),
    Signature(
        "command_not_found", "Start/build command not found", "runtime", "high", 75,
        [r"(?:sh: \d+: |bash: (?:line \d+: )?|/bin/sh: (?:\d+: )?)(?P<cmd>[\w.\-]+): (?:command )?not found",
         r"(?P<cmd>[\w.\-]+): command not found",
         r"exec: \"(?P<cmd>[^\"]+)\": executable file not found in \$PATH",
         r"'(?P<cmd>[\w.\-]+)' is not recognized as an internal or external command"],
        "The command '{cmd}' isn't installed in the build/runtime image.",
        ["If '{cmd}' is a Python tool (gunicorn, uvicorn): add it to requirements.txt.",
         "If it's an npm CLI: add it to dependencies (not devDependencies, which may be pruned), or call it via npx.",
         "Check the start command spelling in the host settings."],
        None),
    Signature(
        "request_timeout", "Serverless function timed out", "platform", "high", 66,
        [r"FUNCTION_INVOCATION_TIMEOUT", r"Task timed out after [\d.]+ seconds",
         r"Function invocation timed out", r"504: GATEWAY_TIMEOUT"],
        "The request ran longer than the serverless limit (often 10 to 60 s). That's typical for LLM calls, ML inference or cold-loading a model.",
        ["Stream the response, or move long jobs to a background worker/queue.",
         "Move ML inference to a container host (Render, Railway, Fly) instead of serverless.",
         "Load the model once at module import, not per request."],
        None),

    # ---------- resources
    Signature(
        "oom_killed", "Process killed: out of memory", "resources", "critical", 85,
        [r"\bOOMKilled\b", r"exit(?:ed)? (?:with )?(?:code|status) 137", r"Ran out of memory",
         r"Out of memory: Killed process", r"memory limit exceeded", r"^\s*Killed\s*$"],
        "The container passed its RAM limit (free tiers are often 512 MB) and the kernel killed it. Common culprits: loading torch/YOLO/transformers, or too many workers.",
        ["Use 1 worker on small plans (gunicorn -w 1 / uvicorn --workers 1).",
         "Use CPU-only torch wheels and smaller models (yolov8n, distil-*), or quantize them.",
         "Load models lazily, once, and process images at a smaller resolution."],
        None),
    Signature(
        "disk_full", "No space left on device", "resources", "high", 73,
        [r"No space left on device", r"ENOSPC"],
        "The build image ran out of disk, usually from big ML wheels, cached model downloads or Docker layers.",
        ["Use `pip install --no-cache-dir`, and slim base images.",
         "Don't bake datasets or model weights into the image; download them at runtime."],
        None),
    Signature(
        "vercel_function_too_large", "Serverless bundle exceeds size limit", "platform", "critical", 91,
        [r"exceeded the unzipped maximum size of 250 ?MB", r"Serverless Function .{0,40}exceeds? .{0,30}(?:250|50) ?MB",
         r"Function size (?:limit|exceeded)"],
        "Python ML dependencies (torch, tensorflow, opencv) are far larger than Vercel's 250 MB function limit.",
        ["Deploy the Python/ML backend to Render, Railway or Fly as a container; keep only the frontend on Vercel.",
         "Or call a hosted inference API instead of bundling the model."],
        None),
    Signature(
        "rate_limited", "Upstream API rate limit / quota", "runtime", "medium", 58,
        [r"429 Too Many Requests", r"RateLimitError", r"rate_limit_exceeded", r"RESOURCE_EXHAUSTED",
         r"You exceeded your current quota", r"API rate limit exceeded"],
        "An external API (LLM, GitHub, maps) is rejecting requests because of rate limits or an exhausted quota.",
        ["Add retry with exponential backoff.",
         "Cache responses; use a paid key or a different provider for the demo.",
         "Check the key on the host belongs to the account with credits."],
        None),

    # ---------- python specifics
    Signature(
        "opencv_libgl", "OpenCV needs libGL (no display on server)", "dependency", "critical", 93,
        [r"libGL\.so\.1: cannot open shared object file", r"libgthread-2\.0\.so\.0: cannot open shared object",
         r"ImportError: libGL"],
        "opencv-python is the desktop build and links GUI libraries that server images don't have.",
        ["Replace opencv-python with opencv-python-headless in requirements.txt.",
         "Or in Docker: apt-get install -y libgl1 libglib2.0-0."],
        _patch_opencv_headless, "python"),
    Signature(
        "flask_debug_prod", "Development server running in production", "runtime", "low", 30,
        [r"WARNING: This is a development server\. Do not use it in a production deployment",
         r"Debug mode: on"],
        "The app is served by Flask's dev server, which is single-threaded, unsafe and not meant for hosting.",
        ["Serve with gunicorn: `gunicorn app:app --bind 0.0.0.0:$PORT`.",
         "Turn off debug=True in production."],
        lambda v: [{"path": "Procfile", "mode": "create", "content": "web: gunicorn app:app --bind 0.0.0.0:$PORT\n",
                    "note": "Add gunicorn to requirements.txt."}], "python"),

    # ---------- docker
    Signature(
        "docker_copy_missing", "Docker COPY source not found", "docker", "high", 79,
        [r"COPY failed: (?:file not found|stat .{0,80}no such file)", r"failed to compute cache key: .{0,120}not found",
         r"failed to calculate checksum of ref .{0,120}\"(?P<path>/[^\"]+)\": not found"],
        "A COPY in the Dockerfile references a path that isn't in the build context. It's excluded by .dockerignore, misspelled, or the build ran from the wrong folder.",
        ["Paths in COPY are relative to the build context, not to the Dockerfile.",
         "Check .dockerignore isn't excluding the file.",
         "In monorepos, set the service's root directory correctly."],
        _patch_dockerignore, "docker"),
    Signature(
        "exec_format", "Binary/architecture or entrypoint mismatch", "docker", "high", 80,
        [r"exec format error", r"exec (?P<path>/[\w/.\-]+): no such file or directory",
         r"standard_init_linux\.go:\d+: exec user process caused"],
        "Either the image was built for ARM (Apple Silicon) and is running on an x86 server, or the entrypoint script has Windows CRLF line endings.",
        ["Build for the server's arch: docker build --platform linux/amd64 .",
         "Convert the scripts to LF line endings (see .gitattributes patch)."],
        _patch_gitattributes, "docker"),
    Signature(
        "crlf_line_endings", "Windows line endings in shell script", "build", "high", 86,
        [r"/bin/(?:ba)?sh\^M", r"\$'\\r': command not found", r"\r: command not found",
         r"bad interpreter: No such file or directory", r"syntax error: unexpected end of file"],
        "A shell script was committed with Windows CRLF endings. Linux reads the stray \\r as part of the command.",
        ["Add a .gitattributes forcing LF for *.sh and Dockerfile, then renormalize.",
         "In VS Code: click 'CRLF' in the status bar and switch it to 'LF'."],
        _patch_gitattributes),
    Signature(
        "permission_denied_exec", "Script not executable", "build", "medium", 64,
        [r"(?:sh|bash): (?P<path>[./\w\-]+\.sh): Permission denied",
         r"permission denied: (?P<path>[./\w\-]+\.sh)", r"EACCES: permission denied"],
        "'{path}' doesn't have the executable bit, which Windows checkouts often lose.",
        ["Run it via `sh {path}` in the start command, or record +x in git."],
        _patch_exec_permission),

    # ---------- git
    Signature(
        "git_large_file", "File too large for GitHub", "git", "high", 71,
        [r"GH001: Large files detected", r"exceeds GitHub's file size limit of 100(?:\.00)? MB",
         r"this exceeds GitHub's file size limit"],
        "A model weight or dataset (>100 MB) is in your commits, so GitHub rejects the push and the host never gets the code.",
        ["Track weights with Git LFS, or host them elsewhere and download at startup.",
         "If it's already committed: `git rm --cached <file>` and rewrite the commit before pushing."],
        _patch_large_file),
]

SIGNATURE_INDEX = {s.id: s for s in SIGNATURES}
