"""Isolated Windows GUI test: no AI services, credentials or user settings."""
import ctypes
import json
import os
import tempfile
import time
import threading
import unittest
from unittest.mock import patch

import collector
import widget
from tray_icon import MESSAGE


class ControlsTests(unittest.TestCase):
    def test_pause_minimize_restore_and_tray_callbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            config = os.path.join(directory, "widget.json")
            with open(config, "w", encoding="utf-8") as f:
                json.dump({"show": ["CPU", "RAM"]}, f)
            with patch.object(widget, "CONFIG_FILE", config), \
                 patch.object(collector, "CACHE_DIR", directory), \
                 patch.object(collector, "CACHE_FILE", os.path.join(directory, "cache.json")), \
                 patch.object(collector, "collect_all") as collect:
                app = widget.App()
                try:
                    app.root.update()
                    self.assertTrue(app.tray.available)
                    self.assertTrue(app.sys_job)
                    app.toggle_pause()
                    self.assertTrue(app.paused)
                    self.assertIsNone(app.sys_job)
                    self.assertIsNone(app.tick_job)
                    app.show["Claude Code"] = True
                    app.refresh()
                    collect.assert_not_called()
                    app.show["Claude Code"] = False
                    app._on_data(app.data)  # a request completing while paused
                    self.assertIsNone(app.timer)
                    app.minimize()
                    app.root.update()
                    self.assertEqual(app.root.state(), "withdrawn")
                    send = ctypes.windll.user32.SendMessageW
                    send.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT,
                                     ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM]
                    send.restype = ctypes.c_ssize_t
                    send(app.hwnd, MESSAGE, 1, 0x202)
                    # Process the notification using the same Tk queue as a real click.
                    deadline = time.time() + 0.3
                    while time.time() < deadline:
                        app.root.update()
                        time.sleep(0.01)
                    self.assertFalse(app.minimized)
                    self.assertTrue(app.root.winfo_viewable())
                    self.assertTrue(app.paused)
                    app.toggle_pause()
                    self.assertFalse(app.paused)
                    self.assertTrue(app.sys_job)
                    self.assertTrue(app.tick_job)
                    app.minimize()
                    send(app.hwnd, app.tray.restart_message, 0, 0)
                    self.assertTrue(app.tray.available)
                    # Exercise the real native popup and dismiss it from a timer.
                    post = ctypes.windll.user32.PostMessageW
                    post.argtypes = send.argtypes
                    with patch.object(app.tray, "popup", wraps=app.tray.popup) as popup:
                        dismiss = threading.Timer(0.6, lambda: post(app.hwnd, 0x1F, 0, 0))
                        dismiss.start()
                        try:
                            send(app.hwnd, MESSAGE, 1, 0x205)
                            deadline = time.time() + 0.8
                            while time.time() < deadline:
                                app.root.update()
                                time.sleep(0.01)
                        finally:
                            dismiss.join()
                        popup.assert_called_once_with(False, True)
                    app.restore()
                    collect.assert_not_called()
                finally:
                    app.close()
                self.assertTrue(app.tray.closed)


if __name__ == "__main__":
    unittest.main()
