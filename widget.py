"""AI 사용량 한도 + 시스템 사용량 작업표시줄 위젯.

작업표시줄 위에 도구별 주간 잔량(원형 그래프)과 리셋까지 남은 시간, CPU·RAM·GPU 사용량을 표시한다.
우클릭 → 표시 항목 에서 Antigravity · Claude Code · Codex · CPU · RAM · GPU 를 각각 켜고 끌 수 있다.
마우스를 0.7초 올려두면 상세 패널, 클릭하면 패널 고정, 드래그로 좌우 이동, 우클릭으로 메뉴.
바는 작업표시줄이 소유한 창으로 띄워서, 작업표시줄을 클릭해도 가려지거나 깜박이지 않는다.

- 배경 투명: 작업표시줄 색을 투명색(color key)으로 지정해 배경 상자 없이 원·글자만 보인다
- 전체화면 자동 숨김: 게임·영상 등 전체화면 앱이 바와 같은 모니터 앞에 있으면 숨긴다
- 뱃지 모드: 작은 원 하나(도구별 동심원)로 축소, 마우스를 올리면 같은 상세 패널
- 5시간 자동 리셋: Claude Code · Codex 의 5시간 창이 쉬고 있으면 "." 를 보내 창을 미리 돌린다 (pinger.py)
"""
import ctypes
import ctypes.wintypes
import collections
import json
import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont

import collector
import pinger
import sysmon
from tray_icon import TrayIcon

ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

CONFIG_FILE = os.path.join(collector.CACHE_DIR, "widget.json")
REFRESH_SEC = 120
TICK_MS = 20 * 1000
PANEL_W = 400          # 상세 패널 폭 (96dpi 기준)
CELL_W = 84            # 작업표시줄 칸 폭 (96dpi 기준)
HOVER_MS = 700         # 상세 패널이 뜨기까지 마우스를 올려둬야 하는 시간
TRAY_GAP = 6           # 알림 영역(트레이)과의 간격
SYS_MS = 2000          # CPU·RAM·GPU 갱신 주기
HIST = 24              # 작업표시줄 미니 그래프에 쓰는 샘플 수
BADGE_W = 40           # 뱃지 모드 폭 (96dpi 기준)
FS_MS = 1000           # 전체화면 감시 주기
PING_MS = 30 * 1000    # 자동 리셋 검사 주기

AI_ITEMS = [n for n, _ in collector.SOURCES]
SYS_ITEMS = ["CPU", "RAM", "GPU"]

C = {
    "bg": "#16171b", "card": "#1f2026", "line": "#2a2b33", "track": "#3a3b45",
    "text": "#ececf1", "sub": "#9a9ba7", "muted": "#5f606b",
    "good": "#3ecf8e", "warn": "#f5b544", "bad": "#f06464",
}
BRAND = {"Antigravity": "#4f8cff", "Claude Code": "#d97757", "Codex": "#a8a8b8"}
SHORT = {"Antigravity": "AG", "Claude Code": "Claude", "Codex": "Codex"}
FONT = "Malgun Gothic"


# ---------------------------------------------------------------- formatting

def usage_color(pct):
    """시스템 사용률 색: 높을수록 경고."""
    if pct is None:
        return C["muted"]
    return C["good"] if pct < 60 else C["warn"] if pct < 85 else C["bad"]


def temp_color(t):
    if t is None:
        return C["muted"]
    return C["good"] if t < 70 else C["warn"] if t < 85 else C["bad"]


def level_color(pct):
    if pct is None:
        return C["muted"]
    return C["good"] if pct >= 50 else C["warn"] if pct >= 20 else C["bad"]


def _dhm(secs):
    d, rem = divmod(int(secs), 86400)
    return d, rem // 3600, rem % 3600 // 60


def fmt_short(ts):
    """상세 패널용 남은 시간: '6일 3시간', '4시간 12분', '35분'."""
    if not ts:
        return "–"
    secs = ts - time.time()
    if secs <= 0:
        return "리셋됨"
    d, h, m = _dhm(secs)
    return f"{d}일 {h}시간" if d else f"{h}시간 {m}분" if h else f"{max(m, 1)}분"


def fmt_tiny(ts):
    """작업표시줄용 아주 짧은 남은 시간: '6d 3h', '4h 12m', '35m'."""
    if not ts:
        return "–"
    secs = ts - time.time()
    if secs <= 0:
        return "reset"   # 작업표시줄 글꼴(Segoe UI 소형)은 한글이 깨져 보여 영문으로
    d, h, m = _dhm(secs)
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{max(m, 1)}m"


def fmt_left(ts, estimated=False):
    if not ts:
        return ""
    if ts - time.time() <= 0:
        return "리셋됨 (추정)" if estimated else "리셋됨"
    lt = time.localtime(ts)
    same_day = lt.tm_yday == time.localtime().tm_yday
    when = time.strftime("%H:%M" if same_day else "%m/%d %H:%M", lt)
    return f"{fmt_short(ts)} 후 · {when}"


def fmt_ago(ts):
    s = time.time() - ts
    if s < 60:
        return "방금"
    if s < 3600:
        return f"{int(s // 60)}분 전"
    if s < 86400:
        return f"{int(s // 3600)}시간 전"
    return f"{int(s // 86400)}일 전"


def is_stale(src):
    """조회에 실패해 이전 값을 보여주는 중인지."""
    return bool(src) and not src.get("ok", True)


def antigravity_groups(src):
    """Antigravity 창을 (Gemini 묶음, Claude·GPT 묶음)으로 나눈다."""
    gem = other = None
    for w in (src or {}).get("windows", []):
        if w["missing"] or w["remaining"] is None:
            continue
        if "Gemini" in w["label"]:
            gem = w if gem is None or w["remaining"] < gem["remaining"] else gem
        elif "Claude" in w["label"] or "GPT" in w["label"]:
            other = w if other is None or w["remaining"] < other["remaining"] else other
    return gem, other


