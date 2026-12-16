"""각 AI 도구의 사용량 한도(5시간/주간)를 로컬 데이터와 공식 클라이언트 엔드포인트에서 수집한다.

모든 시각은 epoch 초(float), 잔여량은 0~100(%)으로 정규화한다.
결과 형식:
{
  "name": str, "plan": str|None, "ok": bool, "note": str|None, "fetched_at": float,
  "windows": [{"label": str, "remaining": float|None, "resets_at": float|None, "missing": bool}]
}
"""
import ctypes
import datetime as dt
import glob
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request

import claude_desktop

HOME = os.path.expanduser("~")
APPDATA = os.environ.get("APPDATA", os.path.join(HOME, "AppData", "Roaming"))
CACHE_DIR = os.path.join(HOME, ".ai-token-widget")
CACHE_FILE = os.path.join(CACHE_DIR, "cache.json")
TIMEOUT = 10


# ---------------------------------------------------------------- helpers

_ssl = {}   # 매 요청마다 인증서 묶음을 다시 읽지 않도록 컨텍스트를 재사용


def _ctx(insecure):
    if insecure not in _ssl:
        _ssl[insecure] = ssl._create_unverified_context() if insecure else ssl.create_default_context()
    return _ssl[insecure]


def _http_json(url, headers, data=None, insecure=False):
    req = urllib.request.Request(url, headers=headers, data=data)
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_ctx(insecure)) as r:
        return json.loads(r.read().decode("utf-8"))


def _iso_to_epoch(s):
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _window(label, remaining=None, resets_at=None, missing=False):
    if remaining is not None:
        remaining = max(0.0, min(100.0, float(remaining)))
    return {"label": label, "remaining": remaining, "resets_at": resets_at, "missing": missing}


def _result(name, windows, plan=None, ok=True, note=None):
    return {"name": name, "plan": plan, "ok": ok, "note": note,
            "fetched_at": time.time(), "windows": windows}


def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(cache):
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CACHE_FILE)


# ---------------------------------------------------------------- Claude Code

CLAUDE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CLAUDE_TOKEN_URLS = ("https://platform.claude.com/v1/oauth/token",
                     "https://console.anthropic.com/v1/oauth/token")


def _claude_refresh(path):
    """만료된 access token 을 refresh token 으로 갱신하고 credentials 파일에 되써 넣는다.

    데스크톱 앱은 이 파일이 아닌 자체 인증을 쓰므로, 파일 토큰은 CLI 를 쓰지 않으면
    만료된 채로 남는다. Claude Code CLI 와 같은 방식으로 갱신하고 다른 필드는 보존한다.
    """
    with open(path, encoding="utf-8") as f:
        creds = json.load(f)
    oauth = creds["claudeAiOauth"]
    body = json.dumps({"grant_type": "refresh_token", "refresh_token": oauth["refreshToken"],
                       "client_id": CLAUDE_CLIENT_ID}).encode()
    last = None
    for url in CLAUDE_TOKEN_URLS:
        try:
            tok = _http_json(url, {"Content-Type": "application/json", "User-Agent": "ai-token-widget"}, body)
            break
        except Exception as e:
            last = e
    else:
        raise PermissionError(f"토큰 갱신 실패 ({last}) · 터미널에서 claude 실행 후 /login")
    # 갱신 사이에 다른 프로세스(CLI)가 파일을 바꿨다면 그쪽 값을 존중한다
    with open(path, encoding="utf-8") as f:
        latest = json.load(f)
    if latest["claudeAiOauth"].get("refreshToken") != oauth["refreshToken"]:
        return latest["claudeAiOauth"]
    oauth["accessToken"] = tok["access_token"]
    if tok.get("refresh_token"):
        oauth["refreshToken"] = tok["refresh_token"]
    oauth["expiresAt"] = int((time.time() + tok.get("expires_in", 3600)) * 1000)
    if tok.get("scope"):
        oauth["scopes"] = tok["scope"].split()
    tmp = path + ".widget-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(latest | {"claudeAiOauth": oauth}, f)
    os.replace(tmp, path)
    return oauth


