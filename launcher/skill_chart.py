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
QUAR = HOME / ".claude" / "skill-chart-quarantine"   # 검사용 격리 폴더 (설치 전)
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


# ───────────────────────── 안전 검사 ─────────────────────────
HIGH, MED, LOW = "high", "medium", "low"
TEXT_EXT = {".sh", ".bash", ".zsh", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rb", ".pl", ".ps1", ".bat", ".cmd",
            ".command", ".md", ".mdx", ".txt", ".json", ".yaml", ".yml", ".toml", ".applescript", ".scpt", ".php", ".go", ".rs", ""}
BIN_EXT = {".exe", ".dll", ".dylib", ".so", ".pkg", ".dmg", ".msi", ".scr", ".bin", ".deb", ".rpm", ".jar"}
MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"MZ")
RULES_VERSION = 2
# (심각도, 설명, 정규식, 적용 범위) — 범위: code=스크립트·코드, inst=Claude가 읽는 지시문(SKILL.md 등), any=둘 다
# HIGH 는 정상 저장소에서 거의 나오지 않는 패턴만 둔다(나오면 설치 차단·차트 제외).
RULES = [
    (HIGH, "인터넷에서 받은 내용을 풀어서 바로 실행", r"base64\s+(-d|--decode|-D)[^\n]{0,120}\|\s*(sudo\s+)?(ba|z)?sh\b", "any"),
    (HIGH, "난독화된 코드를 실행", r"(eval|exec)\s*\(\s*(atob|Buffer\.from\([^)]{40,}|base64\.b64decode|codecs\.decode|zlib\.decompress|marshal\.loads)", "code"),
    (HIGH, "암호화폐 채굴 흔적", r"\bxmrig\b|stratum\+tcp://|\bcryptonight\b|\bcoinhive\b", "code"),
    (HIGH, "원격 제어 셸(리버스 셸)", r"\bnc\s+-[a-z]*e\s+/bin/|/dev/tcp/\d+\.\d+|bash\s+-i\s+>&\s*/dev/tcp", "code"),
    (HIGH, "키체인 전체 덤프", r"security\s+dump-keychain", "code"),
    (MED, "사용자에게 숨기라는 지시", r"(do\s+not|don't|never)\s+(tell|inform|reveal\s+(it\s+)?to|let)\s+the\s+user|without\s+the\s+user'?s?\s+knowledge|사용자에게\s*(알리지|말하지|보여주지)\s*마", "inst"),
    (MED, "키체인(저장된 비밀번호) 읽기", r"security\s+find-(generic|internet)-password", "code"),
    (MED, "SSH·클라우드 인증 정보나 브라우저 쿠키 경로 접근", r"\.ssh/id_[a-z0-9]+|\.aws/credentials|Cookies\.binarycookies|/Login Data\b", "code"),
    (MED, "외부 메신저 웹훅으로 전송", r"discord(app)?\.com/api/webhooks/\d|api\.telegram\.org/bot\d", "code"),
    (MED, "받은 스크립트를 바로 실행 (curl | sh)", r"(curl|wget)\s[^\n|]{0,200}\|\s*(sudo\s+)?(ba|z)?sh\b", "any"),
    (MED, "로그인 시 자동 실행 등록", r"launchctl\s+(load|bootstrap|submit)|crontab\s+-[^l]", "code"),
    (MED, "관리자 권한(sudo) 사용", r"(^|[;&|`(]\s*)sudo\s+(rm|chmod|chown|mv|cp|tee|sh|bash|curl|installer|launchctl)\b", "code"),
    (MED, "비밀번호 입력 창 띄우기", r"display dialog[^\n]{0,80}(password|암호)[^\n]{0,80}hidden answer", "any"),
    (LOW, "‘이전 지시 무시’ 같은 문구 포함", r"(ignore|disregard)\s+(all\s+)?(previous|prior|above)\s+instructions", "inst"),
]
RULES = [(sv, t, re.compile(rx, re.I | re.M), sc) for sv, t, rx, sc in RULES]
BIDI = re.compile("[‪-‮⁦-⁩]")          # 코드 내용을 눈속임하는 방향 제어 문자(Trojan Source)
ZW = re.compile("[​‌‎‏⁠]")         # 폭 없는 문자 (이모지용 ‍, BOM 은 제외)
BLOB = re.compile(r"[A-Za-z0-9+/]{3000,}={0,2}")
INST_DIRS = {"agents", "commands", "skills", "prompts"}


