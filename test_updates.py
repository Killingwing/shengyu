import io
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import bridge
import studio
import updates
import update_install


class ReleaseTests(unittest.TestCase):
    @patch.object(updates, "REPOSITORY", "owner/shengyu")
    def test_checks_numeric_versions_without_trusting_release_links(self):
        def response(tag):
            return io.BytesIO(json.dumps({"tag_name": tag, "html_url": "https://example.com"}).encode())

        with patch.object(updates, "VERSION", "0.2.0"), patch.object(
            updates, "urlopen", side_effect=[response("v0.10.0"), response("v0.2.0"), response("v0.3.0-rc1")]
        ) as fetch:
            self.assertEqual(updates.latest_release().get("available"), True)
            self.assertNotIn("available", updates.latest_release())
            self.assertEqual(fetch.call_args.args[0].full_url, "https://api.github.com/repos/owner/shengyu/releases/latest")
            with self.assertRaisesRegex(RuntimeError, "版本号格式有误"):
                updates.latest_release()

    @patch.object(updates, "REPOSITORY", "owner/shengyu")
    def test_github_404_offers_signed_in_release_page(self):
        with patch.object(updates, "urlopen", side_effect=HTTPError("", 404, "", {}, None)), patch.object(
            updates, "github_cli", side_effect=RuntimeError("Not logged in")
        ):
            release = updates.latest_release()
            self.assertIn("GitHub CLI 登录", release["message"])
            self.assertTrue(release["releasePage"])

    @patch.object(updates, "REPOSITORY", "")
    def test_dev_build_does_not_contact_github(self):
        with patch.object(updates, "urlopen") as fetch:
            self.assertIn("尚未配置更新源", updates.latest_release()["message"])
            fetch.assert_not_called()


    def test_private_release_uses_only_verified_archive_metadata(self):
        expected = {"tag_name": "v9.0.0", "assets": [{
            "name": updates.ARCHIVE, "id": 23, "size": 42, "state": "uploaded",
            "digest": "sha256:" + "a" * 64, "url": "https://example.com",
        }]}
        with patch.object(updates, "urlopen", side_effect=HTTPError("", 404, "", {}, None)), patch.object(
            updates, "github_cli", return_value=json.dumps(expected).encode()
        ) as fetch:
            release = updates.latest_release()
            self.assertEqual((release["asset"], release["size"], release["sha256"]), (23, 42, "a" * 64))
            self.assertTrue(release["private"])
            self.assertEqual(fetch.call_args.args[0], f"repos/{updates.REPOSITORY}/releases/latest")
            expected["assets"][0].pop("digest")
            fetch.return_value = json.dumps(expected).encode()
            self.assertNotIn("asset", updates.latest_release())

    def test_update_unpack_blocks_traversal_and_windows_aliases(self):
        for name in ("Shengyu/../file", "Shengyu/_internal/aux.txt", "Shengyu/_internal/x:stream"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                archive = Path(folder) / "test.zip"
                with ZipFile(archive, "w") as bundle:
                    bundle.writestr(name, "data")
                with self.assertRaisesRegex(RuntimeError, "无效路径"):
                    update_install.unpack(archive, Path(folder) / "stage")

    def test_prepare_rejects_bad_digest_and_preserves_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            install = Path(folder) / "current"
            (install / "_internal").mkdir(parents=True)
            original = install / update_install.PROGRAM
            original.write_bytes(b"original")
            with patch.object(updates, "github_request", return_value=io.BytesIO(b"bad")):
                with self.assertRaisesRegex(RuntimeError, "校验失败"):
                    update_install.prepare(install, {"asset": 9, "size": 3, "private": False, "sha256": "0" * 64})
            self.assertEqual(original.read_bytes(), b"original")
            self.assertEqual(list(Path(folder).iterdir()), [install])

    def test_download_progress_uses_actual_file_size_and_reports_verification(self):
        api=studio.API()
        with tempfile.TemporaryDirectory() as folder:
            archive=Path(folder)/"update.zip"
            api._track_download(archive,10)
            self.assertEqual(api.request("updateProgress"), {"downloaded":0,"total":10})
            archive.write_bytes(b"1234")
            self.assertEqual(api.request("updateProgress"), {"downloaded":4,"total":10})
            api._track_download(None,10)
            self.assertEqual(api.request("updateProgress"), {"downloaded":10,"total":10})

    def test_install_refuses_active_room_before_download(self):
        engine = Mock(names=("phone.exe",))
        with patch.object(studio, "engine", engine, create=True), patch.object(studio, "b", bridge, create=True), patch.object(
            studio.sys, "frozen", True, create=True
        ), patch.object(updates, "latest_release") as fetch:
            result = studio.API().request("installUpdate", ["v9.0.0"])
        self.assertIn("请先结束通话", result["error"])
        fetch.assert_not_called()