CLAUDE_LOGIN_HINT = "Claude 로그인 정보 없음 · Claude Desktop에서 로그인하거나 Claude Code에서 /login 하세요"


def _expiry(ms_or_s):
    """expiresAt 을 epoch 초로. 밀리초/초 어느 쪽이든 받고, 0·없음이면 None(알 수 없음)."""
    v = ms_or_s or 0
    if v <= 0:
        return None
    return v / 1000 if v > 1e11 else v


def _claude_usage(token):
    return _http_json("https://api.anthropic.com/api/oauth/usage", {
        "Authorization": "Bearer " + token,
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "ai-token-widget",
    })


def _fetch_claude_api():
    """Use Claude Code credentials, falling back to the read-only desktop cache.

    최근 Claude 업데이트 후 로그아웃·재설치 등으로 credentials 파일의 토큰이 빈 값으로 남는 경우가 있다.
    그때는 갱신을 시도하지 않고(빈 토큰으로 갱신하면 400 만 돌아온다) 데스크톱 캐시로 넘어간다.
    """
    config_dir = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude"))
    path = os.path.join(config_dir, ".credentials.json")
    candidates, cli_error = [], None
    try:
        with open(path, encoding="utf-8") as f:
            oauth = json.load(f).get("claudeAiOauth")
        if isinstance(oauth, dict) and (oauth.get("accessToken") or oauth.get("refreshToken")):
            exp = _expiry(oauth.get("expiresAt"))
            if oauth.get("refreshToken") and (not oauth.get("accessToken") or (exp is not None and exp < time.time() + 60)):
                oauth = _claude_refresh(path)
            candidates.append((oauth, None))
    except (OSError, ValueError, KeyError) as e:
        cli_error = e
    desktop_error = None
    try:
        candidates.extend((o, "Claude Desktop 로그인 기준") for o in claude_desktop.read_oauth(HOME))
    except (OSError, ValueError) as e:
        desktop_error = e
    if not candidates:
        if desktop_error:
            raise desktop_error
        if isinstance(cli_error, PermissionError):   # 토큰 갱신 실패
            raise cli_error
        if cli_error and not isinstance(cli_error, FileNotFoundError):
            raise PermissionError("Claude Code 로그인 정보를 읽지 못했습니다 · 다시 로그인하세요") from cli_error
        raise PermissionError(CLAUDE_LOGIN_HINT)
    seen = set()
    last_error = None
    for oauth, note in candidates:
        token = oauth["accessToken"]
        if token in seen:
            continue
        seen.add(token)
        try:
            data = _claude_usage(token)
            break
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise PermissionError("Claude 사용량 조회 요청 제한(429) · 잠시 후 새로고침하세요") from e
            if e.code not in (401, 403):
                raise
            last_error = e
        if note is None and last_error.code == 401 and oauth.get("refreshToken"):
            try:   # 만료 시각이 틀린 경우: 한 번 갱신 후 재시도
                oauth = _claude_refresh(path)
                data = _claude_usage(oauth["accessToken"])
                break
            except OSError as e:
                last_error = e
    else:
        raise PermissionError("Claude 로그인 만료 또는 사용량 조회 권한 없음 · Claude 앱에서 다시 로그인하세요") from last_error
    plan = _claude_plan(token) or (oauth.get("subscriptionType") or "").capitalize() or None
    windows = []
    for key, label in (("five_hour", "5시간"), ("seven_day", "주간")):
        w = data.get(key)
        if w:
            windows.append(_window(label, 100 - (w.get("utilization") or 0), _iso_to_epoch(w.get("resets_at"))))
        else:
            windows.append(_window(label, missing=True))
    for key, label in (("seven_day_opus", "주간 Opus"), ("seven_day_sonnet", "주간 Sonnet")):
        w = data.get(key)
        if w and w.get("utilization") is not None:
            windows.append(_window(label, 100 - w["utilization"], _iso_to_epoch(w.get("resets_at"))))
    return _result("Claude Code", windows, plan, note=note)


_claude_plan_cache = {}


