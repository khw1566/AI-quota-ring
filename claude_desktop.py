"""Read the current user's Claude Desktop OAuth cache without modifying it."""
import base64
import ctypes
from ctypes import wintypes as wt
import glob
import json
import os
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag


class _Blob(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _unprotect(data):
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt.CryptUnprotectData.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(_Blob)]
    crypt.CryptUnprotectData.restype = wt.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, result = _Blob(len(data), buf), _Blob()
    if not crypt.CryptUnprotectData(ctypes.byref(source), None, None, None, None,
                                   1, ctypes.byref(result)):
        raise PermissionError("Claude Desktop 로그인 저장소를 현재 Windows 사용자로 읽을 수 없습니다")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def _profile_dirs(home):
    roaming = os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))
    local = os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
    # Include the normal user paths: sandboxed hosts may redirect APPDATA.
    paths = []
    for root in (local, os.path.join(home, "AppData", "Local")):
        # 최신 Desktop(2026.12~)은 사용자 데이터를 %LOCALAPPDATA%\Claude-Data\claude_* 로 옮겼다
        paths.extend(glob.glob(os.path.join(root, "Claude-Data", "claude_*")))
    paths += [os.path.join(roaming, "Claude"), os.path.join(home, "AppData", "Roaming", "Claude")]
    for root in (local, os.path.join(home, "AppData", "Local")):
        paths.extend(glob.glob(os.path.join(root, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude")))
    return list(dict.fromkeys(p for p in paths if os.path.isfile(os.path.join(p, "config.json"))))


def _decrypt_cache(encoded, key):
    raw = base64.b64decode(encoded, validate=True)
    if raw[:3] not in (b"v10", b"v11"):
        raise ValueError("지원하지 않는 Claude Desktop 로그인 저장 형식")
    return json.loads(AESGCM(key).decrypt(raw[3:15], raw[15:], None))


def read_oauth(home):
    """Return only usage-capable tokens for the active desktop account, V2 first."""
    candidates, errors = [], []
    for directory in _profile_dirs(home):
        try:
            with open(os.path.join(directory, "config.json"), encoding="utf-8") as f:
                config = json.load(f)
            if not any(config.get(k) for k in ("oauth:tokenCacheV2", "oauth:tokenCache")):
                continue
            with open(os.path.join(directory, "Local State"), encoding="utf-8") as f:
                state = json.load(f)
            protected = base64.b64decode(state["os_crypt"]["encrypted_key"], validate=True)
            if not protected.startswith(b"DPAPI"):
                raise ValueError("지원하지 않는 Claude Desktop 암호화 키 형식")
            key = _unprotect(protected[5:])
            active = config.get("lastKnownAccountUuid")
            merged = {}
            for cache_name in ("oauth:tokenCacheV2", "oauth:tokenCache"):
                encoded = config.get(cache_name)
                if not encoded:
                    continue
                try:
                    cache = _decrypt_cache(encoded, key)
                    if isinstance(cache, dict):
                        for scope_key, value in cache.items():
                            merged.setdefault(scope_key, value)
                except (ValueError, TypeError, InvalidTag):
                    continue
            for scope_key, value in merged.items():
                if not isinstance(value, dict) or "https://api.anthropic.com:" not in scope_key:
                    continue
                if "user:profile" not in scope_key.partition("https://api.anthropic.com:")[2].split():
                    continue
                if active and scope_key.startswith("acct:") and not scope_key.startswith(f"acct:{active}|"):
                    continue
                token = value.get("accessToken") or value.get("token")
                if not isinstance(token, str) or not token:
                    continue
                expires = float(value.get("expiresAt") or 0)
                if expires and expires < 1e12:
                    expires *= 1000
                # Desktop owns renewal; never rotate or write its credentials.
                if expires and expires <= (time.time() + 30) * 1000:
                    continue
                candidates.append({"accessToken": token, "expiresAt": expires,
                    "subscriptionType": value.get("subscriptionType"),
                    "_active": bool(active and scope_key.startswith(f"acct:{active}|"))})
        except (OSError, ValueError, KeyError, TypeError) as e:
            errors.append(e)
    if any(o["_active"] for o in candidates):
        candidates = [o for o in candidates if o["_active"]]
    candidates.sort(key=lambda o: (o["_active"], o["expiresAt"]), reverse=True)
    if not candidates and errors:
        raise PermissionError("Claude Desktop 로그인 정보를 읽지 못했습니다 · 앱을 열고 로그인 상태를 확인하세요") from errors[0]
    return candidates


def read_history(home):
    """Desktop 이 기록한 사용률 표본(plan-usage-history.json)의 마지막 값: (epoch 초, 5시간 %, 주간 %).
    토큰이 모두 만료돼 조회할 수 없을 때의 대체 값. 리셋 시각은 들어 있지 않다."""
    best = None
    for directory in _profile_dirs(home):
        try:
            with open(os.path.join(directory, "plan-usage-history.json"), encoding="utf-8") as f:
                samples = json.load(f).get("samples") or []
        except (OSError, ValueError):
            continue
        for s in samples:
            u = s.get("u") or {}
            if "fh" in u and (best is None or s["t"] > best[0] * 1000):
                best = (s["t"] / 1000, u.get("fh"), u.get("sd"))
    return best
