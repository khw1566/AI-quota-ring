"""5시간 창 미리 돌리기 (자동 리셋 핑).

Claude Code · Codex 의 5시간 사용량 창은 첫 메시지를 보낸 순간부터 5시간 동안 돈다.
창이 쉬고 있을 때 "." 하나를 보내 두면, 실제로 작업을 시작할 즈음 이미 창이 돌고 있어
한도에 걸려도 리셋까지 덜 기다리게 된다.

보낼 시각은 위젯이 조회한 실제 5시간 리셋 시각으로 정한다:
- 5시간 창이 돌고 있으면 → 리셋 시각 + 1분
- 창이 안 돌고 있거나(리셋 시각 없음·지남) → 바로
- 조회 값이 없거나 오래됐으면 → 마지막으로 보낸 때 + 5시간 1분
"""
import glob
import os
import subprocess
import time

import collector

TARGETS = ("Claude Code", "Codex")
INTERVAL = 5 * 3600 + 60        # 조회 값이 없을 때의 주기
AFTER_RESET = 60                # 리셋 직후 바로 보내지 않고 1분 여유
MIN_GAP = 15 * 60               # 보낸 뒤 새 리셋 시각이 조회될 때까지 다시 보내지 않는 시간
RETRY = 10 * 60                 # 실패 시 재시도
RETRY_LOGIN = 30 * 60           # 로그인 만료 시 재시도
RETRY_LIMIT = 6 * 3600          # 한도 소진인데 리셋 시각을 모를 때 재시도
LIMIT_WORDS = ("usage limit", "hit your limit", "rate limit", "rate_limit", "Usage limit reached")
STALE = 30 * 60                 # 이보다 오래된 조회 값은 믿지 않는다
TIMEOUT = 5 * 60
WORKDIR = os.path.join(collector.CACHE_DIR, "ping-workdir")
LOG_FILE = os.path.join(collector.CACHE_DIR, "ping.log")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _exe(name):
    home, local = collector.HOME, collector.LOCALAPPDATA
    roaming = collector.APPDATA
    if name == "Claude Code":
        cands = [os.path.join(home, ".local", "bin", "claude.exe"), os.path.join(roaming, "npm", "claude.cmd")]
        stem = "claude"
    else:
        # Codex 앱은 업데이트마다 bin\<해시> 폴더가 바뀌므로 가장 최근 것을 고른다
        cands = sorted(glob.glob(os.path.join(local, "OpenAI", "Codex", "bin", "*", "codex.exe")),
                       key=os.path.getmtime, reverse=True)
        cands += [os.path.join(home, ".codex", ".sandbox-bin", "codex.exe"), os.path.join(roaming, "npm", "codex.cmd")]
        stem = "codex"
    for c in cands:
        if os.path.isfile(c):
            return c
    for d in os.environ.get("PATH", "").split(os.pathsep):
        for ext in (".exe", ".cmd"):
            p = os.path.join(d.strip(), stem + ext)
            if os.path.isfile(p):
                return p
    return None


def _args(name, exe, msg):
    if name == "Claude Code":   # 도구 없이, 세션 기록 없이 한 번만 응답
        return [exe, "-p", msg, "--tools", "", "--no-session-persistence"]
    # 읽기 전용 샌드박스, 세션 기록 없이, git 저장소 검사 생략
    return [exe, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", msg]


def _log(line):
    try:
        os.makedirs(collector.CACHE_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + line.rstrip() + "\n")
        if os.path.getsize(LOG_FILE) > 512 * 1024:
            with open(LOG_FILE, encoding="utf-8") as f:
                keep = f.readlines()[-1000:]
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(keep)
    except OSError:
        pass


def _env():
    """위젯이 켜진 뒤에 설정한 사용자 환경 변수(예: CLAUDE_CODE_OAUTH_TOKEN)도 반영한다."""
    env = dict(os.environ)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for var in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "OPENAI_API_KEY"):
                try:
                    env[var] = winreg.QueryValueEx(k, var)[0]
                except OSError:
                    pass
    except OSError:
        pass
    return env