def _claude_plan(token):
    """프로필 API 의 요금제(예: Max 5x). 토큰 캐시의 subscriptionType 은 오래된 값이 남아 있을 수 있다."""
    hit = _claude_plan_cache.get("v")
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    try:
        p = _http_json("https://api.anthropic.com/api/oauth/profile", {
            "Authorization": "Bearer " + token, "anthropic-beta": "oauth-2025-04-20", "User-Agent": "ai-token-widget"})
    except Exception:
        return hit[1] if hit else None
    org = p.get("organization") or {}
    tier = org.get("rate_limit_tier") or ""
    kind = (org.get("organization_type") or "").replace("claude_", "").capitalize() or None
    m = re.search(r"_(\d+x)$", tier)
    plan = f"{kind} {m.group(1)}" if kind and m else kind
    _claude_plan_cache["v"] = (time.time(), plan)
    return plan


def fetch_claude():
    try:
        return _fetch_claude_api()
    except Exception as e:
        hist = claude_desktop.read_history(HOME)
        if not hist or time.time() - hist[0] > 12 * 3600:
            raise
        t, fh, sd = hist
        res = _result("Claude Code", [_window("5시간", 100 - (fh or 0)), _window("주간", 100 - (sd or 0))],
                      note=f"Desktop 기록 기준 ({time.strftime('%H:%M', time.localtime(t))}) · {e}")
        res["fetched_at"] = t
        return res


# ---------------------------------------------------------------- Codex

def _codex_windows(win_list):
    """[(window_seconds, used_percent, resets_at)] -> 5시간/주간 행."""
    five = week = None
    for secs, used, reset in win_list:
        if secs is None:
            continue
        if secs <= 6 * 3600:
            five = (used, reset)
        else:
            week = (used, reset)
    out = []
    for label, w in (("5시간", five), ("주간", week)):
        out.append(_window(label, 100 - w[0], w[1]) if w else _window(label, missing=True))
    return out


def fetch_codex():
    with open(os.path.join(HOME, ".codex", "auth.json"), encoding="utf-8") as f:
        tokens = json.load(f)["tokens"]
    try:
        data = _http_json("https://chatgpt.com/backend-api/wham/usage", {
            "Authorization": "Bearer " + tokens["access_token"],
            "ChatGPT-Account-Id": tokens.get("account_id", ""),
            "User-Agent": "codex_cli_rs",
            "Accept": "application/json",
        })
        rl = data.get("rate_limit") or {}
        wins = []
        for k in ("primary_window", "secondary_window"):
            w = rl.get(k)
            if w:
                wins.append((w.get("limit_window_seconds"), w.get("used_percent") or 0, w.get("reset_at")))
        plan = (data.get("plan_type") or "").capitalize() or None
        return _result("Codex", _codex_windows(wins), plan)
    except Exception as e:
        res = _codex_from_logs()
        if res:
            res["note"] = "세션 로그 기준"
            return res
        raise e


def _codex_from_logs():
    """API 실패 시 가장 최근 세션 로그의 rate_limits 이벤트를 사용."""
    files = glob.glob(os.path.join(HOME, ".codex", "sessions", "**", "*.jsonl"), recursive=True)
    for path in sorted(files, key=os.path.getmtime, reverse=True)[:5]:
        last = None
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"rate_limits"' in line:
                    last = line
        if not last:
            continue
        m = json.loads(last)
        rl = _find_key(m, "rate_limits")
        if not rl:
            continue
        wins = []
        for k in ("primary", "secondary"):
            w = rl.get(k)
            if w:
                wins.append(((w.get("window_minutes") or 0) * 60, w.get("used_percent") or 0, w.get("resets_at")))
        res = _result("Codex", _codex_windows(wins), (rl.get("plan_type") or "").capitalize() or None)
        res["fetched_at"] = os.path.getmtime(path)
        return res
    return None


def _find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


# ---------------------------------------------------------------- Antigravity

