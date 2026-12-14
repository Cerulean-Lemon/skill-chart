#!/usr/bin/env python3
"""스킬 차트 데이터 갱신.

GitHub 검색 API(gh CLI)로 보유 스킬의 최신 별 수, 급상승/신곡/명예의 전당 목록을 모아
data.json 을 만든다. 순위 변동은 history.json 의 어제 순위와 비교한다.
한국어 한 줄 요약은 ko_cache.json 에서 가져오고, 없는 항목은 missing_ko.json 에 적는다.

사용: python3 refresh.py
"""
import json, re, shutil, subprocess, sys, tempfile, time, datetime as dt
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "launcher"))
from skill_chart import scan_dir, RULES_VERSION  # 맥 설치 도우미와 같은 검사 규칙을 쓴다

MAX_SCAN_KB = 1_500_000  # 이보다 큰 저장소는 검사하지 못하므로 차트에서 뺀다
KST = dt.timezone(dt.timedelta(hours=9))
TOPICS = ["claude-skills", "agent-skills", "claude-code", "claude-code-plugin", "agent-skill", "claude-skill"]

# 용도별 카테고리: (id, 이름, 언제 쓰나, 키워드)
CATS = [
    ("shorts", "숏폼·클립", "롱폼을 쇼츠/릴스로 쪼개거나 세로 영상을 만들 때",
     ["shorts", "reels", "tiktok", "clip", "vertical", "highlight"]),
    ("video", "영상 제작·편집", "영상을 만들거나 편집·렌더링할 때",
     ["video", "remotion", "motion", "animation", "ffmpeg", "render", "editing", "youtube", "film", "explainer", "live2d", "parallax"]),
    ("audio", "음성·자막", "대본 추출, 자막, TTS, 음악이 필요할 때",
     ["whisper", "speech", "transcri", "subtitle", "caption", "tts", "voice", "audio", "music", "podcast"]),
    ("design", "디자인·이미지", "썸네일, 카드뉴스, 슬라이드, UI 디자인을 만들 때",
     ["design", "image", "icon", "slide", "ppt", "figma", "ui", "thumbnail", "carousel", "infographic", "sprite", "3d", "art", "illustration", "banana", "photo"]),
    ("social", "SNS 업로드·운영", "여러 채널에 예약 발행하거나 계정을 운영할 때",
     ["social", "instagram", "postiz", "schedul", "twitter", "linkedin", "threads", "publish", "xiaohongshu"]),
    ("marketing", "마케팅·카피", "후킹 문구, 캡션, SEO, 광고 전략을 짤 때",
     ["marketing", "seo", "copywrit", "growth", "ads", "content", "brand", "cro", "newsletter"]),
    ("research", "리서치·트렌드", "주제 발굴, 트렌드 조사, 자료 수집을 할 때",
     ["research", "trend", "search", "scrap", "crawl", "reddit", "news", "web", "academic", "paper", "data"]),
    ("agent", "에이전트·자동화", "여러 역할을 나누거나 반복 업무를 자동으로 돌릴 때",
     ["agent", "automation", "workflow", "employee", "orchestr", "multi-agent", "routine", "memory", "mcp"]),
    ("dev", "개발·코딩", "코드 작성, 리뷰, 테스트, 앱 제작을 할 때",
     ["code", "coding", "dev", "test", "rust", "python", "refactor", "migration", "cli", "game", "app", "web", "frontend", "debug"]),
]
CAT_META = {c[0]: {"name": c[1], "when": c[2]} for c in CATS}
CAT_META["docs"] = {"name": "문서·업무", "when": "문서·표·보고서를 만들거나 업무를 정리할 때"}
CAT_META["etc"] = {"name": "기타", "when": "그 밖의 유용한 도구"}


def desktop_owned():
    """Claude 데스크톱(계정)에 설치된 플러그인·스킬 목록."""
    f = HERE / "owned_claude.json"
    if not f.exists():
        return []
    return [{**o, "catName": CAT_META[o["cat"]]["name"]} for o in json.loads(f.read_text())]
CONTENT_CATS = {"shorts", "video", "audio", "design", "social", "marketing", "research"}


