"""리뉴얼 디버깅 테스트.

- 오프라인 테스트: 네트워크·로그인 없이 가짜 데이터로 분기와 UI 동작을 확인한다 (항상 실행)
- 실측 테스트: 실제 로그인으로 조회한다. 환경 변수 LIVE=1 일 때만 실행
실행: python -m unittest test_renewal -v      (실측 포함: set LIVE=1)
"""
import ctypes
import json
import os
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

import claude_desktop
import collector
import pinger
import sysmon
import widget

LIVE = os.environ.get("LIVE") == "1"
NOW = 1_800_000_000.0


def src(five_reset=None, fetched=NOW, ok=True, five_missing=False):
    w = {"label": "5시간", "remaining": 50.0, "resets_at": five_reset, "missing": five_missing}
    return {"name": "X", "ok": ok, "fetched_at": fetched, "windows": [w]}


# ---------------------------------------------------------------- 자동 리셋 시각 판단
class PingerDueTests(unittest.TestCase):
    def setUp(self):
        self.p = pinger.Pinger({})

    def test_defaults_on_for_both(self):
        self.assertTrue(all(self.p.enabled(n) for n in pinger.TARGETS))

    def test_disabled_returns_none(self):
        self.p.set_enabled("Codex", False)
        self.assertIsNone(self.p.due("Codex", src(NOW + 3600), NOW))

    def test_active_window_waits_until_reset_plus_margin(self):
        self.assertEqual(self.p.due("Codex", src(NOW + 3600), NOW), NOW + 3600 + pinger.AFTER_RESET)

    def test_idle_window_sends_now(self):
        self.assertEqual(self.p.due("Codex", src(None), NOW), NOW)
        self.assertEqual(self.p.due("Codex", src(NOW - 10), NOW), NOW)     # 리셋 시각이 지남

    def test_no_double_send_right_after_ping(self):
        self.p.state["Codex"]["last"] = NOW - 60
        # 보낸 뒤 조회 값이 아직 갱신 전(fetched < last) → 5시간 주기로 판단, 바로 다시 보내지 않음
        self.assertGreater(self.p.due("Codex", src(None, fetched=NOW - 120), NOW), NOW)
        # 갱신된 값이 창이 쉬고 있다고 해도 최소 간격은 지킨다
        self.assertEqual(self.p.due("Codex", src(None, fetched=NOW), NOW), NOW - 60 + pinger.MIN_GAP)

    def test_stale_or_failed_data_falls_back_to_interval(self):
        self.p.state["Codex"]["last"] = NOW - 3600
        expect = NOW - 3600 + pinger.INTERVAL
        self.assertEqual(self.p.due("Codex", src(None, fetched=NOW - pinger.STALE - 1), NOW), expect)
        self.assertEqual(self.p.due("Codex", src(None, ok=False), NOW), expect)
        self.assertEqual(self.p.due("Codex", None, NOW), expect)

    def test_first_run_without_data_sends_now(self):
        self.assertEqual(self.p.due("Codex", None, NOW), NOW)

    def test_retry_after_failure(self):
        self.p.mark("Codex", False, "boom", False)
        st = self.p.state["Codex"]
        self.assertAlmostEqual(st["retry_at"] - time.time(), pinger.RETRY, delta=5)
        self.p.mark("Claude Code", False, "로그인 만료", "login")
        self.assertAlmostEqual(self.p.state["Claude Code"]["retry_at"] - time.time(), pinger.RETRY_LOGIN, delta=5)
        self.p.mark("Codex", False, "한도", "limit")
        self.assertAlmostEqual(self.p.state["Codex"]["retry_at"] - time.time(), pinger.RETRY_LIMIT, delta=5)
        self.p.mark("Codex", True, "ok", "")
        self.assertEqual(self.p.state["Codex"]["retry_at"], 0)

    def test_spent_window_waits_for_its_reset(self):
        s = src(None)          # 5시간 창은 쉬는 중이지만
        s["windows"].append({"label": "주간", "remaining": 0.0, "resets_at": NOW + 86400, "missing": False})
        self.assertEqual(self.p.due("Codex", s, NOW), NOW + 86400 + pinger.AFTER_RESET)