def _family(model_name):
    """'Gemini 3.8 Flash (High)' -> 'Gemini Flash', 'Claude Opus 5.5 (Low)' -> 'Claude Opus'."""
    base = model_name.split(" (")[0]
    words = [w for w in base.split() if not re.fullmatch(r"[\d.]+", w)]
    return " ".join(words) or base


def _group_models(models, fetched_at):
    """models: [(name, remaining_fraction, reset_epoch)] -> 쿼터가 같은 모델끼리 묶은 행."""
    groups = {}
    for name, frac, reset in models:
        groups.setdefault((round(frac, 4), reset), []).append(_family(name))
    rows = []
    for (frac, reset), fams in groups.items():
        uniq = list(dict.fromkeys(fams))
        # 'Gemini Flash', 'Gemini Pro' -> 'Gemini Flash·Pro'
        merged = {}
        for f in uniq:
            head, _, tail = f.partition(" ")
            merged.setdefault(head, []).append(tail)
        label = " / ".join(h + (" " + "·".join(t for t in tails if t) if any(tails) else "")
                           for h, tails in merged.items())
        # 모델마다 쿼터가 하나뿐이라, 리셋까지 남은 시간으로 5시간/주간 창을 구분한다
        left = (reset or 0) - fetched_at
        period = "주간" if left > 6 * 3600 else "5시간" if left > 0 else None
        w = _window(f"{period} · {label}" if period else label, frac * 100, reset)
        w["period"] = period
        if reset and reset < time.time():
            w["remaining"], w["estimated"] = 100.0, True  # 리셋 시각이 지났으면 회복된 것으로 간주
        rows.append(w)
    rows.sort(key=lambda w: (w["period"] != "5시간", w["label"]))
    return rows


LOCALAPPDATA = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
AG_NAMES = ("Antigravity IDE", "Antigravity")
CLOUDCODE = "https://cloudcode-pa.googleapis.com/v1internal:"
_ag = {}   # 메모리에만 두는 access token · 만료 · 프로젝트 · 요금제 (파일에 저장하지 않음)


def _ag_state_path():
    paths = [os.path.join(APPDATA, d, "User", "globalStorage", "state.vscdb") for d in AG_NAMES]
    paths = [p for p in paths if os.path.exists(p)]
    if not paths:
        raise FileNotFoundError("Antigravity 데이터 없음 · Antigravity 에 한 번 로그인하세요")
    return max(paths, key=os.path.getmtime)


def _ag_state_value(key):
    import base64, sqlite3
    con = sqlite3.connect(f"file:{_ag_state_path()}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM ItemTable WHERE key=?", (key,)).fetchone()
    finally:
        con.close()
    if not row:
        raise FileNotFoundError(f"Antigravity 상태 없음 ({key.rsplit('.', 1)[-1]})")
    return base64.b64decode(row[0])


def _ag_stored_token():
    """Antigravity 가 저장한 Google OAuth 토큰 (access, refresh, 만료 epoch)."""
    import base64
    for _, entry in _pb(_ag_state_value("antigravityUnifiedStateSync.oauthToken")):
        e = _pb(entry)
        if _pb_get(e, 1) != b"oauthTokenInfoSentinelKey":
            continue
        f = _pb(base64.b64decode(_pb_get(_pb(_pb_get(e, 2)), 1)))
        exp = _pb_get(f, 4)
        return (_pb_get(f, 1, b"").decode(), _pb_get(f, 3, b"").decode(),
                _pb_get(_pb(exp), 1, 0) if exp else 0)
    raise PermissionError("Antigravity 로그인 정보 없음 · Antigravity 에서 로그인하세요")


def _ag_client():
    """설치된 Antigravity 앱 코드에서 OAuth 클라이언트 정보를 읽는다 (저장소에 비밀값을 넣지 않기 위해)."""
    if "client" in _ag:
        return _ag["client"]
    pat = re.compile(r'oauthClient\.js"\(\)\{"use strict";\w+="([^"]+\.apps\.googleusercontent\.com)",\w+="([^"]+)"')
    for d in AG_NAMES:
        js = os.path.join(LOCALAPPDATA, "Programs", d, "resources", "app", "out", "main.js")
        try:
            with open(js, encoding="utf-8", errors="ignore") as f:
                m = pat.search(f.read())
        except OSError:
            continue
        if m:
            _ag["client"] = m.groups()
            return _ag["client"]
    raise FileNotFoundError("Antigravity 앱 설치 정보를 찾지 못함")


