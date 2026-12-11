"""Realistic failing logs for the demo and the tests."""

SAMPLES = [
    {
        "id": "render-opencv",
        "label": "Render · FastAPI + OpenCV crash",
        "log": """==> Cloning from https://github.com/team-void/aegis-vision
==> Checking out commit 3f2a91c in branch main
==> Using Python version 3.11.9 (default)
==> Running build command 'pip install -r requirements.txt'...
Collecting fastapi==0.115.0
Collecting opencv-python==4.10.0.84
Collecting ultralytics==8.3.2
Successfully installed fastapi-0.115.0 opencv-python-4.10.0.84 ultralytics-8.3.2 uvicorn-0.30.6
==> Build successful 🎉
==> Deploying...
==> Running 'python main.py'
Traceback (most recent call last):
  File "/opt/render/project/src/main.py", line 3, in <module>
    import cv2
  File "/opt/render/project/src/.venv/lib/python3.11/site-packages/cv2/__init__.py", line 181, in <module>
    bootstrap()
ImportError: libGL.so.1: cannot open shared object file: No such file or directory
==> Exited with status 1
==> Common ways to troubleshoot your deploy: https://render.com/docs/troubleshooting-deploys
""",
    },
    {
        "id": "vercel-module-case",
        "label": "Vercel · Vite import case mismatch",
        "log": """Running build in Washington, D.C., USA (East) – iad1
Cloning github.com/team-void/briefready (Branch: main, Commit: 9d1c4e0)
Cloning completed: 412.881ms
Running "vercel build"
Vercel CLI 39.1.1
Installing dependencies...
added 214 packages in 9s
Running "npm run build"
> briefready@0.1.0 build
> vite build
vite v5.4.8 building for production...
transforming...
✓ 38 modules transformed.
x Build failed in 1.21s
error during build:
[vite]: Rollup failed to resolve import "./components/ReviewCard" from "/vercel/path0/src/App.jsx".
Could not resolve './components/ReviewCard' from src/App.jsx
Error: Command "npm run build" exited with 1
""",
    },
    {
        "id": "render-env",
        "label": "Render · missing API key at boot",
        "log": """==> Deploying...
==> Running 'uvicorn app.main:app --host 0.0.0.0 --port $PORT'
INFO:     Started server process [52]
INFO:     Waiting for application startup.
ERROR:    Traceback (most recent call last):
  File "/opt/render/project/src/app/llm.py", line 8, in <module>
    client = Groq(api_key=os.environ["GROQ_API_KEY"])
  File "<frozen os>", line 714, in __getitem__
KeyError: 'GROQ_API_KEY'
ERROR:    Application startup failed. Exiting.
==> Exited with status 3
==> No open ports detected, continuing to scan...
""",
    },
    {
        "id": "docker-crlf",
        "label": "Docker · entrypoint written on Windows",
        "log": """#8 [5/6] COPY entrypoint.sh /entrypoint.sh
#8 DONE 0.1s
#9 [6/6] RUN chmod +x /entrypoint.sh
#9 DONE 0.3s
#10 exporting to image
#10 DONE 2.4s
$ docker run -p 8080:8080 smartshield-api
/usr/bin/env: 'bash\\r': No such file or directory
exec /entrypoint.sh: no such file or directory
/entrypoint.sh: line 2: $'\\r': command not found
""",
    },
    {
        "id": "vercel-size",
        "label": "Vercel · Python ML function too big",
        "log": """Running build in Washington, D.C., USA (East) – iad1
Installing required dependencies from requirements.txt...
Collecting torch==2.4.1
Collecting ultralytics==8.3.2
Successfully installed torch-2.4.1 torchvision-0.19.1 ultralytics-8.3.2 numpy-2.1.1
Build Completed in /vercel/output [2m]
Deploying outputs...
Error: A Serverless Function has exceeded the unzipped maximum size of 250 MB. : https://vercel.link/serverless-function-size
""",
    },
    {
        "id": "node-postgres",
        "label": "Railway · Express can't reach Postgres",
        "log": """[nixpacks] setup | nodejs_20, npm-9_x
[nixpacks] install | npm ci
added 188 packages, and audited 189 packages in 6s
[nixpacks] start | node server.js
Server listening on http://localhost:3000
Error: connect ECONNREFUSED 127.0.0.1:5432
    at TCPConnectWrap.afterConnect [as oncomplete] (node:net:1607:16) {
  errno: -111,
  code: 'ECONNREFUSED',
  syscall: 'connect',
  address: '127.0.0.1',
  port: 5432
}
Node.js v20.18.0
""",
    },
]