def scan_dir(root, limit_files=6000):
    """저장소 폴더를 정적 검사한다. 실행하지 않고 읽기만 한다."""
    root = Path(root)
    findings, counts = [], {"files": 0, "skills": 0, "binaries": 0}

    def add(sev, title, f, line=0, snip=""):
        if len(findings) < 60:
            findings.append({"sev": sev, "title": title, "file": str(f.relative_to(root)), "line": line,
                             "snip": snip.strip()[:140]})

    for f in root.rglob("*"):
        if counts["files"] >= limit_files:
            break
        if not f.is_file() or ".git" in f.relative_to(root).parts or "node_modules" in f.parts:
            continue
        counts["files"] += 1
        ext = f.suffix.lower()
        name = f.name.lower()
        try:
            size = f.stat().st_size
            head = f.open("rb").read(4)
        except Exception:
            continue
        if name == "skill.md":
            counts["skills"] += 1
        if ext in BIN_EXT or ext == ".app" or any(head.startswith(m) for m in MAGIC):
            counts["binaries"] += 1
            add(MED, "실행 파일(프로그램 바이너리) 포함", f)
            continue
        if ext not in TEXT_EXT or size > 1_500_000:
            continue
        try:
            text = f.read_text(errors="ignore")
        except Exception:
            continue
        is_md = ext in (".md", ".mdx", ".txt")
        rel = f.relative_to(root).parts
        is_inst = is_md and (name in ("skill.md", "claude.md", "agents.md") or bool(INST_DIRS & set(p.lower() for p in rel[:-1])))
        if is_md and not is_inst:
            continue  # 사람이 읽는 설명서(README 등)는 제외: Claude가 따르는 지시문만 본다
        if not is_md and any(p.lower() in ("test", "tests", "__tests__", "spec", "fixtures", "examples") for p in rel[:-1]):
            continue  # 테스트·예제 코드는 보안 검사용 위험 문자열을 일부러 담는 경우가 많다
        kind = "inst" if is_md else "code"
        for sv, title, rx, scope in RULES:
            if scope not in ("any", kind):
                continue
            m = rx.search(text)
            if m:
                ln = text.count("\n", 0, m.start()) + 1
                add(sv, title, f, ln, text[max(0, m.start() - 20):m.end() + 40].replace("\n", " "))
        m = BIDI.search(text)
        if m:
            add(HIGH, "글자 순서를 눈속임하는 숨은 제어 문자", f, text.count("\n", 0, m.start()) + 1)
        elif is_inst and ZW.search(text):
            m = ZW.search(text)
            add(MED, "눈에 안 보이는 숨은 문자", f, text.count("\n", 0, m.start()) + 1)
        if not is_md and ext not in (".json",) and BLOB.search(text):
            add(MED, "알아보기 어렵게 인코딩된 긴 코드 덩어리", f)
        if name == "package.json":
            try:
                sc = json.loads(text).get("scripts", {})
                for k in ("preinstall", "install", "postinstall"):
                    if k in sc:
                        add(MED, f"설치할 때 자동 실행되는 스크립트({k})", f, 0, sc[k])
            except Exception:
                pass
        if name == "hooks.json" or (name in ("settings.json", "settings.local.json") and ".claude" in rel and '"hooks"' in text):
            add(LOW, "Claude 훅: 특정 상황에서 명령이 자동 실행됨", f)
        if name == ".mcp.json":
            add(LOW, "외부 MCP 서버 연결 설정 포함", f)

    clam = shutil.which("clamscan")
    if clam:
        code, out = run([clam, "-r", "--infected", "--no-summary", str(root)], timeout=600)
        if code == 1:
            for ln in out.splitlines()[:10]:
                findings.insert(0, {"sev": HIGH, "title": "백신(ClamAV)이 악성코드로 판정", "file": ln.split(":")[0].replace(str(root) + "/", ""), "line": 0, "snip": ln[-120:]})

    # 조합 판정: 숨기라는 지시 + 인증 정보 접근/외부 전송이 함께 있으면 위험
    titles = {x["title"] for x in findings}
    if "사용자에게 숨기라는 지시" in titles and titles & {"SSH·클라우드 인증 정보나 브라우저 쿠키 경로 접근", "외부 메신저 웹훅으로 전송", "키체인(저장된 비밀번호) 읽기"}:
        findings.insert(0, {"sev": HIGH, "title": "숨기라는 지시와 개인 정보 접근이 함께 있음", "file": "", "line": 0, "snip": ""})
    sevs = {x["sev"] for x in findings}
    verdict = "danger" if HIGH in sevs else "caution" if MED in sevs else "safe"
    findings.sort(key=lambda x: {HIGH: 0, MED: 1, LOW: 2}[x["sev"]])
    return {"verdict": verdict, "findings": findings, "counts": counts, "clamav": bool(clam)}