def _ag_access(force=False):
    now = time.time()
    if not force and _ag.get("access") and _ag.get("exp", 0) > now + 60:
        return _ag["access"]
    access, refresh, exp = _ag_stored_token()
    if not force and access and exp > now + 60:          # Antigravity 가 막 갱신한 토큰
        _ag.update(access=access, exp=exp)
        return access
    if not refresh:
        raise PermissionError("Antigravity 로그인 만료 · Antigravity 에서 다시 로그인하세요")
    import urllib.parse
    cid, secret = _ag_client()
    tok = _http_json("https://oauth2.googleapis.com/token",
                     {"Content-Type": "application/x-www-form-urlencoded"},
                     urllib.parse.urlencode({"client_id": cid, "client_secret": secret, "refresh_token": refresh,
                                             "grant_type": "refresh_token"}).encode())
    _ag.update(access=tok["access_token"], exp=now + tok.get("expires_in", 3600))
    return _ag["access"]


def _ag_post(method, body):
    for attempt in (0, 1):
        headers = {"Authorization": "Bearer " + _ag_access(force=attempt == 1),
                   "Content-Type": "application/json", "User-Agent": "antigravity"}
        try:
            return _http_json(CLOUDCODE + method, headers, json.dumps(body).encode())
        except urllib.error.HTTPError as e:
            if e.code != 401 or attempt:
                raise


def _ag_group_name(display):
    if "Gemini" in display:
        return "Gemini"
    if "Claude" in display or "GPT" in display:
        return "Claude·GPT"
    return display.replace(" models", "").replace(" Models", "")


def _antigravity_api():
    """Google Cloud Code 의 쿼터 요약(Antigravity 설정 화면과 같은 값)을 직접 조회한다.
    Antigravity 가 꺼져 있어도 1초 안팎이면 끝난다."""
    if "project" not in _ag:
        la = _ag_post("loadCodeAssist", {"metadata": {"ideType": "ANTIGRAVITY"}})
        _ag["project"] = la.get("cloudaicompanionProject") or ""
        _ag["plan"] = (la.get("paidTier") or {}).get("name") or (la.get("currentTier") or {}).get("name")
    data = _ag_post("retrieveUserQuotaSummary", {"project": _ag["project"]})
    rows = []
    for g in data.get("groups") or []:
        name = _ag_group_name(g.get("displayName") or "?")
        for b in g.get("buckets") or []:
            period = "5시간" if b.get("window") == "5h" else "주간"
            w = _window(f"{period} · {name}", (b.get("remainingFraction") or 0) * 100, _iso_to_epoch(b.get("resetTime")))
            w["period"] = period
            rows.append(w)
    if not rows:
        raise RuntimeError("쿼터 정보 없음")
    rows.sort(key=lambda w: (w["period"] != "5시간", w["label"]))
    return rows, _ag.get("plan")


def fetch_antigravity():
    """1) Cloud Code API 직접 조회 → 2) 실행 중인 언어 서버 → 3) 앱이 저장한 마지막 값."""
    try:
        rows, plan = _antigravity_api()
        return _result("Antigravity", rows, plan)
    except Exception as api_err:
        err = api_err
    try:
        models, plan = _antigravity_live()
        return _result("Antigravity", _group_models(models, time.time()), plan, note="언어 서버 기준")
    except Exception:
        pass
    models, plan, mtime = _antigravity_cached()
    res = _result("Antigravity", _group_models(models, mtime), plan,
                  note=f"앱이 마지막으로 저장한 값 · 직접 조회 실패 ({err})")
    res["fetched_at"] = mtime
    return res


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong), ("th32ProcessID", ctypes.c_ulong),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_ulong),
                ("cntThreads", ctypes.c_ulong), ("th32ParentProcessID", ctypes.c_ulong),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_ulong),
                ("szExeFile", ctypes.c_wchar * 260)]


