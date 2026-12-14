#!/usr/bin/env python3
"""나의 스킬 차트 — 맥용 설치 도우미.

더블클릭(스킬 차트.command)하면 이 컴퓨터에서만 접속되는 작은 서버(127.0.0.1)를 띄우고
브라우저로 차트를 엽니다. 차트의 '설치' 버튼을 누르면 이 서버가 스킬을 받아
~/.claude/skills 에 연결합니다. 2시간 동안 쓰지 않으면 저절로 꺼집니다.

명령줄로도 쓸 수 있습니다:
  python3 skill_chart.py            # 서버 실행 + 브라우저 열기
  python3 skill_chart.py install owner/repo
"""
import json, os, re, secrets, shutil, subprocess, sys, threading, time, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8787
RAW = "https://raw.githubusercontent.com/Cerulean-Lemon/skill-chart/main/"
HOME = Path.home()
BASE = Path(__file__).resolve().parent
CACHE = BASE / "cache"
REPOS = HOME / ".claude" / "skill-chart-repos"     # 받은 저장소 원본
SKILLS = HOME / ".claude" / "skills"               # Claude Code가 읽는 사용자 스킬 폴더
AGENTS = HOME / ".agents" / "skills"               # 있으면 다른 에이전트용으로도 연결
INSTALLED = BASE / "installed.json"
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
IDLE_LIMIT = 2 * 60 * 60
TOKEN = secrets.token_urlsafe(24)
last_used = time.time()
lock = threading.Lock()


def load_installed():
    try:
        return json.loads(INSTALLED.read_text())
    except Exception:
        return {}


def save_installed(d):
    INSTALLED.write_text(json.dumps(d, ensure_ascii=False, indent=1))


def fetch(name):
    """GitHub 최신본을 받고, 실패하면 마지막으로 받아 둔 사본을 쓴다."""
    CACHE.mkdir(exist_ok=True)
    try:
        with urllib.request.urlopen(RAW + name + f"?t={int(time.time())}", timeout=10) as r:
            body = r.read()
        (CACHE / name).write_bytes(body)
        return body
    except Exception:
        p = CACHE / name
        return p.read_bytes() if p.exists() else None


def run(cmd, cwd=None, timeout=300):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()[-1500:]


def link(src, dest_dir, name, owner):
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    if dest.is_symlink() and dest.resolve() == src.resolve():
        return dest
    if dest.exists() or dest.is_symlink():
        dest = dest_dir / f"{name}-{owner}"
        if dest.exists() or dest.is_symlink():
            return None
    dest.symlink_to(src, target_is_directory=True)
    return dest


def install(repo):
    if not REPO_RE.match(repo):
        raise ValueError("저장소 이름 형식이 올바르지 않아요.")
    owner, name = repo.split("/")
    if not shutil.which("git"):
        raise RuntimeError("git이 없어요. 터미널에서 'xcode-select --install'로 먼저 설치해 주세요.")
    REPOS.mkdir(parents=True, exist_ok=True)
    path = REPOS / f"{owner}__{name}"
    if (path / ".git").exists():
        code, out = run(["git", "-C", str(path), "fetch", "--depth", "1", "origin"])
        if code == 0:
            code, out = run(["git", "-C", str(path), "reset", "--hard", "FETCH_HEAD"])
    else:
        code, out = run(["git", "clone", "--depth", "1", f"https://github.com/{repo}.git", str(path)])
    if code != 0:
        raise RuntimeError("내려받기에 실패했어요: " + out[-300:])

    result = {"repo": repo, "path": str(path), "skills": [], "plugins": [], "kind": "repo",
              "at": time.strftime("%Y-%m-%d %H:%M")}

    # 1) Claude 플러그인 마켓플레이스 형식이면 claude CLI로 설치
    mp = path / ".claude-plugin" / "marketplace.json"
    claude = shutil.which("claude") or next((p for p in [HOME / ".claude/local/claude", HOME / ".local/bin/claude"] if Path(p).exists()), None)
    if mp.exists() and claude:
        try:
            meta = json.loads(mp.read_text())
            mname = meta.get("name") or name
            code, out = run([str(claude), "plugin", "marketplace", "add", str(path)], timeout=120)
            for pl in meta.get("plugins", [])[:20]:
                pn = pl.get("name")
                if pn and run([str(claude), "plugin", "install", f"{pn}@{mname}"], timeout=180)[0] == 0:
                    result["plugins"].append(pn)
        except Exception:
            pass

    # 2) SKILL.md 가 있는 폴더를 사용자 스킬 폴더에 연결
    found = []
    for p in path.rglob("SKILL.md"):
        rel = p.relative_to(path)
        if len(rel.parts) > 5 or any(x.startswith(".") and x != ".claude" for x in rel.parts[:-1]) or "node_modules" in rel.parts:
            continue
        found.append(p.parent)
    for d in found[:80]:
        nm = name if d == path else d.name
        dest = link(d, SKILLS, nm, owner)
        if dest:
            result["skills"].append(dest.name)
            if AGENTS.parent.exists():
                link(d, AGENTS, dest.name, owner)
    if result["plugins"]:
        result["kind"] = "plugin"
    elif result["skills"]:
        result["kind"] = "skill"

    with lock:
        d = load_installed()
        d[repo] = result
        save_installed(d)
    return result


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global last_used
        last_used = time.time()
        if not self._ok_host():
            return self._send(403, {"error": "forbidden"})
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            html = fetch("index.html")
            if html is None:
                return self._send(503, "차트를 받아오지 못했어요. 인터넷 연결을 확인해 주세요.".encode(), "text/plain; charset=utf-8")
            html = html.replace(b"</head>", f'<meta name="sc-helper" content="{TOKEN}"></head>'.encode(), 1)
            return self._send(200, html, "text/html; charset=utf-8")
        if p == "/data.json":
            body = fetch("data.json")
            return self._send(200 if body else 503, body or b"{}")
        if p == "/api/ping":
            if self.headers.get("X-SC-Token") != TOKEN:
                return self._send(403, {"error": "token"})
            return self._send(200, {"ok": True, "installed": load_installed()})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        global last_used
        last_used = time.time()
        if not self._ok_host() or self.headers.get("X-SC-Token") != TOKEN:
            return self._send(403, {"error": "forbidden"})
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "bad request"})
        repo = str(req.get("repo", ""))
        if self.path == "/api/install":
            data = json.loads(fetch("data.json") or b"{}")
            known = {x["repo"] for k in ("rising", "latest", "picks", "hof") for x in data.get(k, [])}
            known |= {x["repo"] for x in data.get("playlist", [])}
            if repo not in known:
                return self._send(400, {"error": "차트에 있는 스킬만 설치할 수 있어요."})
            try:
                return self._send(200, {"ok": True, "result": install(repo)})
            except Exception as e:
                return self._send(500, {"ok": False, "error": str(e)})
        if self.path == "/api/reveal":
            d = load_installed().get(repo)
            if d:
                subprocess.Popen(["open", d["path"]])
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not installed"})
        self._send(404, {"error": "not found"})


def idle_watch(srv):
    while True:
        time.sleep(60)
        if time.time() - last_used > IDLE_LIMIT:
            srv.shutdown()
            return


def serve():
    url = f"http://127.0.0.1:{PORT}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        webbrowser.open(url)   # 이미 켜져 있으면 열기만 한다
        return
    threading.Thread(target=idle_watch, args=(srv,), daemon=True).start()
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "install":
        r = install(sys.argv[2])
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        serve()