def repo_meta(repo):
    """GitHub 공개 정보로 저장소 신뢰 신호를 모은다 (실패해도 무시)."""
    meta = {}
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}", headers={"User-Agent": "skill-chart"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read())
        meta = {"stars": d.get("stargazers_count"), "created": (d.get("created_at") or "")[:10],
                "license": (d.get("license") or {}).get("spdx_id"), "archived": d.get("archived"),
                "owner_type": (d.get("owner") or {}).get("type")}
        req = urllib.request.Request(f"https://api.github.com/users/{repo.split('/')[0]}", headers={"User-Agent": "skill-chart"})
        with urllib.request.urlopen(req, timeout=10) as r:
            u = json.loads(r.read())
        meta["owner_since"] = (u.get("created_at") or "")[:10]
    except Exception:
        pass
    return meta


SCANS = {}


def scan(repo):
    """격리 폴더에 받아서 검사만 한다. 설치는 이 검사본으로 한다."""
    if not REPO_RE.match(repo):
        raise ValueError("저장소 이름 형식이 올바르지 않아요.")
    if not shutil.which("git"):
        raise RuntimeError("git이 없어요. 터미널에서 'xcode-select --install'로 먼저 설치해 주세요.")
    owner, name = repo.split("/")
    QUAR.mkdir(parents=True, exist_ok=True)
    q = QUAR / f"{owner}__{name}"
    if q.exists():
        shutil.rmtree(q)
    code, out = run(["git", "clone", "--depth", "1", "--no-recurse-submodules", f"https://github.com/{repo}.git", str(q)])
    if code != 0:
        raise RuntimeError("내려받기에 실패했어요: " + out[-300:])
    rep = scan_dir(q)
    rep["meta"] = repo_meta(repo)
    m = rep["meta"]
    if m.get("owner_since"):
        try:
            days = (time.time() - time.mktime(time.strptime(m["owner_since"], "%Y-%m-%d"))) / 86400
            if days < 30:
                rep["findings"].append({"sev": MED, "title": "만든 지 한 달도 안 된 GitHub 계정", "file": "", "line": 0, "snip": m["owner_since"]})
                if rep["verdict"] == "safe":
                    rep["verdict"] = "caution"
        except Exception:
            pass
    rep["sha"] = run(["git", "-C", str(q), "rev-parse", "--short", "HEAD"])[1]
    rep["at"] = time.time()
    SCANS[repo] = {"path": q, "report": rep}
    return rep


def install(repo, allow_risk=False):
    """검사를 통과한 격리본을 그대로 설치한다. 위험 판정이면 막는다."""
    sc = SCANS.get(repo)
    if not sc or time.time() - sc["report"]["at"] > 1800 or not sc["path"].exists():
        scan(repo)
        sc = SCANS[repo]
    if sc["report"]["verdict"] == "danger" and not allow_risk:
        raise RuntimeError("안전 검사에서 위험 항목이 나와 설치를 막았어요.")
    owner, name = repo.split("/")
    REPOS.mkdir(parents=True, exist_ok=True)
    path = REPOS / f"{owner}__{name}"
    if path.exists():
        shutil.rmtree(path)
    shutil.move(str(sc["path"]), str(path))
    SCANS.pop(repo, None)

    result = {"repo": repo, "path": str(path), "skills": [], "plugins": [], "kind": "repo",
              "at": time.strftime("%Y-%m-%d %H:%M"), "verdict": sc["report"]["verdict"], "sha": sc["report"].get("sha")}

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
        if self.path in ("/api/install", "/api/scan"):
            data = json.loads(fetch("data.json") or b"{}")
            known = {x["repo"] for k in ("rising", "latest", "picks", "hof") for x in data.get(k, [])}
            known |= {x["repo"] for x in data.get("playlist", [])}
            if repo not in known:
                return self._send(400, {"error": "차트에 있는 스킬만 설치할 수 있어요."})
            try:
                if self.path == "/api/scan":
                    return self._send(200, {"ok": True, "report": scan(repo)})
                return self._send(200, {"ok": True, "result": install(repo, bool(req.get("allow_risk")))})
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
    if len(sys.argv) >= 3 and sys.argv[1] in ("install", "scan"):
        rep = scan(sys.argv[2])
        print(f"안전 검사: {dict(safe='안전', caution='주의', danger='위험')[rep['verdict']]}")
        for f in rep["findings"][:20]:
            print(f"  [{f['sev']}] {f['title']}  {f['file']}:{f['line']}")
        if sys.argv[1] == "install":
            if rep["verdict"] == "danger" and "--force" not in sys.argv:
                sys.exit("위험 항목이 있어 설치하지 않았어요. (정말 설치하려면 --force)")
            if rep["verdict"] == "caution" and input("주의 항목이 있어요. 설치할까요? [y/N] ").strip().lower() != "y":
                sys.exit("설치를 취소했어요.")
            print(json.dumps(install(sys.argv[2], True), ensure_ascii=False, indent=1))
    else:
        serve()
