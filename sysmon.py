"""CPU / RAM / GPU 사용량을 외부 프로세스 없이 Win32 API 로 읽는다.

- CPU: GetSystemTimes 두 시점의 차이
- RAM: GlobalMemoryStatusEx
- GPU: 성능 카운터(PDH) "GPU Engine" 사용률 — 작업 관리자와 같은 방식으로 엔진 종류별 합 중 최댓값
       VRAM: "GPU Adapter Memory" 전용 메모리 사용량 / 레지스트리의 어댑터 메모리 크기
- 온도: GPU = NVIDIA 드라이버의 nvml.dll (관리자 권한 불필요)
        CPU = Windows 가 일반 권한으로는 실제 CPU 온도를 주지 않으므로, 실행 중인
              HWiNFO(공유 메모리) 또는 LibreHardwareMonitor(원격 웹 서버) 값을 읽는다
"""
import ctypes
import ctypes.wintypes as wt
import re
import winreg

k32 = ctypes.windll.kernel32


class _MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def ram():
    """(사용률 %, 사용 GB, 전체 GB)"""
    m = _MEMSTAT()
    m.dwLength = ctypes.sizeof(m)
    k32.GlobalMemoryStatusEx(ctypes.byref(m))
    total = m.ullTotalPhys / 2**30
    used = (m.ullTotalPhys - m.ullAvailPhys) / 2**30
    return used / total * 100, used, total


class CPU:
    def __init__(self):
        self._prev = self._times()

    @staticmethod
    def _times():
        idle, kern, user = wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
        f = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime
        return f(idle), f(kern), f(user)

    def read(self):
        """직전 호출 이후 CPU 사용률 %"""
        cur = self._times()
        di, dk, du = (c - p for c, p in zip(cur, self._prev))
        self._prev = cur
        total = dk + du          # kernel 시간에 idle 이 포함됨
        return max(0.0, min(100.0, (total - di) / total * 100)) if total else 0.0


# ---------------------------------------------------------------- GPU (PDH)

pdh = ctypes.windll.pdh
PDH_FMT_DOUBLE = 0x200
PDH_FMT_NOCAP100 = 0x8000
PDH_MORE_DATA = 0x800007D2


class _FMTVAL(ctypes.Structure):
    _fields_ = [("CStatus", wt.DWORD), ("_pad", wt.DWORD), ("doubleValue", ctypes.c_double)]


class _FMTITEM(ctypes.Structure):
    _fields_ = [("szName", wt.LPWSTR), ("FmtValue", _FMTVAL)]


class GPU:
    def __init__(self):
        self.ok = False
        self.q = wt.HANDLE()
        self.c_util = wt.HANDLE()
        self.c_mem = wt.HANDLE()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.q)):
            return
        if pdh.PdhAddEnglishCounterW(self.q, r"\GPU Engine(*)\Utilization Percentage", 0,
                                     ctypes.byref(self.c_util)):
            return
        if pdh.PdhAddEnglishCounterW(self.q, r"\GPU Adapter Memory(*)\Dedicated Usage", 0,
                                     ctypes.byref(self.c_mem)):
            self.c_mem = None
        pdh.PdhCollectQueryData(self.q)   # 사용률은 두 번 수집해야 값이 나온다
        self.vram_total = _vram_total()
        self.ok = True

    def _array(self, counter):
        size, count = wt.DWORD(0), wt.DWORD(0)
        r = pdh.PdhGetFormattedCounterArrayW(counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
                                             ctypes.byref(size), ctypes.byref(count), None)
        if r & 0xFFFFFFFF != PDH_MORE_DATA:
            return []
        buf = (ctypes.c_byte * size.value)()
        if pdh.PdhGetFormattedCounterArrayW(counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
                                            ctypes.byref(size), ctypes.byref(count), buf):
            return []
        items = ctypes.cast(buf, ctypes.POINTER(_FMTITEM))
        return [(items[i].szName, items[i].FmtValue.doubleValue) for i in range(count.value)
                if items[i].FmtValue.CStatus in (0, 1)]

    def read(self):
        """(사용률 %, VRAM 사용 GB 또는 None, VRAM 전체 GB 또는 None)"""
        if not self.ok or pdh.PdhCollectQueryData(self.q):
            return None, None, None
        per_engine = {}
        for name, v in self._array(self.c_util):
            m = re.search(r"(luid_\w+?_phys_\d+).*engtype_(\w+)", name)
            if m:
                key = (m.group(1), m.group(2))
                per_engine[key] = per_engine.get(key, 0.0) + v
        util = min(100.0, max(per_engine.values(), default=0.0))
        used = None
        if self.c_mem:
            mem = [v for _, v in self._array(self.c_mem)]
            used = max(mem) / 2**30 if mem else None
        return util, used, self.vram_total


