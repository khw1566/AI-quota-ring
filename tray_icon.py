"""Win32 notification icon; all callbacks are queued for Tk's main thread."""
import ctypes
from ctypes import wintypes as wt

MESSAGE = 0x8000 + 73


class _GUID(ctypes.Structure):
    _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", wt.BYTE * 8)]


class _NotifyData(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
                ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
                ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
                ("szInfo", wt.WCHAR * 256), ("uVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", _GUID), ("hBalloonIcon", wt.HICON)]


class TrayIcon:
    def __init__(self, hwnd, icon_path, paused_path, events):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.user.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
        self.user.LoadImageW.restype = wt.HANDLE
        self.user.DestroyIcon.argtypes = [wt.HICON]
        self.user.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
        self.user.RegisterWindowMessageW.restype = wt.UINT
        self.user.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
        self.user.SetWindowLongPtrW.restype = ctypes.c_void_p
        self.user.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        self.user.CallWindowProcW.restype = ctypes.c_ssize_t
        self.shell.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(_NotifyData)]
        self.shell.Shell_NotifyIconW.restype = wt.BOOL
        self.hwnd, self.events = hwnd, events
        self.icons = [self.user.LoadImageW(None, path, 1, 32, 32, 0x10)
                      for path in (icon_path, paused_path)]
        if not all(self.icons):
            for icon in self.icons:
                if icon:
                    self.user.DestroyIcon(icon)
            raise OSError("알림 영역 아이콘 파일을 불러오지 못했습니다")
        self.data = _NotifyData()
        self.data.cbSize = ctypes.sizeof(self.data)
        self.data.hWnd, self.data.uID = hwnd, 1
        self.data.uFlags, self.data.uCallbackMessage = 7, MESSAGE
        self.data.hIcon = self.icons[0]
        self.data.szTip = "AI quota-ring · 실행 중"
        self.restart_message = self.user.RegisterWindowMessageW("TaskbarCreated")
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.callback = proc_type(self._window_proc)
        self.old_proc = self.user.SetWindowLongPtrW(hwnd, -4, ctypes.cast(self.callback, ctypes.c_void_p))
        if not self.old_proc:
            for icon in self.icons:
                self.user.DestroyIcon(icon)
            raise ctypes.WinError(ctypes.get_last_error())
        self.available = bool(self.shell.Shell_NotifyIconW(0, ctypes.byref(self.data)))
        self.closed = False

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == MESSAGE:
            if lparam in (0x202, 0x203):  # left click or double-click
                self.events.put(("restore", None))
            elif lparam in (0x205, 0x7B):
                self.events.put(("menu", None))
            return 0
        if message == self.restart_message:
            self.available = bool(self.shell.Shell_NotifyIconW(0, ctypes.byref(self.data)) or
                                  self.shell.Shell_NotifyIconW(1, ctypes.byref(self.data)))
            if not self.available:
                self.events.put(("restore", None))
        return self.user.CallWindowProcW(self.old_proc, hwnd, message, wparam, lparam)

    def update(self, paused):
        self.data.hIcon = self.icons[bool(paused)]
        self.data.szTip = "AI quota-ring · " + ("일시정지됨" if paused else "실행 중")
        if self.available:
            self.available = bool(self.shell.Shell_NotifyIconW(1, ctypes.byref(self.data)))
        if not self.available:
            self.available = bool(self.shell.Shell_NotifyIconW(0, ctypes.byref(self.data)))
        return self.available

    def popup(self, paused, minimized):
        # A native popup works even while Tk's root is withdrawn.
        u = self.user
        u.CreatePopupMenu.restype = wt.HMENU
        u.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
        u.TrackPopupMenuEx.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p]
        u.TrackPopupMenuEx.restype = wt.UINT
        u.DestroyMenu.argtypes = [wt.HMENU]
        u.SetForegroundWindow.argtypes = [wt.HWND]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        menu = u.CreatePopupMenu()
        if not menu:
            self.events.put(("restore", None))
            return
        try:
            u.AppendMenuW(menu, 0, 1, "위젯 다시 표시")
            u.AppendMenuW(menu, 8 if paused else 0, 2, "재개" if paused else "일시정지")
            u.AppendMenuW(menu, 1 if paused else 0, 3, "지금 새로고침")
            if not minimized:
                u.AppendMenuW(menu, 0, 4, "최소화 (알림 영역으로)")
            u.AppendMenuW(menu, 0x800, 0, None)
            u.AppendMenuW(menu, 0, 5, "종료")
            point = wt.POINT()
            u.GetCursorPos(ctypes.byref(point))
            u.SetForegroundWindow(self.hwnd)
            chosen = u.TrackPopupMenuEx(menu, 0x182, point.x, point.y, self.hwnd, None)
            u.PostMessageW(self.hwnd, 0, 0, 0)
            action = {1: "restore", 2: "pause", 3: "refresh", 4: "minimize", 5: "close"}.get(chosen)
            if action:
                self.events.put((action, None))
        finally:
            u.DestroyMenu(menu)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.shell.Shell_NotifyIconW(2, ctypes.byref(self.data))
        self.user.SetWindowLongPtrW(self.hwnd, -4, self.old_proc)
        for icon in self.icons:
            self.user.DestroyIcon(icon)