def weekly_window(src):
    """작업표시줄에 쓸 창: 주간 창 우선, 없으면 잔량이 가장 적은 창."""
    rows = [w for w in (src or {}).get("windows", []) if not w["missing"] and w["remaining"] is not None]
    weekly = [w for w in rows if w["label"].startswith("주간")]
    pool = weekly or rows
    return min(pool, key=lambda w: w["remaining"]) if pool else None


# ---------------------------------------------------------------- win32 helpers

class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


user32 = ctypes.windll.user32
GWLP_HWNDPARENT = -8
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x10
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]


def window_rect(hwnd):
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def taskbar_info():
    """(작업표시줄 hwnd, 작업표시줄 rect, 트레이 왼쪽 x) — 찾지 못하면 None."""
    tb = user32.FindWindowW("Shell_TrayWnd", None)
    if not tb:
        return None
    tray = user32.FindWindowExW(tb, 0, "TrayNotifyWnd", None)
    rect = window_rect(tb)
    return tb, rect, (window_rect(tray)[0] if tray else rect[2] - 330)


def cursor_pos():
    """실제 마우스 좌표. 바를 Win32 로 옮기므로 Tk 의 x_root 는 어긋날 수 있어 쓰지 않는다."""
    p = ctypes.wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def set_owner(hwnd, owner):
    fn = user32.SetWindowLongPtrW
    fn.argtypes, fn.restype = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
    return fn(hwnd, GWLP_HWNDPARENT, owner)


def round_corners(hwnd):
    """Win11 의 둥근 창 모서리 (DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND). Win10 에선 무시된다."""
    try:
        v = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 33, ctypes.byref(v), 4)
    except Exception:
        pass


def screen_pixel(x, y):
    hdc = ctypes.windll.user32.GetDC(0)
    c = ctypes.windll.gdi32.GetPixel(hdc, x, y)
    ctypes.windll.user32.ReleaseDC(0, hdc)
    if c < 0 or c == 0xFFFFFFFF:
        return None
    return f"#{c & 0xFF:02x}{(c >> 8) & 0xFF:02x}{(c >> 16) & 0xFF:02x}"


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]


user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.MonitorFromWindow.restype = ctypes.c_void_p
user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                 "XamlExplorerHostIslandWindow", "Windows.UI.Core.CoreWindow", "TopLevelWindowForOverflowXamlIsland"}


def monitor_of(hwnd):
    return user32.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST


def fullscreen_on(monitor):
    """monitor 에서 전체화면 앱(게임·영상·발표)이 앞에 있는지."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    cls = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, cls, 128)
    if cls.value in SHELL_CLASSES:
        return False
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == os.getpid():
        return False
    if monitor_of(hwnd) != monitor:
        return False
    try:   # 2 = 전체화면 앱(QUNS_BUSY), 3 = D3D 전용 전체화면, 4 = 발표 모드
        st = ctypes.c_int()
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st)) == 0 and st.value in (3, 4):
            return True
    except Exception:
        pass
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(mi)):
        return False
    l, t, r, b = window_rect(hwnd)
    m = mi.rcMonitor
    return l <= m.left and t <= m.top and r >= m.right and b >= m.bottom


# ---------------------------------------------------------------- app

class App:
    def __init__(self):
        try:  # 고해상도 화면에서 흐릿하지 않게
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        self.cfg = self._load_cfg()
        cache = collector.load_cache()
        self.data = {n: cache.get(n) for n in AI_ITEMS}
        self.show = {n: n in self.cfg.get("show", AI_ITEMS + SYS_ITEMS) for n in AI_ITEMS + SYS_ITEMS}
        self.sys = {}                                   # 이름 -> 최신 측정값
        self.hist = {n: collections.deque(maxlen=HIST) for n in ("CPU", "GPU")}
        self.cpu = self.gpu = None
        self.sys_job = None
        self.loading = False
        self.last_refresh = None
        self.timer = None
        self.tick_job = None
        self.paused = False
        self.minimized = False
        self.closing = False
        self.events = queue.Queue()
        self.tray = None
        self.pinned = False
        self.hide_job = None
        self.show_job = None
        self.hwnd = None          # 바 창 핸들
        self.badge = bool(self.cfg.get("badge", False))
        self.fs_hidden = False    # 전체화면 앱 때문에 숨긴 상태
        self._hovering = False    # 커서가 바 위에 있는지 (투명 배경이라 직접 확인)
        self.cputemp = None
        self.ping_job = None
        self.pinger = pinger.Pinger(self.cfg)
        self.owner_tb = None   # 바를 소유한 작업표시줄 hwnd
        self._dragged = False

        self.root = tk.Tk()
        self.root.title("AI Token Info")
        self.root.iconbitmap(os.path.join(ASSET_DIR, "app.ico"))
        self.root.protocol("WM_DELETE_WINDOW", self.minimize)
        self.s = self.root.winfo_fpixels("1i") / 96
        self.f_title = tkfont.Font(family=FONT, size=10, weight="bold")
        self.f_body = tkfont.Font(family=FONT, size=9)
        self.f_small = tkfont.Font(family=FONT, size=8)
        self.f_ring = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self.f_ring_small = tkfont.Font(family="Segoe UI", size=7, weight="bold")  # 이중 원 안쪽용
        self.f_bar_name = tkfont.Font(family="Segoe UI", size=8)
        self.f_bar_time = tkfont.Font(family="Segoe UI Semibold", size=9)

        self._build_bar()
        self._build_panel()
        self._build_menu()
        self.tray = TrayIcon(self.hwnd, os.path.join(ASSET_DIR, "app.ico"),
                             os.path.join(ASSET_DIR, "app-paused.ico"), self.events)
        self.root.after(100, self._poll_events)

        self.draw_bar()
        self.refresh()
        self._sys_tick()
        self.tick_job = self.root.after(TICK_MS, self._tick)
        self.root.after(3000, self._watch_taskbar)
        self.root.after(1500, self._watch_fullscreen)
        self.root.after(500, self._poll_hover)
        # 첫 조회 결과(실제 리셋 시각)가 들어온 뒤에 자동 리셋을 판단한다
        self.ping_job = self.root.after(45 * 1000, self._ping_tick)

    # ------------------------------------------------------------ config
    def _load_cfg(self):
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_cfg(self):
        os.makedirs(collector.CACHE_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)

    # ------------------------------------------------------------ taskbar bar
    def _build_bar(self):
        self.root.overrideredirect(True)
        self.bar_w = self._bar_width()
        self.cv = tk.Canvas(self.root, width=self.bar_w, highlightthickness=0, bd=0, cursor="hand2")
        self.cv.pack()
        self.root.update_idletasks()
        self.hwnd = int(self.root.wm_frame(), 16)
        self._place_bar()
        # 배경이 투명하면 빈 곳은 마우스가 작업표시줄로 통과하므로 Enter/Leave 대신 커서 위치를 직접 본다
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Button-3>", lambda e: self.menu.tk_popup(*cursor_pos()))
        self.cv.bind("<Double-Button-1>", lambda e: self.toggle_badge())

    def items(self):
        return [n for n in AI_ITEMS + SYS_ITEMS if self.show[n]]

    def _bar_width(self):
        if self.badge:
            return int(BADGE_W * self.s)
        return int(CELL_W * max(1, len(self.items())) * self.s)

    def _attach(self, tb):
        """작업표시줄을 바의 소유자(owner)로 지정한다.

        소유된 창은 항상 소유자 위에 그려지므로, 작업표시줄이 앞으로 나와도 같이 올라와
        가려졌다 다시 나타나는 깜박임이 없다. (Win11 은 자식 창으로 넣으면 XAML 레이어에 가려진다)
        """
        if self.owner_tb == tb:
            return
        set_owner(self.hwnd, tb)
        self.root.attributes("-topmost", True)
        self.owner_tb = tb

    def _target_x(self, info):
        """트레이 왼쪽에 붙인다. 사용자가 옮겼다면 트레이로부터의 거리를 유지한다."""
        tb, (tl, _, _, _), tray_left = info
        offset = self.cfg.get("tray_offset", TRAY_GAP)
        if not 0 <= offset <= tray_left - tl - self.bar_w:   # 비정상 값이면 기본 위치
            offset = TRAY_GAP
        return max(tl, tray_left - offset - self.bar_w)

    def _place_bar(self):
        info = taskbar_info()
        if info:
            tb, (tl, tt, _, tbm), _ = info
            x, tb_h = self._target_x(info), tbm - tt
        else:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            tb, tl, tb_h = None, 0, int(48 * self.s)
            tt, x = sh - tb_h, sw - self.bar_w - int(330 * self.s)
        self.bar_h = tb_h
        self.bar_x, self.bar_y = x, tt
        self.cv.config(width=self.bar_w, height=tb_h)
        if tb:
            self._attach(tb)
        else:
            self.root.attributes("-topmost", True)
        self._move()
        self._match_taskbar_color()

    def _move(self):
        # 소유자를 바꾼 뒤에는 Tk geometry 가 반영되지 않아 Win32 로 직접 옮긴다
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, self.bar_x, self.bar_y, self.bar_w, self.bar_h,
                            SWP_NOACTIVATE)

    def _watch_taskbar(self):
        """작업표시줄 재시작·트레이 폭 변화가 있을 때만 위치를 다시 잡는다."""
        info = taskbar_info()
        if info and not self._dragged and not self.minimized and not self.fs_hidden:
            tb, (_, tt, _, _), _ = info
            if tb != self.owner_tb or self._target_x(info) != self.bar_x or tt != self.bar_y:
                self._place_bar()
                self.draw_bar()
        self.root.after(3000, self._watch_taskbar)

    def _match_taskbar_color(self):
        """작업표시줄 색을 여러 지점에서 샘플링해 가장 흔한 색을 배경으로 쓴다 (아이콘 위를 피하려고)."""
        info = taskbar_info()
        tl, tr = (info[1][0], info[1][2]) if info else (0, self.root.winfo_screenwidth())
        y = self.bar_y + self.bar_h // 2
        xs = [tl + 3, tl + (tr - tl) // 8, tl + (tr - tl) // 5, max(0, self.bar_x - 3), self.bar_x - 40]
        samples = [c for c in (screen_pixel(x, y) for x in xs if tl <= x < tr) if c]
        self.bar_bg = max(set(samples), key=samples.count) if samples else "#202020"
        self.cv.config(bg=self.bar_bg)
        self.root.config(bg=self.bar_bg)
        # 배경 투명: 작업표시줄 색 픽셀을 투명하게 → 아크릴·투명 작업표시줄에서도 상자가 안 보인다.
        # 글자 가장자리는 이 색과 섞여 그려지므로 작업표시줄과 자연스럽게 이어진다.
        self._apply_transparency()

    def _apply_transparency(self):
        """마우스가 올라와 있는 동안에는 투명을 잠시 풀어 빈 곳에서도 클릭·드래그·우클릭이 바에 닿게 한다."""
        on = self.cfg.get("transparent", True) and not self._hovering
        self.root.attributes("-transparentcolor", self.bar_bg if on else "")
        r, g, b = (int(self.bar_bg[i:i + 2], 16) for i in (1, 3, 5))
        self.bar_light = (r * 299 + g * 587 + b * 114) / 1000 > 140   # 밝은 작업표시줄 테마

    def draw_bar(self, only_sys=False):
        """only_sys=True 면 2초마다 바뀌는 시스템 칸만 다시 그린다 (AI 칸은 그대로)."""
        cv, s = self.cv, self.s
        h = self.bar_h
        fg = "#1a1a1a" if self.bar_light else "#f2f2f2"
        sub = "#444444" if self.bar_light else "#c4c4c4"
        track = "#d0d0d0" if self.bar_light else "#4a4a4a"
        if self.badge:
            cv.delete("all")
            self._draw_badge(fg, sub, track)
            return
        cv.delete("sys" if only_sys else "all")
        d = min(h - 14 * s, 28 * s)                 # 원 지름
        width = max(2.5, 2.6 * s)
        cy = h / 2

        def ring(cx, dia, pct, wd, color=level_color, tag="ai"):
            box = (cx - dia / 2, cy - dia / 2, cx + dia / 2, cy + dia / 2)
            cv.create_oval(*box, outline=track, width=wd, tags=tag)
            if pct and pct >= 0.5:      # 각도가 너무 작으면 Tk 가 원 전체를 그린다
                extent = -359.9 if pct >= 99.95 else -360 * pct / 100
                cv.create_arc(*box, start=90, extent=extent, style="arc", outline=color(pct), width=wd,
                              tags=tag)

        cell = CELL_W * s
        for i, name in enumerate(self.items()):
            x0 = i * cell + 3 * s
            if name in SYS_ITEMS:
                self._draw_sys_cell(name, x0, d, width, cy, ring, fg, sub)
                continue
            if only_sys:
                continue
            src = self.data.get(name)
            stale = is_stale(src)       # 조회 실패 → 이전 값을 흐리게 + 경고 점
            col = (lambda p: track) if stale else level_color
            font = self.f_ring
            if name == "Antigravity":
                # 이중 원: 바깥 = Gemini, 안쪽 = Claude·GPT. 숫자·시간은 Gemini 기준
                w, other = antigravity_groups(src)
                thin = max(2, 2.0 * s)
                ring(x0 + d / 2, d, w and w["remaining"], thin, col)
                ring(x0 + d / 2, d - 2 * thin - 2 * s, other and other["remaining"], thin, col)
                font = self.f_ring_small
            else:
                w = weekly_window(src)
                ring(x0 + d / 2, d, w and w["remaining"], width, col)
            pct = w["remaining"] if w else None
            cv.create_text(x0 + d / 2, cy, text="–" if pct is None else f"{pct:.0f}",
                           fill=sub if stale else fg, font=font)
            if stale:
                r = 2.5 * s
                cv.create_oval(x0 + d - r, cy - d / 2 - r * .4, x0 + d + r, cy - d / 2 + r * 1.6,
                               fill=C["warn"], outline=self.bar_bg)
            tx = x0 + d + 4 * s
            cv.create_text(tx, cy - 8 * s, text=SHORT.get(name, name or "–"), anchor="w", fill=sub,
                           font=self.f_bar_name)
            cv.create_text(tx, cy + 8 * s, text=fmt_tiny(w["resets_at"]) if w else "–",
                           anchor="w", fill=sub if stale else fg, font=self.f_bar_time)
        if not only_sys and self.loading and any(self.show[n] for n in AI_ITEMS):
            cv.create_oval(self.bar_w - 5 * s, 3 * s, self.bar_w - 2 * s, 6 * s, fill=C["warn"], outline="")
        if self.paused:
            for x in (self.bar_w - 10 * s, self.bar_w - 6 * s):
                cv.create_rectangle(x, 3 * s, x + 2 * s, 10 * s, fill=C["warn"], outline="")

    def _draw_badge(self, fg, sub, track):
        """뱃지: 보이는 AI 도구마다 동심원 하나(가장 적게 남은 창 기준), 가운데는 그중 최솟값."""
        cv, s = self.cv, self.s
        cx, cy = self.bar_w / 2, self.bar_h / 2
        names = [n for n in AI_ITEMS if self.show[n]]
        vals = []
        for n in names:
            src = self.data.get(n)
            ws = [w for w in (src or {}).get("windows", []) if not w["missing"] and w["remaining"] is not None]
            vals.append((min((w["remaining"] for w in ws), default=None), is_stale(src)))
        if not names:                                  # AI 항목이 모두 꺼졌으면 CPU
            vals = [((self.sys.get("CPU") or {}).get("pct"), False)]
        d = min(self.bar_h - 12 * s, 28 * s)
        wd = max(2, 2.2 * s)
        for i, (v, stale) in enumerate(vals):
            dia = d - i * (2 * wd + 1.5 * s)
            if dia < 8 * s:
                break
            box = (cx - dia / 2, cy - dia / 2, cx + dia / 2, cy + dia / 2)
            cv.create_oval(*box, outline=track, width=wd)
            if v and v >= 0.5:
                color = track if stale else (level_color(v) if names else usage_color(v))
                cv.create_arc(*box, start=90, extent=-359.9 if v >= 99.95 else -360 * v / 100,
                              style="arc", outline=color, width=wd)
        known = [v for v, _ in vals if v is not None]
        cv.create_text(cx, cy, text=f"{min(known):.0f}" if known else "–", fill=fg,
                       font=self.f_ring_small if len(vals) > 2 else self.f_ring)
        if self.paused:
            cv.create_rectangle(self.bar_w - 6 * s, 3 * s, self.bar_w - 3 * s, 9 * s, fill=C["warn"], outline="")

    def _draw_sys_cell(self, name, x0, d, width, cy, ring, fg, sub):
        """시스템 칸: 사용률 원 + 이름 + (CPU·GPU 미니 그래프 / RAM 사용량)."""
        cv, s = self.cv, self.s
        v = self.sys.get(name)
        pct = v["pct"] if v else None
        ring(x0 + d / 2, d, pct, width, usage_color, "sys")
        cv.create_text(x0 + d / 2, cy, text="–" if pct is None else f"{pct:.0f}", fill=fg, font=self.f_ring, tags="sys")
        tx = x0 + d + 4 * s
        cv.create_text(tx, cy - 8 * s, text=name, anchor="w", fill=sub, font=self.f_bar_name, tags="sys")
        temp = v.get("temp") if v else None
        if temp is not None:     # 이름 옆에 온도
            cv.create_text(tx + self.f_bar_name.measure(name + " "), cy - 8 * s, text=f"{temp:.0f}°", anchor="w",
                           fill=temp_color(temp), font=self.f_bar_name, tags="sys")
        if name == "RAM" and v:
            cv.create_text(tx, cy + 8 * s, text=f"{v['used']:.1f}G", anchor="w",
                           fill=fg, font=self.f_bar_time, tags="sys")
        elif name in self.hist and len(self.hist[name]) > 1:
            gw, gh = (CELL_W - 3) * s - (tx - x0) - 4 * s, 9 * s     # 그래프 영역
            gy = cy + 8 * s + gh / 2
            pts = list(self.hist[name])
            step = gw / (HIST - 1)
            xs = tx + gw - step * (len(pts) - 1)
            coords = []
            for j, val in enumerate(pts):
                coords += [xs + j * step, gy - gh * val / 100]
            cv.create_line(tx, gy, tx + gw, gy, fill=sub, width=1, tags="sys")
            cv.create_line(*coords, fill=usage_color(pct), width=max(1, 1.4 * s), tags="sys")

    # bar interaction: 클릭 = 패널 고정, 드래그 = 좌우 이동
    def _press(self, e):
        self._drag_from = (cursor_pos()[0], self.bar_x)
        self._dragged = False

    def _drag(self, e):
        dx = cursor_pos()[0] - self._drag_from[0]
        if abs(dx) > 4 and not self._dragged:
            self._dragged = True
            self._cancel_show()
            if not self.pinned:
                self.panel.withdraw()
        if not self._dragged:
            return
        self.bar_x = max(0, min(self._drag_from[1] + dx, self.root.winfo_screenwidth() - self.bar_w))
        self._move()
        if self.pinned:
            self._position_panel()

    def _release(self, e):
        if self._dragged:
            info = taskbar_info()
            if info:
                self.cfg["tray_offset"] = info[2] - (self.bar_x + self.bar_w)
                self._save_cfg()
            self._dragged = False
            self._match_taskbar_color()
            self.draw_bar()
        else:
            self._cancel_show()
            self._toggle_pin()

    # ------------------------------------------------------------ detail panel
    def _build_panel(self):
        p = self.panel = tk.Toplevel(self.root)
        p.overrideredirect(True)
        p.attributes("-topmost", True)
        p.configure(bg=C["bg"])
        p.withdraw()
        self.pcv = tk.Canvas(p, width=int(PANEL_W * self.s), height=100, bg=C["bg"],
                             highlightthickness=1, highlightbackground=C["line"], bd=0)
        self.pcv.pack()
        p.update_idletasks()
        round_corners(int(p.wm_frame(), 16))
        self.pcv.bind("<Enter>", lambda e: self._cancel_hide())
        self.pcv.bind("<Leave>", lambda e: self._hover_out())
        self.pcv.bind("<Button-1>", lambda e: self._toggle_pin())
        self.pcv.bind("<Button-3>", lambda e: self.menu.tk_popup(*cursor_pos()))

    def _poll_hover(self):
        if self.closing:
            return
        inside = False
        if not self.minimized and not self.fs_hidden:
            x, y = cursor_pos()
            inside = (self.bar_x <= x < self.bar_x + self.bar_w and self.bar_y <= y < self.bar_y + self.bar_h)
        if inside != self._hovering:
            self._hovering = inside
            self._apply_transparency()
            if inside:
                self._hover_in()
            else:
                self._hover_out()
        self.root.after(100, self._poll_hover)

    def _hover_in(self):
        self._cancel_hide()
        if not self.panel.winfo_viewable() and not self.show_job:
            self.show_job = self.root.after(HOVER_MS, self._show_panel)

    def _hover_out(self):
        self._cancel_show()
        self._schedule_hide()

    def _cancel_show(self):
        if self.show_job:
            self.root.after_cancel(self.show_job)
            self.show_job = None

    def _show_panel(self):
        self.show_job = None
        if self.minimized:
            return
        self._cancel_hide()
        self.draw_panel()
        self.panel.deiconify()
        self._position_panel()
        self.panel.lift()

    def _toggle_pin(self):
        self.pinned = not self.pinned
        if self.pinned:
            self._show_panel()
        else:
            self.panel.withdraw()

    def _position_panel(self):
        self.panel.update_idletasks()
        pw, ph = self.panel.winfo_reqwidth(), self.panel.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        x = max(0, min(self.bar_x + self.bar_w - pw + int(TRAY_GAP * self.s), sw - pw))
        y = self.bar_y - ph - int(8 * self.s)
        self.panel.geometry(f"+{x}+{y}")

    def _schedule_hide(self):
        if self.pinned:
            return
        self._cancel_hide()
        self.hide_job = self.root.after(350, self.panel.withdraw)

    def _cancel_hide(self):
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
            self.hide_job = None

    def draw_panel(self):
        cv = self.pcv
        cv.delete("all")
        pad, y = 14, 12
        title = "AI 사용량 한도" if any(self.show[n] for n in AI_ITEMS) else "시스템 사용량"
        cv.create_text(pad, y + 8, text=title, anchor="w", fill=C["text"], font=self.f_title)
        status = "일시정지됨" if self.paused else ("갱신 중…" if self.loading else ("고정됨 · 클릭하여 닫기" if self.pinned else "클릭하여 고정"))
        if not self.loading and self.last_refresh:
            status = time.strftime("%H:%M 갱신 · ", time.localtime(self.last_refresh)) + status
        cv.create_text(PANEL_W - pad, y + 8, text=status, anchor="e", fill=C["muted"], font=self.f_small)
        y += 26
        for name in AI_ITEMS:
            if self.show[name] and self.data.get(name):
                y = self._draw_source(self.data[name], y, pad)
        if any(self.show[n] for n in SYS_ITEMS):
            y = self._draw_sys_card(y, pad)
        cv.scale("all", 0, 0, self.s, self.s)
        cv.config(height=int((y + 4) * self.s))

    def _draw_source(self, src, y, pad):
        cv = self.pcv
        top, inner, name = y, pad + 12, src["name"]
        rows = src["windows"] or []
        stale = is_stale(src)
        note_w = PANEL_W - inner - pad - 12
        note = src.get("note")
        note_lines = 0
        if note:   # 해결 방법이 잘리지 않도록 두 줄까지 줄바꿈
            note = self._ellipsize(note, note_w * 2 - 20, self.f_small)
            note_lines = 1 if self.f_small.measure(note) <= note_w * self.s else 2
        ping = self._ping_text(name)
        h = 34 + max(len(rows), 1) * 40 + note_lines * 15 + (2 if note else 0) + (16 if ping else 0)
        cv.create_rectangle(pad, top, PANEL_W - pad, top + h, fill=C["card"], outline="")
        cv.create_rectangle(pad, top, pad + 3, top + h, fill=C["warn"] if stale else BRAND.get(name, C["sub"]),
                            outline="")
        cv.create_text(inner, top + 16, text=name, anchor="w", fill=C["text"], font=self.f_title)
        meta = [m for m in (src.get("plan"), fmt_ago(src["fetched_at"]) if src.get("fetched_at") else None) if m]
        cv.create_text(PANEL_W - pad - 12, top + 16, text=" · ".join(meta), anchor="e",
                       fill=C["sub"], font=self.f_small)
        y = top + 34
        if not rows:
            cv.create_text(inner, y + 14, text="데이터 없음", anchor="w", fill=C["muted"], font=self.f_body)
            y += 40
        bar_x0, bar_x1 = inner, PANEL_W - pad - 84
        right = PANEL_W - pad - 12
        for w in rows:
            if w["missing"]:
                cv.create_text(inner, y + 8, text=w["label"], anchor="w", fill=C["muted"], font=self.f_body)
                cv.create_text(right, y + 8, text="한도 없음 / 미제공", anchor="e", fill=C["muted"], font=self.f_small)
                cv.create_rectangle(bar_x0, y + 20, bar_x1, y + 26, fill=C["line"], outline="")
                y += 40
                continue
            pct = w["remaining"]
            col = C["muted"] if stale else level_color(pct)
            cv.create_text(inner, y + 8, text=self._ellipsize(w["label"], 190), anchor="w",
                           fill=C["sub"], font=self.f_body)
            cv.create_text(right, y + 8, text=fmt_left(w["resets_at"], w.get("estimated")), anchor="e",
                           fill=C["sub"], font=self.f_small)
            cv.create_rectangle(bar_x0, y + 20, bar_x1, y + 26, fill=C["track"], outline="")
            if pct:
                fx = bar_x0 + (bar_x1 - bar_x0) * pct / 100
                cv.create_rectangle(bar_x0, y + 20, max(fx, bar_x0 + 2), y + 26, fill=col, outline="")
            cv.create_text(right, y + 23, text=f"{pct:.0f}% 남음", anchor="e", fill=col, font=self.f_small)
            y += 40
        if ping:
            cv.create_text(inner, y - 4, text=self._ellipsize(ping, note_w, self.f_small), anchor="nw",
                           fill=C["good"] if "성공" in ping else C["sub"], font=self.f_small)
            y += 16
        if note:
            cv.create_text(inner, y - 4, text=note, anchor="nw", width=note_w * self.s,
                           fill=C["warn"] if stale else C["muted"], font=self.f_small)
        return top + h + 8

    def _draw_sys_card(self, y, pad):
        cv = self.pcv
        names = [n for n in SYS_ITEMS if self.show[n]]
        top, inner = y, pad + 12
        h = 34 + len(names) * 40
        cv.create_rectangle(pad, top, PANEL_W - pad, top + h, fill=C["card"], outline="")
        cv.create_rectangle(pad, top, pad + 3, top + h, fill="#7c8a9a", outline="")
        cv.create_text(inner, top + 16, text="시스템", anchor="w", fill=C["text"], font=self.f_title)
        cv.create_text(PANEL_W - pad - 12, top + 16, text=f"{SYS_MS // 1000}초마다 갱신", anchor="e",
                       fill=C["sub"], font=self.f_small)
        y = top + 34
        bar_x0, bar_x1, right = inner, PANEL_W - pad - 84, PANEL_W - pad - 12
        for name in names:
            v = self.sys.get(name) or {}
            pct = v.get("pct")
            temp = v.get("temp")
            if name == "RAM" and v:
                detail = f"{v['used']:.1f} / {v['total']:.1f} GB"
            elif name == "GPU" and v:
                detail = (f"VRAM {v['used']:.1f} / {v['total']:.1f} GB" if v.get("total") and v.get("used")
                          else "내장 GPU (공유 메모리)")
            elif name == "GPU" and self.gpu and not self.gpu.ok:
                detail = "성능 카운터를 읽을 수 없음"
            elif name == "CPU" and temp is None:
                detail = "온도: HWiNFO 공유 메모리를 켜면 표시"
            else:
                detail = ""
            if temp is not None:
                src_name = self.cputemp.name if name == "CPU" and self.cputemp else None
                detail = f"{temp:.0f}°C" + (f" ({src_name})" if src_name else "") + (f" · {detail}" if detail else "")
            col = usage_color(pct)
            cv.create_text(inner, y + 8, text=name, anchor="w", fill=C["sub"], font=self.f_body)
            cv.create_text(right, y + 8, text=detail, anchor="e", fill=C["sub"], font=self.f_small)
            cv.create_rectangle(bar_x0, y + 20, bar_x1, y + 26, fill=C["track"], outline="")
            if pct:
                fx = bar_x0 + (bar_x1 - bar_x0) * pct / 100
                cv.create_rectangle(bar_x0, y + 20, max(fx, bar_x0 + 2), y + 26, fill=col, outline="")
            cv.create_text(right, y + 23, text="–" if pct is None else f"{pct:.0f}% 사용", anchor="e",
                           fill=col, font=self.f_small)
            y += 40
        return top + h + 8

    def _ellipsize(self, text, max_px, font=None):
        f = font or self.f_body
        max_px *= self.s
        if f.measure(text) <= max_px:
            return text
        while text and f.measure(text + "…") > max_px:
            text = text[:-1]
        return text + "…"

    # ------------------------------------------------------------ menu
    def _build_menu(self):
        m = self.menu = tk.Menu(self.root, tearoff=0)
        self.pause_var = tk.BooleanVar(value=False)
        m.add_checkbutton(label="일시정지", variable=self.pause_var, command=self.toggle_pause)
        m.add_command(label="최소화 (알림 영역으로)", command=self.minimize)
        m.add_command(label="위젯 다시 표시", command=self.restore)
        m.add_separator()
        m.add_command(label="지금 새로고침", command=self.refresh)
        sub = tk.Menu(m, tearoff=0)
        self.show_vars = {}
        for i, name in enumerate(AI_ITEMS + SYS_ITEMS):
            if i == len(AI_ITEMS):
                sub.add_separator()
            var = self.show_vars[name] = tk.BooleanVar(value=self.show[name])
            sub.add_checkbutton(label=name, variable=var, command=lambda n=name: self._toggle_item(n))
        m.add_cascade(label="표시 항목", menu=sub)
        self.badge_var = tk.BooleanVar(value=self.badge)
        m.add_checkbutton(label="뱃지로 축소 (더블클릭)", variable=self.badge_var, command=self.toggle_badge)
        view = tk.Menu(m, tearoff=0)
        self.transparent_var = tk.BooleanVar(value=self.cfg.get("transparent", True))
        view.add_checkbutton(label="배경 투명", variable=self.transparent_var, command=self._toggle_transparent)
        self.fs_var = tk.BooleanVar(value=self.cfg.get("hide_fullscreen", True))
        view.add_checkbutton(label="전체화면 앱 실행 중 숨기기", variable=self.fs_var, command=self._toggle_fs)
        m.add_cascade(label="보기", menu=view)
        ping = tk.Menu(m, tearoff=0)
        self.ping_vars = {}
        for name in pinger.TARGETS:
            var = self.ping_vars[name] = tk.BooleanVar(value=self.pinger.enabled(name))
            ping.add_checkbutton(label=f"{name} 자동 리셋", variable=var, command=lambda n=name: self._toggle_ping(n))
        ping.add_separator()
        for name in pinger.TARGETS:
            ping.add_command(label=f"{name} 에 지금 \".\" 보내기", command=lambda n=name: self._ping(n))
        ping.add_command(label="전송 기록 열기", command=lambda: os.startfile(pinger.LOG_FILE)
                         if os.path.exists(pinger.LOG_FILE) else None)
        m.add_cascade(label="5시간 자동 리셋", menu=ping)
        m.add_command(label="상세 패널 고정/해제", command=self._toggle_pin)
        m.add_command(label="위치 초기화", command=self._reset_pos)
        m.add_separator()
        m.add_command(label="종료", command=self.close)

    def toggle_badge(self):
        self.badge = not self.badge
        self.badge_var.set(self.badge)
        self.cfg["badge"] = self.badge
        self._save_cfg()
        self.bar_w = self._bar_width()
        self._place_bar()
        self._redraw()

    def _toggle_transparent(self):
        self.cfg["transparent"] = self.transparent_var.get()
        self._save_cfg()
        self._match_taskbar_color()
        self.draw_bar()

    def _toggle_fs(self):
        self.cfg["hide_fullscreen"] = self.fs_var.get()
        self._save_cfg()

    def _watch_fullscreen(self):
        if self.closing:
            return
        hide = (self.cfg.get("hide_fullscreen", True) and not self.minimized
                and fullscreen_on(monitor_of(self.hwnd)))
        if hide != self.fs_hidden:
            self.fs_hidden = hide
            if hide:
                self._cancel_show()
                self.pinned = False
                self.panel.withdraw()
                self.root.withdraw()
            elif not self.minimized:
                self.restore()
        self.root.after(FS_MS, self._watch_fullscreen)

    # ------------------------------------------------------------ 5시간 자동 리셋
    def _toggle_ping(self, name):
        self.pinger.set_enabled(name, self.ping_vars[name].get())
        self._save_cfg()
        self._redraw()
        if self.ping_vars[name].get():
            self.root.after(2000, self._ping_tick)

    def _ping_text(self, name):
        if name not in pinger.TARGETS or not self.pinger.enabled(name):
            return None
        if name in self.pinger.running:
            return "자동 리셋 · \".\" 보내는 중…"
        due = self.pinger.due(name, self.data.get(name))
        if due is None:
            return None
        if due <= time.time() + 30:
            when = "곧"
        else:
            same = time.localtime(due).tm_yday == time.localtime().tm_yday
            when = time.strftime("%H:%M" if same else "%m/%d %H:%M", time.localtime(due))
        last = self.pinger.state[name].get("result")
        return f"자동 리셋 · 다음 전송 {when}" + (f" · 최근 {last}" if last else "")

    def _ping_tick(self):
        if self.ping_job:
            self.root.after_cancel(self.ping_job)
        self.ping_job = None
        if self.closing:
            return
        if not self.paused:
            now = time.time()
            for name in pinger.TARGETS:
                due = self.pinger.due(name, self.data.get(name), now)
                if due is not None and due <= now:
                    self._ping(name)
        self.ping_job = self.root.after(PING_MS, self._ping_tick)

    def _ping(self, name):
        if name in self.pinger.running:
            return
        self.pinger.running.add(name)
        self._redraw()

        def work():
            ok, brief, login = pinger.send(name)
            if not self.closing:
                self.events.put(("ping", (name, ok, brief, login)))

        threading.Thread(target=work, daemon=True).start()

    def _on_ping(self, value):
        name, ok, brief, login = value
        self.pinger.running.discard(name)
        self.pinger.mark(name, ok, brief, login)
        self._save_cfg()
        self.root.after(20 * 1000, self.refresh)     # 새로 시작된 5시간 창의 리셋 시각을 받아온다
        self._redraw()

    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_var.set(self.paused)
        if self.tray:
            self.tray.update(self.paused)
        if self.paused:
            for name in ("timer", "sys_job", "tick_job"):
                job = getattr(self, name)
                if job:
                    self.root.after_cancel(job)
                    setattr(self, name, None)
        else:
            self.cpu = None  # restart the CPU baseline after a pause
            self.refresh()
            self._sys_tick()
            self._tick()
        self._redraw()

    def minimize(self):
        if not self.tray or not self.tray.update(self.paused):
            from tkinter import messagebox
            messagebox.showwarning("AI quota-ring", "알림 영역 아이콘을 만들 수 없어 위젯을 계속 표시합니다.")
            return
        self._cancel_show()
        self._cancel_hide()
        self.pinned = False
        self.minimized = True
        self.panel.withdraw()
        self.root.withdraw()

    def restore(self):
        self.minimized = False
        self.root.deiconify()
        self.root.update_idletasks()
        self._place_bar()
        self._redraw()

    def _poll_events(self):
        if self.closing:
            return
        while True:
            try:
                action, value = self.events.get_nowait()
            except queue.Empty:
                break
            if action == "data":
                self._on_data(value)
            elif action == "ping":
                self._on_ping(value)
            elif action == "restore":
                self.restore()
            elif action == "menu":
                self.tray.popup(self.paused, self.minimized)
            elif action == "pause":
                self.toggle_pause()
            elif action == "refresh":
                self.refresh()
            elif action == "minimize":
                self.minimize()
            elif action == "close":
                self.close()
                return
        self.root.after(100, self._poll_events)

    def close(self):
        self.closing = True
        if self.tray:
            self.tray.close()
        self.root.destroy()

    def _toggle_item(self, name):
        on = self.show_vars[name].get()
        if not on and len(self.items()) == 1:      # 하나는 남겨 둔다
            self.show_vars[name].set(True)
            return
        self.show[name] = on
        self.cfg["show"] = self.items()
        self._save_cfg()
        self.bar_w = self._bar_width()
        self._place_bar()
        if on and name in AI_ITEMS:
            self.refresh()
        if name in SYS_ITEMS:
            self._sys_tick()
        self._redraw()

    def _reset_pos(self):
        self.cfg.pop("tray_offset", None)
        self._save_cfg()
        self._place_bar()
        self.draw_bar()

    # ------------------------------------------------------------ data
    def refresh(self):
        if self.paused or self.closing:
            return
        enabled = [n for n in AI_ITEMS if self.show[n]]
        if self.loading or not enabled:            # 꺼진 AI 항목은 조회하지 않는다
            if not enabled and self.timer:
                self.root.after_cancel(self.timer)
                self.timer = None
            return
        self.loading = True
        self._redraw()

        def work():
            try:
                res = collector.collect_all(only=enabled)
                data = {n: r for n, r in zip(AI_ITEMS, res)}
            except Exception:
                data = self.data
            if not self.closing:
                self.events.put(("data", data))

        threading.Thread(target=work, daemon=True).start()

    def _on_data(self, data):
        self.data, self.loading = data, False
        self.last_refresh = time.time()
        self._redraw()
        if self.timer:
            self.root.after_cancel(self.timer)
        self.timer = None
        if not self.paused and not self.closing:
            self.timer = self.root.after(REFRESH_SEC * 1000, self.refresh)

    def _redraw(self):
        if self.minimized:
            return
        self.draw_bar()
        if self.panel.winfo_viewable():
            self.draw_panel()
            self._position_panel()

    def _sys_tick(self):
        """CPU·RAM·GPU 측정. 하나도 켜져 있지 않으면 멈춘다."""
        if self.sys_job:
            self.root.after_cancel(self.sys_job)
            self.sys_job = None
        if self.paused or self.closing or not any(self.show[n] for n in SYS_ITEMS):
            return
        if self.show["CPU"]:
            self.cpu = self.cpu or sysmon.CPU()
            pct = self.cpu.read()
            self.cputemp = self.cputemp or sysmon.CpuTemp()
            self.sys["CPU"] = {"pct": pct, "temp": self.cputemp.read()}
            self.hist["CPU"].append(pct)
        if self.show["RAM"]:
            pct, used, total = sysmon.ram()
            self.sys["RAM"] = {"pct": pct, "used": used, "total": total}
        if self.show["GPU"]:
            self.gpu = self.gpu or sysmon.GPU()
            pct, used, total = self.gpu.read()
            if pct is not None:
                self.sys["GPU"] = {"pct": pct, "used": used, "total": total, "temp": sysmon.gpu_temp()}
                self.hist["GPU"].append(pct)
        if not self.minimized and not self.fs_hidden:
            self.draw_bar(only_sys=True)
        if self.panel.winfo_viewable():
            self.draw_panel()
        self.sys_job = self.root.after(SYS_MS, self._sys_tick)

    def _tick(self):
        self.tick_job = None
        if self.paused or self.closing:
            return
        self._redraw()
        self.tick_job = self.root.after(TICK_MS, self._tick)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    # 중복 실행 방지: 이미 떠 있으면 조용히 종료 (시작 프로그램 + 수동 실행이 겹칠 때)
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\AITokenInfoWidget")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        raise SystemExit
    App().run()