def _pids(prefix):
    """이름이 prefix 로 시작하는 프로세스 PID 목록. (외부 프로세스를 띄우지 않는 Toolhelp 스냅샷)"""
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        return []
    out, e = [], _PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(e)
    try:
        ok = k32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(e))
        while ok:
            if e.szExeFile.lower().startswith(prefix.lower()):
                out.append(e.th32ProcessID)
            ok = k32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(e))
    finally:
        k32.CloseHandle(ctypes.c_void_p(snap))
    return out


_ls_info = {}   # pid -> (csrf, [ports]) : 언어 서버당 한 번만 조회


class _USTR(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]


def _cmdline(pid):
    """다른 프로세스의 명령줄 (NtQueryInformationProcess / ProcessCommandLineInformation, Win8.1+)."""
    k32, nt = ctypes.windll.kernel32, ctypes.windll.ntdll
    k32.OpenProcess.restype = ctypes.c_void_p
    nt.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                             ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = ctypes.c_ulong(0)
        nt.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_string_buffer(size.value)
        if nt.NtQueryInformationProcess(h, 60, buf, size, ctypes.byref(size)) != 0:
            return ""
        us = _USTR.from_buffer(buf)
        return ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


def _listen_ports():
    """{pid: [포트]} — 루프백/전체 주소에서 LISTEN 중인 TCP 포트 (GetExtendedTcpTable)."""
    ip = ctypes.windll.iphlpapi
    size = ctypes.c_ulong(0)
    ip.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 3, 0)   # AF_INET, OWNER_PID_LISTENER
    buf = ctypes.create_string_buffer(size.value + 1024)
    size.value = len(buf)
    if ip.GetExtendedTcpTable(buf, ctypes.byref(size), False, 2, 3, 0) != 0:
        return {}
    n = ctypes.c_ulong.from_buffer(buf).value
    rows = (ctypes.c_ulong * (n * 6)).from_buffer(buf, 4)   # state, laddr, lport, raddr, rport, pid
    out = {}
    for i in range(n):
        addr, port, pid = rows[i * 6 + 1], rows[i * 6 + 2], rows[i * 6 + 5]
        if addr in (0x0100007F, 0):                          # 127.0.0.1, 0.0.0.0
            out.setdefault(pid, []).append(str(((port & 0xFF) << 8) | ((port >> 8) & 0xFF)))
    return out


def _ls_endpoints(pids):
    """새로 보이는 language_server 의 csrf 토큰과 포트를 한 번만 조회해 캐시한다.
    (외부 프로세스 없이 Win32 API 만 사용 — 예전 PowerShell·netstat 호출 대체)"""
    for pid in list(_ls_info):
        if pid not in pids:
            del _ls_info[pid]
    new = [p for p in pids if p not in _ls_info]
    if new:
        listening = _listen_ports()
        for pid in new:
            m = re.search(r"--csrf_token[= ](\S+)", _cmdline(pid))
            ports = listening.get(pid)
            if m and ports:   # 포트가 아직 안 열렸으면 캐시하지 않고 다음에 다시 본다
                _ls_info[pid] = (m.group(1), ports)
    return [_ls_info[p] for p in pids if p in _ls_info]


def _antigravity_live():
    """실행 중인 language_server 에 GetUserStatus 를 요청한다."""
    pids = _pids("language_server")
    if not pids:
        raise RuntimeError("Antigravity 미실행")
    for csrf, ports in _ls_endpoints(pids):
        for port in ports:
            try:
                data = _http_json(
                    f"https://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/GetUserStatus",
                    {"Content-Type": "application/json", "Connect-Protocol-Version": "1",
                     "X-Codeium-Csrf-Token": csrf},
                    data=json.dumps({"metadata": {"ideName": "antigravity", "extensionName": "antigravity",
                                                  "locale": "en"}}).encode(),
                    insecure=True)
            except Exception:
                continue
            us = data.get("userStatus") or {}
            cfgs = (us.get("cascadeModelConfigData") or {}).get("clientModelConfigs") or []
            models = []
            for c in cfgs:
                q = c.get("quotaInfo")
                if q is None:
                    continue
                models.append((c.get("label", "?"), float(q.get("remainingFraction") or 0),
                               _iso_to_epoch(q.get("resetTime"))))
            if models:
                plan = (us.get("userTier") or {}).get("name") \
                    or ((us.get("planStatus") or {}).get("planInfo") or {}).get("planName")
                return models, plan
    raise RuntimeError("language_server 응답 없음")