class PingerSendTests(unittest.TestCase):
    def test_missing_cli(self):
        with patch.object(pinger, "_exe", return_value=None):
            ok, msg, login = pinger.send("Codex")
        self.assertFalse(ok)
        self.assertIn("찾지 못함", msg)

    def test_login_error_detected(self):
        class R:
            returncode, stdout = 1, ""
            stderr = "Failed to authenticate. Run `claude auth login`"
        with tempfile.TemporaryDirectory() as d, \
                patch.object(pinger, "_exe", return_value="claude.exe"), \
                patch.object(pinger, "WORKDIR", d), patch.object(pinger, "LOG_FILE", os.path.join(d, "l.log")), \
                patch.object(pinger.subprocess, "run", return_value=R()):
            ok, msg, login = pinger.send("Claude Code")
        self.assertEqual((ok, login), (False, "login"))
        self.assertIn("setup-token", msg)

    def test_usage_limit_detected(self):
        class R:
            returncode, stdout = 1, ""
            stderr = "ERROR: You've hit your usage limit. Upgrade to Pro"
        with tempfile.TemporaryDirectory() as d, \
                patch.object(pinger, "_exe", return_value="codex.exe"), \
                patch.object(pinger, "WORKDIR", d), patch.object(pinger, "LOG_FILE", os.path.join(d, "l.log")), \
                patch.object(pinger.subprocess, "run", return_value=R()):
            self.assertEqual(pinger.send("Codex")[2], "limit")

    def test_env_picks_up_user_token(self):
        env = pinger._env()
        self.assertIn("PATH", env)

    def test_exe_found(self):
        for n in pinger.TARGETS:
            self.assertTrue(pinger._exe(n), n)


# ---------------------------------------------------------------- 조회 분기
class AntigravityTests(unittest.TestCase):
    def test_summary_parsing(self):
        summary = {"groups": [
            {"displayName": "Gemini Models", "buckets": [
                {"window": "weekly", "remainingFraction": 0.25, "resetTime": "2026-12-22T03:05:33Z"}]},
            {"displayName": "Claude and GPT models", "buckets": [
                {"window": "weekly", "remainingFraction": 1},
                {"window": "5h", "remainingFraction": 0.5, "resetTime": "2026-12-15T08:00:00Z"}]}]}
        with patch.dict(collector._ag, {"project": "p", "plan": "Pro"}), \
                patch.object(collector, "_ag_post", return_value=summary):
            rows, plan = collector._antigravity_api()
        self.assertEqual(plan, "Pro")
        self.assertEqual([r["label"] for r in rows], ["5시간 · Claude·GPT", "주간 · Claude·GPT", "주간 · Gemini"])
        self.assertEqual(rows[2]["remaining"], 25.0)
        gem, other = widget.antigravity_groups({"windows": rows})
        self.assertEqual((gem["remaining"], other["remaining"]), (25.0, 50.0))   # 묶음별 최솟값

    def test_api_failure_falls_back_to_saved_state(self):
        with patch.object(collector, "_antigravity_api", side_effect=RuntimeError("net down")), \
                patch.object(collector, "_antigravity_live", side_effect=RuntimeError("off")), \
                patch.object(collector, "_antigravity_cached", return_value=([("Gemini 3 Flash", 0.8, NOW)], "Free", NOW)):
            r = collector.fetch_antigravity()
        self.assertIn("net down", r["note"])
        self.assertEqual(r["fetched_at"], NOW)

    def test_401_retries_with_fresh_token(self):
        calls = []

        def fake_http(url, headers, data=None, insecure=False):
            calls.append(headers["Authorization"])
            if len(calls) == 1:
                raise urllib.error.HTTPError(url, 401, "x", {}, None)
            return {"ok": 1}
        with patch.object(collector, "_ag_access", side_effect=lambda force=False: "B" if force else "A"), \
                patch.object(collector, "_http_json", side_effect=fake_http):
            self.assertEqual(collector._ag_post("m", {}), {"ok": 1})
        self.assertEqual(calls, ["Bearer A", "Bearer B"])

    def test_client_found_in_installed_app(self):
        if not any(os.path.isdir(os.path.join(collector.LOCALAPPDATA, "Programs", d)) for d in collector.AG_NAMES):
            self.skipTest("Antigravity 미설치")
        cid, secret = collector._ag_client()
        self.assertTrue(cid.endswith(".apps.googleusercontent.com") and secret)


