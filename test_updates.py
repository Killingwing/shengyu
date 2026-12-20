import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import updates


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
    def test_no_public_release(self):
        with patch.object(updates, "urlopen", side_effect=HTTPError("", 404, "", {}, None)):
            self.assertIn("还没有公开正式版", updates.latest_release()["message"])

    @patch.object(updates, "REPOSITORY", "")
    def test_dev_build_does_not_contact_github(self):
        with patch.object(updates, "urlopen") as fetch:
            self.assertIn("尚未配置更新源", updates.latest_release()["message"])
            fetch.assert_not_called()
