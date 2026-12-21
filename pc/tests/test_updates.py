"""Offline release checks and handoff to the Windows updater."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lumina import updates
from lumina.storage import Storage
from lumina.wifi_server import ALLOWED_METHODS


class UpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.dict(os.environ, APPDATA=folder.name))
        self.enterContext(patch.object(sys, "frozen", True, create=True))
        self.enterContext(patch.object(sys, "executable", str(self.root / "Мой свет.exe")))
        self.enterContext(patch.object(updates, "__version__", "4.9.9"))
        self.release = {
            "tag_name": "v4.10.0", "body": "Что нового",
            "assets": [{"name": "leeeed.exe", "size": 6}, {"name": "leeeed.exe.sig", "size": 384}],
        }
        self.quit = Mock()
        self.storage = Storage()
        self.client = updates.WindowsUpdates(self.storage, self.quit)
        self.open = self.enterContext(patch.object(updates, "_open", side_effect=self.response))
        self.helper = self.enterContext(patch.object(updates, "_start_helper"))

    def response(self, url):
        if url == updates.LATEST:
            return io.BytesIO(json.dumps(self.release).encode())
        if url.endswith(".sig"):
            return io.BytesIO(bytes(384))
        return io.BytesIO(b"binary")

    def test_numeric_version_and_filters(self):
        self.assertEqual(self.client.check_for_updates()["release"]["version"], "4.10.0")
        for tag in ("v4.9.9", "4.9.8"):
            self.release["tag_name"] = tag
            self.assertIsNone(self.client.check_for_updates()["release"])
        self.release.update(tag_name="v5.0.0", prerelease=True)
        self.assertIsNone(self.client.check_for_updates()["release"])
        self.release.update(prerelease=False, draft=True)
        self.assertIsNone(self.client.check_for_updates()["release"])
        self.release.update(draft=False, tag_name="v5.0.0/other")
        self.assertIn("error", self.client.check_for_updates())
        self.release.update(tag_name="v5.0.0", assets=[])
        self.assertIn("error", self.client.check_for_updates())

    def test_install_flushes_pending_settings_and_rejects_repeated_click(self):
        self.storage.data["brightness"] = 37
        self.storage.data["scenes"].append({"id": "custom_test", "name": "Мой вечер"})
        self.storage.save_debounced(60)
        self.client.check_for_updates()
        self.assertEqual(self.client.install_update("4.10.0"), {})
        self.assertEqual(Storage().data, self.storage.data)
        self.assertEqual(self.client.update_progress(), 100)
        self.assertIn("error", self.client.install_update("4.10.0"))
        self.quit.assert_called_once()
        self.helper.assert_called_once()
        self.assertEqual(self.helper.call_args.args[0].read_bytes(), b"binary")

    def test_failed_install_keeps_app_open_and_allows_retry(self):
        self.release["assets"][0]["size"] += 1
        self.client.check_for_updates()
        with self.assertLogs(updates.log, "ERROR"):
            self.assertIn("error", self.client.install_update("4.10.0"))
        self.helper.assert_not_called()
        self.release["assets"][0]["size"] -= 1
        self.client.check_for_updates()
        with patch.object(self.storage, "save_for_update", side_effect=PermissionError), self.assertLogs(updates.log):
            self.assertIn("error", self.client.install_update("4.10.0"))
        self.helper.assert_not_called()
        self.assertFalse(list(self.root.glob(".leeeed-*")))
        self.quit.assert_not_called()

    def test_local_only_and_offline(self):
        self.assertFalse({"check_for_updates", "install_update", "update_progress", "confirm_startup"} & ALLOWED_METHODS)
        self.client.check_for_updates()
        self.assertIn("error", self.client.install_update("4.11.0"))
        self.open.side_effect = TimeoutError()
        with self.assertLogs(updates.log):
            self.assertIn("error", self.client.check_for_updates())
        self.assertIn("error", self.client.install_update("4.10.0"))
        self.quit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