class ClaudeTests(unittest.TestCase):
    def test_new_desktop_path_listed_first(self):
        with tempfile.TemporaryDirectory() as home:
            p = os.path.join(home, "AppData", "Local", "Claude-Data", "claude_x")
            os.makedirs(p)
            with open(os.path.join(p, "config.json"), "w") as f:
                f.write("{}")
            with patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(home, "AppData", "Local"),
                                         "APPDATA": os.path.join(home, "AppData", "Roaming")}):
                self.assertEqual(claude_desktop._profile_dirs(home), [p])

    def test_history_fallback(self):
        with patch.object(collector, "_fetch_claude_api", side_effect=PermissionError("만료")), \
                patch.object(claude_desktop, "read_history", return_value=(time.time() - 60, 30, 40)):
            r = collector.fetch_claude()
        self.assertEqual([w["remaining"] for w in r["windows"]], [70, 60])
        self.assertIn("Desktop 기록", r["note"])

    def test_history_too_old_raises(self):
        with patch.object(collector, "_fetch_claude_api", side_effect=PermissionError("만료")), \
                patch.object(claude_desktop, "read_history", return_value=(time.time() - 13 * 3600, 30, 40)):
            with self.assertRaises(PermissionError):
                collector.fetch_claude()

    def test_plan_from_profile(self):
        prof = {"organization": {"organization_type": "claude_max", "rate_limit_tier": "default_claude_max_20x"}}
        with patch.dict(collector._claude_plan_cache, clear=True), \
                patch.object(collector, "_http_json", return_value=prof):
            self.assertEqual(collector._claude_plan("t"), "Max 20x")


# ---------------------------------------------------------------- 시스템 / 온도
class SysmonTests(unittest.TestCase):
    def test_basic_reads(self):
        cpu = sysmon.CPU()
        time.sleep(0.3)
        self.assertTrue(0 <= cpu.read() <= 100)
        pct, used, total = sysmon.ram()
        self.assertTrue(0 < pct < 100 and 0 < used < total)

    def test_gpu_temp_sane_or_none(self):
        t = sysmon.gpu_temp()
        self.assertTrue(t is None or 10 < t < 110, t)

    def test_hwinfo_shared_memory_parser(self):
        """HWiNFO SM2 구조를 흉내 낸 공유 메모리를 만들어 파서를 검증한다."""
        k32 = ctypes.windll.kernel32
        k32.CreateFileMappingW.restype = ctypes.c_void_p
        k32.CreateFileMappingW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                           ctypes.c_uint32, ctypes.c_wchar_p]
        k32.MapViewOfFile.restype = ctypes.c_void_p
        k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
        size, r_off, r_size = 4096, 64, 316
        h = k32.CreateFileMappingW(ctypes.c_void_p(-1), None, 0x04, 0, size, "HWiNFO_SENS_SM2")
        self.assertTrue(h)
        view = k32.MapViewOfFile(h, 0x2, 0, 0, size)
        try:
            buf = (ctypes.c_char * size).from_address(view)
            hdr = (ctypes.c_uint32 * 11).from_address(view)
            hdr[8], hdr[9], hdr[10] = r_off, r_size, 3
            rows = [(2, b"Vcore", 1.2), (1, b"Core Max", 71.0), (1, b"CPU Package", 64.5)]
            for i, (typ, label, val) in enumerate(rows):
                base = r_off + i * r_size
                ctypes.c_uint32.from_address(view + base).value = typ
                buf[base + 12: base + 12 + len(label)] = label
                ctypes.c_double.from_address(view + base + 284).value = val
            self.assertEqual(sysmon._hwinfo_cpu_temp(), 64.5)        # CPU Package 우선
            ct = sysmon.CpuTemp()
            self.assertEqual((ct.read(), ct.name), (64.5, "HWiNFO"))
        finally:
            k32.UnmapViewOfFile(ctypes.c_void_p(view))
            k32.CloseHandle(ctypes.c_void_p(h))
        self.assertIsNone(sysmon._hwinfo_cpu_temp())

    def test_cpu_temp_probe_throttled(self):
        ct = sysmon.CpuTemp()
        with patch.object(sysmon, "_hwinfo_cpu_temp", return_value=None) as hw, \
                patch.object(sysmon, "_lhm_cpu_temp", return_value=None):
            ct.read()
            ct.read()
        self.assertEqual(hw.call_count, 1)        # 못 찾으면 30초 동안 다시 찾지 않음


