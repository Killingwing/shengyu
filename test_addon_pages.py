import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

import studio
from addon_pages import DOWNLOADS, Pages, download_url
import sandbox_wechat


class OptionalPages(unittest.TestCase):
    def test_only_supported_pages_are_saved_and_reopened(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / "pages.json"
            pages = Pages(state, legacy_robot=False)
            self.assertEqual([item["id"] for item in pages.describe()], ["qq", "wechat"])
            pages.set_open("wechat", True)
            self.assertTrue(Pages(state, False).describe()[1]["open"])
            pages.set_open("wechat", False)
            for unsupported in ("qq-bot", "../other"):
                with self.assertRaisesRegex(RuntimeError, "尚未适配"):
                    pages.set_open(unsupported, True)
            pages.set_open("qq", True)
            self.assertTrue(Pages(state, legacy_robot=False).describe()[0]["open"])
            pages.set_open("qq", False)
            self.assertFalse(Pages(state, legacy_robot=False).describe()[0]["open"])
            self.assertFalse(state.with_suffix(".tmp").exists())

    def test_legacy_robot_is_listed_only_when_integrated(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / "pages.json"
            Pages(state, legacy_robot=True).set_open("qq-bot", True)
            self.assertEqual([page["id"] for page in Pages(state, True).describe() if page["open"]], ["qq-bot"])
            self.assertEqual([page["id"] for page in Pages(state, False).describe()], ["qq", "wechat"])

    def test_closing_qq_only_detaches_the_window(self):
        pages = Mock()
        with patch.object(studio, "pages", pages, create=True), patch("sandbox_qq.detach") as detach:
            studio.action("closePage", ["qq"])
            studio.window_pool.submit(lambda: None).result()
        detach.assert_called_once_with()
        pages.set_open.assert_called_once_with("qq", False)

    def test_window_adapters_share_the_preview_and_hide_operations(self):
        adapter = Mock()
        bounds = [0, 80, 860, 500, 900]
        with patch.object(studio,"window_adapter",return_value=adapter) as resolve:
            studio.action("previewWorkspace",["qq",bounds])
            studio.action("hideWorkspace",["qq"])
        self.assertEqual([call.args for call in resolve.call_args_list],[("qq",),("qq",)])
        adapter.preview_workspace.assert_called_once_with(bounds)
        adapter.detach.assert_called_once()

    def test_sandboxie_download_uses_only_the_verified_upstream_asset_name(self):
        release = {"tag_name": "v1.19.2", "assets": [
            {"name": "Sandboxie-Plus-x64-v1.19.2.exe", "browser_download_url": "https://example.com/other.exe"},
        ]}
        with patch("addon_pages.urlopen", return_value=io.BytesIO(json.dumps(release).encode())):
            self.assertEqual(download_url("sandboxie"),
                             "https://github.com/sandboxie-plus/Sandboxie/releases/download/v1.19.2/Sandboxie-Plus-x64-v1.19.2.exe")
        with patch("addon_pages.urlopen", side_effect=OSError):
            self.assertEqual(download_url("sandboxie"), DOWNLOADS["sandboxie"])
        with self.assertRaises(RuntimeError):
            download_url("https://example.com")

    def test_wechat_rejects_shared_audio_settings_with_two_instance_roots(self):
        desktop = {10: ("weixin.exe", 1), 11: ("weixin.exe", 10)}
        sandbox_wechat.require_single_audio_instance("weixin.exe", desktop)
        with self.assertRaisesRegex(RuntimeError, "多个微信实例"):
            sandbox_wechat.require_single_audio_instance("weixin.exe", {**desktop, 23: ("weixin.exe", 2)})

    def test_wechat_closes_only_windows_in_its_box(self):
        with patch.object(sandbox_wechat,"pids",return_value={23}), patch.object(
            sandbox_wechat,"windows",return_value=[923, 910]
        ), patch.object(sandbox_wechat,"detach"), patch.object(
            sandbox_wechat.gui,"IsWindow",return_value=True
        ), patch.object(sandbox_wechat.win32process,"GetWindowThreadProcessId",side_effect=[(1,23),(1,10)]), patch.object(
            sandbox_wechat.gui,"PostMessage"
        ) as close:
            sandbox_wechat.close_application()
        close.assert_called_once_with(923,sandbox_wechat.k.WM_CLOSE,0,0)

    def test_wechat_compatibility_changes_only_its_sandbox(self):
        with patch.object(sandbox_wechat,"config",side_effect=[{"y"},set(),set(),set(),set(),set()]) as config:
            sandbox_wechat.configure_compatibility()
        self.assertEqual(config.call_args_list[1::2],[
            call("set","ShengyuWeChat","AutoRecover","n"),
            call("set","ShengyuWeChat","BorderColor","#00FFFF,off,6"),
            call("append","ShengyuWeChat","SpecialImage","chrome,WeChatAppEx.exe"),
        ])

    def test_exit_falls_back_to_terminating_only_the_wechat_box(self):
        with (patch.object(sandbox_wechat,"close_application") as close,
              patch.object(sandbox_wechat,"pids",return_value=set()),
              patch.object(sandbox_wechat.time,"monotonic",side_effect=[0,3]),
              patch.object(sandbox_wechat.subprocess,"run",return_value=Mock(returncode=0)) as run):
            sandbox_wechat.close_on_exit()
        close.assert_called_once_with()
        self.assertEqual(run.call_args.args[0][1:],["/silent","/box:ShengyuWeChat","/terminate"])

    def test_exit_keeps_the_app_open_while_wechat_is_starting(self):
        with (patch.object(sandbox_wechat,"starting_until",10),
              patch.object(sandbox_wechat.time,"monotonic",return_value=1),
              patch.object(sandbox_wechat.Path,"is_file",return_value=True),
              patch.object(sandbox_wechat,"pids",return_value=set())):
            with self.assertRaisesRegex(RuntimeError,"微信小号正在启动"):
                sandbox_wechat.running_on_exit()

    def test_manager_autostart_is_a_user_setting(self):
        with patch.object(sandbox_wechat,"config") as config:
            sandbox_wechat.disable_manager_autostart()
        config.assert_called_once_with("set","UserSettings_","SbieCtrl_EnableAutoStart","n")