def _vram_total():
    """디스플레이 어댑터 중 가장 큰 전용 메모리(GB). 못 찾으면 None."""
    best = 0
    path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as cls:
            for i in range(64):
                try:
                    sub = winreg.EnumKey(cls, i)
                except OSError:
                    break
                try:
                    with winreg.OpenKey(cls, sub) as k:
                        v, _ = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")
                        best = max(best, int(v if isinstance(v, int) else int.from_bytes(v, "little")))
                except OSError:
                    continue
    except OSError:
        return None
    return best / 2**30 if best else None


# ---------------------------------------------------------------- 온도

class _NVML:
    """NVIDIA GPU 온도(°C). 드라이버가 없으면 ok=False."""
    def __init__(self):
        self.ok, self.h = False, ctypes.c_void_p()
        try:
            self.lib = ctypes.WinDLL("nvml.dll")
            if self.lib.nvmlInit_v2() == 0 and self.lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self.h)) == 0:
                self.ok = True
        except OSError:
            pass

    def temp(self):
        if not self.ok:
            return None
        t = ctypes.c_uint()
        return float(t.value) if self.lib.nvmlDeviceGetTemperature(self.h, 0, ctypes.byref(t)) == 0 else None


_nvml = None


def gpu_temp():
    global _nvml
    _nvml = _nvml or _NVML()
    return _nvml.temp()


CPU_TEMP_LABELS = ("CPU Package", "CPU (Tctl/Tdie)", "CPU Die (average)", "Core Max", "CPU")


def _hwinfo_cpu_temp():
    """HWiNFO 의 센서 공유 메모리(설정 → Shared Memory Support 켜기)에서 CPU 온도."""
    k32.OpenFileMappingW.restype = ctypes.c_void_p
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
    k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = None
    for name in ("Global\\HWiNFO_SENS_SM2", "HWiNFO_SENS_SM2"):
        h = k32.OpenFileMappingW(0x4, False, name)          # FILE_MAP_READ
        if h:
            break
    if not h:
        return None
    try:
        view = k32.MapViewOfFile(h, 0x4, 0, 0, 0)
        if not view:
            return None
        try:
            hdr = (ctypes.c_uint32 * 11).from_address(view)
            # signature, version, revision, poll_time(64bit = 2칸), sensor_off, sensor_size, sensor_n,
            # reading_off, reading_size, reading_n
            r_off, r_size, r_n = hdr[8], hdr[9], hdr[10]
            found = {}
            for i in range(min(r_n, 4096)):
                base = view + r_off + i * r_size
                if ctypes.c_uint32.from_address(base).value != 1:      # 1 = 온도
                    continue
                label = ctypes.string_at(base + 12, 128).split(b"\0", 1)[0].decode("latin-1")
                value = ctypes.c_double.from_address(base + 12 + 128 + 128 + 16).value
                found.setdefault(label, value)
            for want in CPU_TEMP_LABELS:
                for label, v in found.items():
                    if label.startswith(want) and 0 < v < 130:
                        return v
        finally:
            k32.UnmapViewOfFile(view)
    finally:
        k32.CloseHandle(h)
    return None


def _lhm_cpu_temp():
    """LibreHardwareMonitor 의 원격 웹 서버(Options → Remote Web Server, 기본 포트 8085)."""
    import json, urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=0.4) as r:
            tree = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None

    def walk(node, in_cpu=False):
        text = node.get("Text", "")
        in_cpu = in_cpu or any(k in text for k in ("Intel", "AMD Ryzen", "CPU"))
        if in_cpu and node.get("Type") == "Temperature" and any(text.startswith(w) for w in CPU_TEMP_LABELS):
            try:
                return float(node.get("Value", "").split()[0].replace(",", "."))
            except ValueError:
                pass
        for c in node.get("Children", []):
            v = walk(c, in_cpu)
            if v is not None:
                return v
        return None
    return walk(tree)


class CpuTemp:
    """찾은 출처를 기억하고, 못 찾았으면 30초마다만 다시 찾는다 (2초 측정 주기에 부담 없게)."""
    def __init__(self):
        self.source, self.next_probe = None, 0.0

    def read(self):
        import time
        if self.source:
            v = self.source()
            if v is not None:
                return v
            self.source = None
        if time.time() < self.next_probe:
            return None
        for fn in (_hwinfo_cpu_temp, _lhm_cpu_temp):
            v = fn()
            if v is not None:
                self.source = fn
                return v
        self.next_probe = time.time() + 30
        return None

    @property
    def name(self):
        return {_hwinfo_cpu_temp: "HWiNFO", _lhm_cpu_temp: "LibreHardwareMonitor"}.get(self.source)


if __name__ == "__main__":
    import time
    cpu, gpu = CPU(), GPU()
    for _ in range(3):
        time.sleep(1)
        print("cpu %.1f%%" % cpu.read(), "ram %.0f%% %.1f/%.1fG" % ram(), "gpu", gpu.read(),
              "gpu temp", gpu_temp(), "cpu temp", CpuTemp().read())