# ---------------------------------------------------------------- 위젯 UI
class WidgetTests(unittest.TestCase):
    def make_app(self, d, cfg):
        with open(os.path.join(d, "widget.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        cache = {
            "Antigravity": collector._result("Antigravity", [
                dict(collector._window("주간 · Gemini", 40, NOW), period="주간"),
                dict(collector._window("5시간 · Claude·GPT", 10, None), period="5시간")], "Pro"),
            "Claude Code": dict(collector._result("Claude Code", [collector._window("5시간", 30, time.time() + 600),
                                                                 collector._window("주간", missing=True)], "Max 5x"),
                                ok=False, note="Claude 로그인 만료 · 이전 값 표시 " * 4),
            "Codex": collector._result("Codex", [collector._window("5시간", 90, time.time() + 3600),
                                                 collector._window("주간", 5, time.time() + 86400)], "Plus"),
        }
        with open(os.path.join(d, "cache.json"), "w", encoding="utf-8") as f:
            json.dump(cache, f)
        self.errors = []
        app = widget.App()
        app.root.report_callback_exception = lambda *a: self.errors.append(a[1])
        return app

    def pump(self, app, sec=0.5):
        t = time.time()
        while time.time() - t < sec:
            app.root.update()
            time.sleep(0.02)

    def test_ui_paths(self):
        with tempfile.TemporaryDirectory() as d, \
                patch.object(widget, "CONFIG_FILE", os.path.join(d, "widget.json")), \
                patch.object(collector, "CACHE_DIR", d), \
                patch.object(collector, "CACHE_FILE", os.path.join(d, "cache.json")), \
                patch.object(collector, "collect_all", side_effect=lambda only=None: [
                    collector.load_cache().get(n) for n in widget.AI_ITEMS]), \
                patch.object(pinger, "send", return_value=(True, "hi", "")) as send:
            app = self.make_app(d, {"show": widget.AI_ITEMS + widget.SYS_ITEMS})
            try:
                self.pump(app, 2.5)
                full_w = app.bar_w
                # 패널: 실패 표시 · 한도 없음 · 긴 안내 · 자동 리셋 줄
                app._show_panel()
                self.pump(app)
                self.assertTrue(app.panel.winfo_viewable())
                texts = " ".join(app.pcv.itemcget(i, "text") for i in app.pcv.find_all()
                                 if app.pcv.type(i) == "text")
                self.assertIn("자동 리셋", texts)
                self.assertIn("한도 없음", texts)
                self.assertIn("°C", texts)                 # GPU 온도
                # 뱃지 모드 (더블클릭) 와 복귀
                app.toggle_badge()
                self.pump(app)
                self.assertLess(app.bar_w, full_w / 3)
                self.assertTrue(app.cv.find_all())
                app.toggle_badge()
                self.assertEqual(app.bar_w, full_w)
                # 투명 배경 끄고 켜기
                for on in (False, True):
                    app.transparent_var.set(on)
                    app._toggle_transparent()
                    self.assertEqual(bool(app.root.attributes("-transparentcolor")), on)
                # 투명 배경의 빈 곳에 커서 → 호버로 인식, 투명을 풀어 클릭이 바에 닿게
                app.pinned = False
                app.panel.withdraw()
                self.pump(app, 0.2)
                gap = (app.bar_x + app.bar_w - 2, app.bar_y + 2)
                with patch.object(widget, "cursor_pos", return_value=gap):
                    self.pump(app, 0.3)
                    self.assertTrue(app._hovering)
                    self.assertEqual(app.root.attributes("-transparentcolor"), "")
                    self.assertTrue(app.show_job or app.panel.winfo_viewable())
                    self.pump(app, widget.HOVER_MS / 1000 + 0.3)
                    self.assertTrue(app.panel.winfo_viewable())
                with patch.object(widget, "cursor_pos", return_value=(0, 0)):
                    self.pump(app, 0.8)
                self.assertFalse(app._hovering)
                self.assertTrue(app.root.attributes("-transparentcolor"))
                self.assertFalse(app.panel.winfo_viewable())
                # 전체화면 숨김 → 복귀
                with patch.object(widget, "fullscreen_on", return_value=True):
                    app._watch_fullscreen()
                self.assertTrue(app.fs_hidden)
                self.assertFalse(app.root.winfo_viewable())
                with patch.object(widget, "fullscreen_on", return_value=False):
                    app._watch_fullscreen()
                self.pump(app)
                self.assertFalse(app.fs_hidden)
                self.assertTrue(app.root.winfo_viewable())
                # 최소화 중에는 전체화면 판단으로 다시 나타나지 않음
                app.minimize()
                with patch.object(widget, "fullscreen_on", return_value=False):
                    app._watch_fullscreen()
                self.assertFalse(app.root.winfo_viewable())
                app.restore()
                # 자동 리셋: Claude 는 실패 데이터라 주기 판단(첫 실행 → 즉시), Codex 는 창이 도는 중 → 대기
                app._ping_tick()
                self.pump(app, 1.0)
                sent = [c.args[0] for c in send.call_args_list]
                self.assertEqual(sent, ["Claude Code"])
                self.assertIn("성공", app.pinger.state["Claude Code"]["result"])
                with open(os.path.join(d, "widget.json"), encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertGreater(saved["ping"]["Claude Code"]["last"], 0)
                # 일시정지 중에는 보내지 않음
                app.pinger.state["Codex"]["retry_at"] = 0
                app.data["Codex"]["windows"][0]["resets_at"] = None
                app.toggle_pause()
                app._ping_tick()
                self.pump(app, 0.5)
                self.assertEqual(send.call_count, 1)
                app.toggle_pause()
                # 자동 리셋 끄기
                app.ping_vars["Codex"].set(False)
                app._toggle_ping("Codex")
                self.assertIsNone(app._ping_text("Codex"))
                # 표시 항목 하나만 남기기 → 마지막 항목은 못 끔
                for n in widget.AI_ITEMS + widget.SYS_ITEMS[:-1]:
                    app.show_vars[n].set(False)
                    app._toggle_item(n)
                app.show_vars["GPU"].set(False)
                app._toggle_item("GPU")
                self.assertEqual(app.items(), ["GPU"])
                app.toggle_badge()                         # AI 항목 없이 뱃지 → CPU 값
                self.pump(app)
                self.assertEqual(self.errors, [])
            finally:
                app.close()


@unittest.skipUnless(LIVE, "LIVE=1 일 때만 실제 조회")
class LiveTests(unittest.TestCase):
    def check(self, fn, max_sec):
        t = time.time()
        r = fn()
        took = time.time() - t
        print(f"\n  {r['name']}: {took:.2f}s plan={r.get('plan')} note={r.get('note')} "
              + ", ".join(f"{w['label']}={w['remaining']}" for w in r["windows"]))
        self.assertTrue(r["windows"])
        self.assertLess(took, max_sec)
        return r

    def test_antigravity(self):
        r = self.check(collector.fetch_antigravity, 5)
        self.assertIsNone(r["note"], "직접 조회가 아닌 대체 경로를 탔음")

    def test_claude(self):
        r = self.check(collector.fetch_claude, 5)
        self.assertNotIn("Desktop 기록", r.get("note") or "")

    def test_codex(self):
        self.check(collector.fetch_codex, 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