def gh(path, **params):
    args = ["gh", "api", "-X", "GET", path]
    for k, v in params.items():
        args += ["-f", f"{k}={v}"]
    for attempt in range(3):
        r = subprocess.run(args, capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        sys.stderr.write(f"gh 실패 {path} {params}: {r.stderr[:200]}\n")
        time.sleep(20)
    return None


def search(q, n=50):
    d = gh("search/repositories", q=q, sort="stars", order="desc", per_page=str(n))
    time.sleep(2.5)  # 검색 API 분당 30회 제한
    return (d or {}).get("items", [])


def categorize(it):
    text = " ".join([it.get("name") or "", it.get("description") or "", " ".join(it.get("topics") or [])]).lower()
    toks = re.findall(r"[a-z0-9]+", text)
    best, score = "etc", 0
    for cid, _, _, kws in CATS:
        s = sum(1 for k in kws if any(t.startswith(k.replace("-", "")) for t in toks))
        if s > score:
            best, score = cid, s
    return best


def slim(it, today):
    created = dt.date.fromisoformat(it["created_at"][:10])
    age = max((today - created).days, 1)
    return {
        "repo": it["full_name"],
        "url": it["html_url"],
        "desc": (it.get("description") or "")[:220],
        "stars": it["stargazers_count"],
        "created": it["created_at"][:10],
        "pushed": (it.get("pushed_at") or "")[:10],
        "lang": it.get("language") or "",
        "topics": (it.get("topics") or [])[:6],
        "age": age,
        "velocity": round(it["stargazers_count"] / age, 1),
        "cat": categorize(it),
        "size": it.get("size", 0),
    }


def load_scan_cache():
    p = HERE / "scan_cache.json"
    return json.loads(p.read_text()) if p.exists() else {}


def safety(x, cache):
    """저장소를 받아 정적 검사한다. 같은 커밋 시점이면 캐시를 쓴다."""
    key = x["repo"]
    c = cache.get(key)
    if c and c.get("pushed") == x.get("pushed") and c.get("v") == RULES_VERSION:
        return c
    if x.get("size", 0) > MAX_SCAN_KB:
        c = {"pushed": x.get("pushed"), "verdict": "unchecked", "risk": ["용량이 커서 검사하지 못함"]}
    else:
        tmp = Path(tempfile.mkdtemp(prefix="sc_"))
        try:
            r = subprocess.run(["git", "clone", "--depth", "1", "--no-recurse-submodules", "-q",
                                f"https://github.com/{key}.git", str(tmp / "r")], capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                c = {"pushed": x.get("pushed"), "verdict": "unchecked", "risk": ["내려받지 못함"]}
            else:
                rep = scan_dir(tmp / "r")
                c = {"pushed": x.get("pushed"), "verdict": rep["verdict"],
                     "risk": list(dict.fromkeys(f["title"] for f in rep["findings"] if f["sev"] != "low"))[:4],
                     "skills": rep["counts"]["skills"], "binaries": rep["counts"]["binaries"]}
        except Exception as e:
            c = {"pushed": x.get("pushed"), "verdict": "unchecked", "risk": [f"검사 오류: {e.__class__.__name__}"]}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    c["v"] = RULES_VERSION
    cache[key] = c
    return c


def keep_safe(cands, n, cache, blocked):
    """위험하거나 검사하지 못한 저장소는 빼고 n개를 채운다."""
    out = []
    for x in cands:
        if len(out) >= n:
            break
        c = safety(x, cache)
        if c["verdict"] in ("danger", "unchecked"):
            blocked[x["repo"]] = c
            continue
        x["safety"] = c["verdict"]
        x["risk"] = c.get("risk", [])
        out.append(x)
    return out


def main():
    now = dt.datetime.now(KST)
    today = now.date()
    owned = json.loads((HERE / "owned.json").read_text())
    owned_names = {o["repo"].lower() for o in owned}
    ko = {}
    if (HERE / "ko_cache.json").exists():
        ko = json.loads((HERE / "ko_cache.json").read_text())
    hist = {}
    if (HERE / "history.json").exists():
        hist = json.loads((HERE / "history.json").read_text())

    # 1) 보유 스킬 최신 정보
    playlist = []
    q = " ".join(f"repo:{o['repo']}" for o in owned)
    info = {it["full_name"].lower(): it for it in search(q, 50)}
    for o in owned:
        d = info.get(o["repo"].lower(), {})
        playlist.append({**o, "url": d.get("html_url", f"https://github.com/{o['repo']}"),
                         "stars": d.get("stargazers_count"), "pushed": (d.get("pushed_at") or "")[:10],
                         "catName": CAT_META[o["cat"]]["name"]})

    pool = {}

    def add(items):
        for it in items:
            if it.get("fork") or it.get("archived"):
                continue
            if it["full_name"].lower() in owned_names or it["stargazers_count"] < 20:
                continue
            pool[it["full_name"]] = slim(it, today)

    d30 = (today - dt.timedelta(days=30)).isoformat()
    d7 = (today - dt.timedelta(days=7)).isoformat()
    for t in TOPICS:
        add(search(f"topic:{t} created:>{d30}", 50))
    add(search(f"claude skill in:name,description created:>{d30}", 50))
    for t in ["claude-skills", "agent-skills"]:
        add(search(f"topic:{t} created:>{d7}", 30))

    # 명예의 전당(기간 무관 누적 인기)
    hof_pool = {}
    for t in ["agent-skills", "claude-skills", "claude-code-plugin"]:
        for it in search(f"topic:{t}", 40):
            if it.get("fork") or it["full_name"].lower() in owned_names:
                continue
            hof_pool[it["full_name"]] = slim(it, today)

    items = list(pool.values())
    cache, blocked = load_scan_cache(), {}
    rising = keep_safe(sorted(items, key=lambda x: x["velocity"], reverse=True), 30, cache, blocked)
    latest = keep_safe(sorted([x for x in items if x["created"] > d7], key=lambda x: x["stars"], reverse=True), 20, cache, blocked)
    picks = keep_safe(sorted([x for x in items if x["cat"] in CONTENT_CATS], key=lambda x: x["velocity"], reverse=True), 15, cache, blocked)
    hof = keep_safe(sorted(hof_pool.values(), key=lambda x: x["stars"], reverse=True), 20, cache, blocked)
    (HERE / "scan_cache.json").write_text(json.dumps(cache, ensure_ascii=False, indent=0))
    print(f"안전 검사: 제외 {len(blocked)}개 " + ", ".join(f"{k}({v['verdict']})" for k, v in list(blocked.items())[:10]))

    # 같은 날 다시 실행해도 비교 기준은 전날 순위로 유지
    same_day = hist.get("date") == today.isoformat()
    prev = hist.get("prev_rank", {}) if same_day else hist.get("rising_rank", {})
    first_seen = hist.get("first_seen", {})
    for i, x in enumerate(rising, 1):
        x["rank"] = i
        p = prev.get(x["repo"])
        x["move"] = "new" if p is None else (p - i)
    for lst in (rising, latest, picks, hof):
        for x in lst:
            x["ko"] = ko.get(x["repo"], "")
            x["catName"] = CAT_META[x["cat"]]["name"]
            first_seen.setdefault(x["repo"], today.isoformat())

    by_cat = {}
    seen = set()
    for x in rising + latest + picks + hof:
        if x["repo"] in seen:
            continue
        seen.add(x["repo"])
        by_cat.setdefault(x["cat"], []).append(x["repo"])

    data = {
        "updated": now.strftime("%Y-%m-%d %H:%M"),
        "cats": CAT_META,
        "playlist": playlist,
        "desktop": desktop_owned(),
        "rising": rising,
        "latest": latest,
        "picks": picks,
        "hof": hof,
        "byCat": by_cat,
        "poolSize": len(items),
        "blocked": len(blocked),
    }
    (HERE / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=0))

    hist = {"date": today.isoformat(),
            "rising_rank": {x["repo"]: x["rank"] for x in rising},
            "prev_rank": prev,
            "first_seen": first_seen}
    (HERE / "history.json").write_text(json.dumps(hist, ensure_ascii=False, indent=1))

    missing = sorted({x["repo"]: x["desc"] for x in rising + latest + picks + hof if not x["ko"]}.items())
    (HERE / "missing_ko.json").write_text(json.dumps(dict(missing), ensure_ascii=False, indent=1))
    print(f"ok: 후보 {len(items)}개, 급상승 {len(rising)}, 신곡 {len(latest)}, 추천 {len(picks)}, 전당 {len(hof)}, 한국어 요약 필요 {len(missing)}")


def offline():
    """검색 없이 기존 data.json에 owned.json·ko_cache.json 변경만 반영한다."""
    data = json.loads((HERE / "data.json").read_text())
    owned = json.loads((HERE / "owned.json").read_text())
    ko = json.loads((HERE / "ko_cache.json").read_text()) if (HERE / "ko_cache.json").exists() else {}
    owned_names = {o["repo"].lower() for o in owned}
    old = {p["repo"].lower(): p for p in data.get("playlist", [])}
    data["playlist"] = [{**o, "url": old.get(o["repo"].lower(), {}).get("url", f"https://github.com/{o['repo']}"),
                         "stars": old.get(o["repo"].lower(), {}).get("stars"),
                         "pushed": old.get(o["repo"].lower(), {}).get("pushed", ""),
                         "catName": CAT_META[o["cat"]]["name"]} for o in owned]
    data["desktop"] = desktop_owned()
    data["cats"] = CAT_META
    missing = {}
    cache, blocked = load_scan_cache(), {}
    for k in ("rising", "latest", "picks", "hof"):
        data[k] = [x for x in data[k] if x["repo"].lower() not in owned_names]
        data[k] = keep_safe(data[k], len(data[k]), cache, blocked)
        for x in data[k]:
            x["ko"] = ko.get(x["repo"], x.get("ko", ""))
            if not x["ko"]:
                missing[x["repo"]] = x["desc"]
    for i, x in enumerate(data["rising"], 1):
        x["rank"] = i
    gone = {r.lower() for r in blocked} | owned_names
    data["byCat"] = {c: [r for r in v if r.lower() not in gone] for c, v in data["byCat"].items()}
    data["blocked"] = data.get("blocked", 0) + len(blocked)
    (HERE / "scan_cache.json").write_text(json.dumps(cache, ensure_ascii=False, indent=0))
    (HERE / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=0))
    (HERE / "missing_ko.json").write_text(json.dumps(dict(sorted(missing.items())), ensure_ascii=False, indent=1))
    print(f"offline ok: 한국어 요약 필요 {len(missing)}")


if __name__ == "__main__":
    offline() if "--offline" in sys.argv else main()