# 최소한의 protobuf 디코더 (state.vscdb 캐시용)
import struct as _struct


def _varint(b, i):
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        s += 7
        if x < 0x80:
            return r, i


def _pb(b):
    i, out = 0, []
    while i < len(b):
        k, i = _varint(b, i)
        f, t = k >> 3, k & 7
        if t == 0:
            v, i = _varint(b, i)
        elif t == 1:
            v = _struct.unpack("<d", b[i:i + 8])[0]
            i += 8
        elif t == 5:
            v = _struct.unpack("<f", b[i:i + 4])[0]
            i += 4
        elif t == 2:
            n, i = _varint(b, i)
            v = b[i:i + n]
            i += n
        else:
            raise ValueError("unsupported wire type")
        out.append((f, v))
    return out


def _pb_get(fields, num, default=None):
    for f, v in fields:
        if f == num:
            return v
    return default


def _antigravity_cached():
    """Antigravity 가 마지막으로 저장한 userStatus(state.vscdb)를 읽는다."""
    import base64, sqlite3   # 드물게 쓰는 경로라 필요할 때만 불러온다
    candidates = [os.path.join(APPDATA, d, "User", "globalStorage", "state.vscdb")
                  for d in ("Antigravity IDE", "Antigravity")]
    candidates = [c for c in candidates if os.path.exists(c)]
    if not candidates:
        raise FileNotFoundError("Antigravity 데이터 없음")
    path = max(candidates, key=os.path.getmtime)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM ItemTable WHERE key='antigravityUnifiedStateSync.userStatus'").fetchone()
    finally:
        con.close()
    if not row:
        raise FileNotFoundError("Antigravity 사용자 상태 없음")
    outer = _pb(base64.b64decode(row[0]))
    entry = _pb(_pb_get(outer, 1))
    status = base64.b64decode(_pb_get(_pb(_pb_get(entry, 2)), 1))
    top = _pb(status)
    models = []
    for f, v in _pb(_pb_get(top, 33, b"")):
        if f != 1:
            continue
        m = _pb(v)
        q = _pb_get(m, 15)
        if q is None:
            continue
        q = _pb(q)
        reset = _pb_get(q, 2)
        models.append((_pb_get(m, 1, b"?").decode(), float(_pb_get(q, 1, 0.0)),
                       _pb_get(_pb(reset), 1) if reset else None))
    plan_info = _pb_get(top, 36)
    plan = _pb_get(_pb(plan_info), 2, b"").decode() if plan_info else None
    return models, plan or None, os.path.getmtime(path)


# ---------------------------------------------------------------- entry

SOURCES = [("Antigravity", fetch_antigravity), ("Claude Code", fetch_claude), ("Codex", fetch_codex)]


def collect_one(name, fn, cache):
    try:
        res = fn()
        cache[name] = res
        return res
    except Exception as e:
        msg = str(e) or e.__class__.__name__
        old = cache.get(name)
        if old:
            stale = dict(old, ok=False, note=msg + " · 이전 값 표시")
            return stale
        res = _result(name, [], ok=False, note=msg)
        res["fetched_at"] = None
        return res


def collect_all(only=None):
    cache = load_cache()
    out = {}
    for name, fn in SOURCES:
        if only and name not in only:
            out[name] = cache.get(name)
            continue
        out[name] = collect_one(name, fn, cache)
    save_cache(cache)
    return [out[n] for n, _ in SOURCES]


if __name__ == "__main__":
    print(json.dumps(collect_all(), ensure_ascii=False, indent=1))