def send(name, message="."):
    """CLI 로 메시지를 보낸다. (ok, 한 줄 요약, 실패 이유 ''|'login'|'limit'). 워커 스레드에서 호출."""
    exe = _exe(name)
    if not exe:
        return False, f"{name} CLI 를 찾지 못함", False
    os.makedirs(WORKDIR, exist_ok=True)
    try:
        p = subprocess.run(_args(name, exe, message), cwd=WORKDIR, capture_output=True, stdin=subprocess.DEVNULL,
                           env=_env(),
                           timeout=TIMEOUT, creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
        out = (p.stdout or "") + (p.stderr or "")
        code = p.returncode
    except subprocess.TimeoutExpired:
        out, code = "시간 초과(5분)", -1
    except OSError as e:
        out, code = str(e), -2
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    brief = (lines[-1] if lines else "")[:120]
    reason = ""
    if code != 0 and any(k in out for k in ("auth login", "setup-token", "codex login", "Not logged in")):
        reason = "login"
    elif code != 0 and any(k.lower() in out.lower() for k in LIMIT_WORDS):
        reason = "limit"
    _log(f"[{name}] {'성공' if code == 0 else f'실패({code})'} {brief}" + ("" if code == 0 else "\n" + out[-2000:]))
    if reason == "login":
        hint = "claude setup-token" if name == "Claude Code" else "codex login"
        return False, f"로그인 만료 · 터미널에서 {hint}", reason
    if reason == "limit":
        return False, "사용량 한도 소진 · 리셋 후 다시 보냄", reason
    return code == 0, brief, reason


class Pinger:
    """상태는 위젯 설정(cfg['ping'])에 저장한다: {이름: {on, last, result, retry_at}}."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.state = cfg.setdefault("ping", {})
        for n in TARGETS:
            self.state.setdefault(n, {"on": True, "last": 0, "result": "", "retry_at": 0})
        self.running = set()

    def enabled(self, name):
        return self.state[name]["on"]

    def set_enabled(self, name, on):
        self.state[name]["on"] = on
        if on:
            self.state[name]["retry_at"] = 0

    def due(self, name, src, now=None):
        """다음에 보낼 epoch 시각 (꺼져 있으면 None)."""
        st = self.state[name]
        if not st["on"]:
            return None
        now = now or time.time()
        if st.get("retry_at", 0) > now:
            return st["retry_at"]
        gap_end = (st.get("last") or 0) + MIN_GAP
        five = None
        if src and src.get("ok", True) and src.get("fetched_at") and now - src["fetched_at"] < STALE:
            five = next((w for w in src.get("windows") or [] if w["label"] == "5시간"), None)
        if five is not None:
            # 5시간이든 주간이든 다 쓴 창이 있으면 보내도 거절되므로 그 창의 리셋까지 기다린다
            spent = [w["resets_at"] for w in src.get("windows") or []
                     if not w.get("missing") and w.get("remaining") is not None and w["remaining"] < 0.5
                     and w.get("resets_at") and w["resets_at"] > now]
            if spent:
                return max(max(spent) + AFTER_RESET, gap_end)
        if five is not None and not (src.get("fetched_at", 0) < (st.get("last") or 0)):
            reset = five.get("resets_at")
            if reset and reset > now:
                return max(reset + AFTER_RESET, gap_end)
            return max(now, gap_end)          # 창이 쉬는 중
        return max((st.get("last") or 0) + INTERVAL, gap_end, now if not st.get("last") else 0)

    def mark(self, name, ok, brief, reason=""):
        st, now = self.state[name], time.time()
        if ok:
            st.update(last=now, result=f"{time.strftime('%m/%d %H:%M')} 성공", retry_at=0)
        else:
            wait = {"login": RETRY_LOGIN, "limit": RETRY_LIMIT}.get(reason or "", RETRY)
            if reason is True:                      # 예전 형식(로그인 만료 여부)
                wait = RETRY_LOGIN
            st.update(result=f"{time.strftime('%H:%M')} {brief[:60]}", retry_at=now + wait)
