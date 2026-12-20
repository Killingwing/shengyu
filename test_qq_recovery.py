import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sandbox_qq as q
import studio


class Recovery(unittest.TestCase):
    def setUp(self):
        startup=patch.object(q,"_starting_until",0.0)
        startup.start()
        self.addCleanup(startup.stop)

    def test_only_embed_call_from_current_qq(self):
        with (patch.object(q,"main") as main, patch.object(q,"Dock") as factory, patch.dict(q.extras,{},clear=True),
              patch.object(q,"current",return_value=True),patch.object(q,"gui") as gui,
              patch.object(q.win32process,"GetWindowThreadProcessId",side_effect=lambda h:(1,h))):
            main.dock=(5,7,10)
            gui.GetWindowRect.return_value=(0,0,360,640)
            gui.GetClassName.return_value=f"Sandbox:{q.BOX}:Chrome_WidgetWin_1"
            gui.GetWindowText.return_value="语音通话"
            gui.GetParent.return_value=0
            gui.EnumWindows.side_effect=lambda visit,_:[visit(h,None) for h in (7,8)]
            factory.return_value.dock=None
            q.sync_call([0,0,900,700,1000])
            factory.return_value.preview.assert_called_once_with([0,0,900,700,1000],call=(10,7))

    def test_replaced_main_releases_popups_from_the_previous_qq_process(self):
        popup=Mock(dock=(5,6,10,0,(0,0,360,640)))
        with (patch.object(q,"main",Mock(dock=(8,7,10))),patch.object(q,"current",return_value=True),
              patch.object(q,"gui"),patch.dict(q.extras,{5:popup},clear=True)):
            q.sync_call([0,0,900,700,1000])
            popup.release.assert_called_once_with()
            popup.preview.assert_not_called()
            self.assertFalse(q.extras)

    def test_stationary_and_moved_child_not_raised(self):
        item=q.Dock()
        item.dock=(1,2,3,0,(0,0,360,640))
        item.layout=(0,0,900,700)
        with patch.object(item,"current",return_value=True),patch.object(q,"gui") as g:
            g.IsIconic.return_value=False
            g.GetWindowLong.return_value=q.k.WS_VISIBLE
            g.GetClientRect.return_value=(0,0,1000,800)
            g.GetWindowRect.return_value=(125,30,485,670)
            g.ScreenToClient.return_value=(125,30)
            self.assertTrue(item.preview([0,0,900,700,1000],call=(3,1)))
            g.SetWindowPos.assert_not_called()
            g.IsIconic.return_value=True
            item.preview([0,0,900,700,1000],call=(3,1))
            self.assertTrue(item.collapsed)
            g.SetWindowPos.assert_not_called()
            item.restore()
            self.assertFalse(item.collapsed)

    def test_show_keeps_the_users_window_position(self):
        item=q.Dock()
        item.dock=(1,2,3,0,(0,0,360,640))
        item.layout=(20,150,900,500)
        with patch.object(item,"current",return_value=True),patch.object(q,"gui") as g:
            g.IsIconic.return_value=False
            item.restore()
            self.assertEqual(item.layout,(20,150,900,500))
            g.ShowWindow.assert_not_called()
            g.BringWindowToTop.assert_called_once_with(1)

    def test_missing_main_releases_leftover_windows(self):
        popup=Mock()
        with patch.object(q.main,"preview",return_value=False),patch.dict(q.extras,{7:popup},clear=True):
            self.assertFalse(q.preview([0,0,900,700,1000]))
            popup.release.assert_called_once_with()
            self.assertFalse(q.extras)

    def test_new_call_and_main_window_stay_inside_host_client(self):
        item=q.Dock()
        with patch.object(q,"gui") as g,patch.object(q,"windows",return_value=(10,7)),patch.object(q.win32process,"GetWindowThreadProcessId",return_value=(1,7)):
            g.GetWindowLong.return_value=q.k.WS_VISIBLE|q.k.WS_THICKFRAME
            # QQ's Chromium child silently enlarges a requested 360x580 call
            # window to its real 820x580 minimum. Dock must notice the actual
            # rect and move it back inside the host client area.
            g.GetWindowRect.side_effect=[(100,100,460,740),(100,100,920,680)]
            g.GetParent.side_effect=[0,10,0,10]
            g.IsIconic.return_value=False
            # A maximized host cannot be made taller: exercise the clamp path.
            g.GetWindowPlacement.return_value=(0,q.k.SW_SHOWMAXIMIZED)
            g.GetClientRect.return_value=(0,0,1035,722)
            self.assertTrue(item.preview([20,177,978,580,1035],call=(10,7)))
            first=g.SetWindowPos.call_args_list[0].args
            self.assertEqual(first[1:6],(q.k.HWND_TOP,329,134,360,580))
            args=g.SetWindowPos.call_args.args
            self.assertEqual(args[1:6],(q.k.HWND_TOP,207,134,820,580))
            self.assertLessEqual(args[2]+args[4],1035-8)
            self.assertLessEqual(args[3]+args[5],722-8)
            self.assertEqual((item.min_width,item.min_height),(820,580))
            g.SetWindowPos.reset_mock()
            main=q.Dock()
            g.GetWindowRect.side_effect=None
            g.GetWindowRect.return_value=(100,100,1078,680)
            self.assertTrue(main.preview([20,177,978,580,1035]))
            args=g.SetWindowPos.call_args.args
            self.assertEqual(args[1:6],(q.k.HWND_TOP,20,134,978,580))
            self.assertEqual(args[3]+args[5],714)

    def test_main_window_shrinks_with_narrow_host_and_grows_back(self):
        item=q.Dock()
        with patch.object(q,"gui") as g,patch.object(q,"windows",return_value=(10,7)),patch.object(q.win32process,"GetWindowThreadProcessId",return_value=(1,7)):
            g.GetWindowLong.return_value=q.k.WS_VISIBLE|q.k.WS_THICKFRAME
            # Original 978px-wide window, then the shrunk real rect after SetWindowPos.
            g.GetWindowRect.side_effect=[(100,100,1078,680),(100,100,937,680)]
            g.GetParent.side_effect=[0,10]
            g.IsIconic.return_value=False
            # The maximized host is a fallback case: keep the old clamp checks.
            g.GetWindowPlacement.return_value=(0,q.k.SW_SHOWMAXIMIZED)
            # At the app's minimum size the client is only 845x602.
            g.GetClientRect.return_value=(0,0,845,602)
            self.assertTrue(item.preview([20,177,978,580,845]))
            args=g.SetWindowPos.call_args.args
            self.assertEqual(args[1:6],(q.k.HWND_TOP,0,14,837,580))
            self.assertLessEqual(args[2]+args[4],845-8)
            self.assertLessEqual(args[3]+args[5],602-8)
            # Widening the host gives the panel its fitted width back.
            g.GetParent.side_effect=None
            g.GetParent.return_value=10
            g.IsWindow.return_value=True
            g.GetClassName.return_value=f"Sandbox:{q.BOX}:Chrome_WidgetWin_1"
            g.SetWindowPos.reset_mock()
            g.GetClientRect.return_value=(0,0,1035,722)
            g.GetWindowRect.side_effect=None
            g.GetWindowRect.return_value=(100,100,937,680)
            g.ScreenToClient.side_effect=lambda host,p:(0,14)
            self.assertTrue(item.preview([20,177,978,580,1035]))
            args=g.SetWindowPos.call_args.args
            self.assertEqual(args[1:6],(q.k.HWND_TOP,20,134,978,580))
            self.assertLessEqual(args[2]+args[4],1035-8)
            self.assertLessEqual(args[3]+args[5],722-8)

    def test_wechat_size_recovers_after_a_small_workspace_and_fill_toggle(self):
        item=q.Dock()
        frame=(0,0,700,580)
        with (patch.object(q,"gui") as g, patch.object(q,"set_parent"),
              patch.object(q.win32process,"GetWindowThreadProcessId",return_value=(1,7))):
            g.GetWindowLong.return_value=q.k.WS_VISIBLE|q.k.WS_THICKFRAME
            g.GetParent.side_effect=[0,10]
            g.IsIconic.return_value=False
            g.IsWindow.return_value=True
            g.GetClassName.return_value=f"Sandbox:{q.BOX}:Chrome_WidgetWin_1"
            g.ScreenToClient.side_effect=lambda _, point:point
            g.GetWindowRect.side_effect=lambda _:frame

            def place(_, order, x, y, width, height, flags):
                nonlocal frame
                frame=x,y,x+width,y+height

            g.SetWindowPos.side_effect=place
            self.assertTrue(item.preview([0,0,600,500,600],call=(10,7),workspace=10,fit=False))
            self.assertEqual(frame,(0,0,592,492))
            g.GetParent.side_effect=None
            g.GetParent.return_value=10
            item.preview([0,0,1000,800,1000],call=(10,7),workspace=10,fit=False)
            self.assertEqual((frame[2]-frame[0],frame[3]-frame[1]),(700,580))
            item.preview([0,0,1000,800,1000],call=(10,7),workspace=10,fit=True)
            self.assertEqual(frame,(8,8,992,792))
            item.preview([0,0,1000,800,1000],call=(10,7),workspace=10,fit=False)
            self.assertEqual(frame,(150,110,850,690))

    def test_narrow_host_grows_taller_instead_of_covering_qq_tab_toolbar(self):
        item=q.Dock()
        item.dock=(7,7,10,q.k.WS_VISIBLE|q.k.WS_THICKFRAME,(100,100,1078,680))
        item.layout=(20,146,978,580)
        item.min_height=580
        with patch.object(q,"gui") as g,patch.object(q.win32process,"GetWindowThreadProcessId",return_value=(1,7)):
            g.IsWindow.return_value=True
            g.GetClassName.return_value=f"Sandbox:{q.BOX}:Chrome_WidgetWin_1"
            g.GetParent.return_value=10
            g.IsIconic.return_value=False
            g.GetWindowPlacement.return_value=(0,q.k.SW_SHOWNORMAL)
            g.GetWindowLong.return_value=q.k.WS_VISIBLE|q.k.WS_THICKFRAME
            g.ScreenToClient.return_value=(20,146)
            def rect(h):
                return (25,25,885,665) if h==10 else (100,100,1078,680)
            g.GetWindowRect.side_effect=rect
            # First the real minimum client; after growing the host, 845x773.
            g.GetClientRect.side_effect=[(0,0,845,602),(0,0,845,602),(0,0,845,773)]
            self.assertTrue(item.preview([25,185,793,580,845]))
            grow=g.SetWindowPos.call_args_list[0].args
            self.assertEqual(grow[:6],(10,0,25,25,860,811))
            child=g.SetWindowPos.call_args_list[1].args
            self.assertEqual(child[1:6],(q.k.HWND_TOP,25,185,793,580))
            self.assertEqual(child[3]+child[5],765)

    def test_default_height_is_not_grown_for_small_scaling_difference(self):
        item=q.Dock()
        item.dock=(7,7,10,q.k.WS_VISIBLE|q.k.WS_THICKFRAME,(100,100,1078,680))
        item.min_height=580
        with patch.object(q,"gui") as g,patch.object(q.win32process,"GetWindowThreadProcessId",return_value=(1,7)):
            g.IsWindow.return_value=True
            g.GetClassName.return_value=f"Sandbox:{q.BOX}:Chrome_WidgetWin_1"
            g.GetParent.return_value=10
            g.IsIconic.return_value=False
            g.GetWindowPlacement.return_value=(0,q.k.SW_SHOWNORMAL)
            g.GetWindowLong.return_value=q.k.WS_VISIBLE|q.k.WS_THICKFRAME
            g.ScreenToClient.return_value=(20,146)
            g.GetWindowRect.return_value=(100,100,1078,680)
            g.GetClientRect.return_value=(0,0,1035,722)
            # The desired bottom is 734 vs a logical 722 client: within slack.
            self.assertTrue(item.preview([20,146,978,580,1035]))
            self.assertEqual(g.SetWindowPos.call_count,1)
            args=g.SetWindowPos.call_args.args
            self.assertEqual(args[1:6],(q.k.HWND_TOP,20,134,978,580))

    def test_background_qq_never_relaunches(self):
        with (patch.object(q.Path, "is_file", return_value=True),
              patch.object(q, "pids", return_value={7}),
              patch.object(q, "running", return_value=True),
              patch.object(q, "windows", return_value=(None, None)),
              patch.object(q, "current", return_value=False),
              patch.object(q, "minimized", return_value=None),
              patch.object(q, "qq_roots", return_value=set()),
              patch.object(q.subprocess, "Popen") as start):
            with self.assertRaises(RuntimeError):
                q.launch()
            start.assert_not_called()

    def test_external_paths_can_be_configured_without_editing_source(self):
        env = {"SHENGYU_QQ_EXE": r"E:\FriendApps\QQNT\QQ.exe",
               "SHENGYU_SANDBOXIE_START": r"E:\FriendApps\Sandbox\Start.exe"}
        with patch.dict(q.os.environ, env, clear=False), \
                patch.object(q.Path, "is_file", return_value=True):
            self.assertEqual(str(q._find_qq()), env["SHENGYU_QQ_EXE"])
            self.assertEqual(str(q._find_start()), env["SHENGYU_SANDBOXIE_START"])

    def test_registry_discovery_handles_custom_install_drive(self):
        installed = [("QQ", "", '"E:\\FriendApps\\Tencent\\QQNT\\Uninstall.exe"'),
                     ("Sandboxie-Plus v1.19.2", "", '"E:\\FriendApps\\Sandbox\\unins000.exe"')]
        entry = SimpleNamespace(info={"name": "not-qq.exe", "exe": ""})
        wanted = {r"E:\FriendApps\Tencent\QQNT\QQ.exe", r"E:\FriendApps\Sandbox\Start.exe"}
        with patch.dict(q.os.environ, {"SHENGYU_QQ_EXE": "", "SHENGYU_SANDBOXIE_START": "", "LOCALAPPDATA": ""}, clear=False), \
                patch.object(q.psutil, "process_iter", return_value=[entry]), \
                patch.object(q, "_registry_install_entries", return_value=installed), \
                patch.object(q.Path, "is_file", autospec=True,
                             side_effect=lambda self: str(self) in wanted):
            self.assertEqual(str(q._find_qq()), r"E:\FriendApps\Tencent\QQNT\QQ.exe")
            self.assertEqual(str(q._find_start()), r"E:\FriendApps\Sandbox\Start.exe")

    def test_minimized_window_is_restored_without_relaunch(self):
        with (patch.object(q.Path, "is_file", return_value=True),
              patch.object(q, "pids", return_value={7}),
              patch.object(q, "running", return_value=True),
              patch.object(q, "current", return_value=False),
              patch.object(q, "windows", return_value=(None, None)),
              patch.object(q, "minimized", return_value=5),
              patch.object(q, "gui") as gui,
              patch.object(q.time, "sleep") as wait,
              patch.object(q.subprocess, "Popen") as start):
            self.assertIn("已请求恢复", q.launch())
            gui.ShowWindow.assert_called_once_with(5, q.k.SW_RESTORE)
            wait.assert_not_called()
            start.assert_not_called()

    def test_windowless_tree_requires_explicit_restart(self):
        with (patch.object(q.Path, "is_file", return_value=True),
              patch.object(q, "pids", return_value={7}),
              patch.object(q, "running", side_effect=[True, False, False]),
              patch.object(q, "current", return_value=False),
              patch.object(q, "windows", side_effect=[(None, None), (None, None), (None, 9)]),
              patch.object(q, "minimized", return_value=None),
              patch.object(q, "qq_roots", return_value={7}),
              patch.object(q, "terminate", return_value=True) as kill,
              patch.object(q.time, "sleep"),
              patch.object(q.subprocess, "Popen") as start):
            with self.assertRaises(q.WindowlessQQ):
                q.launch()
            kill.assert_not_called()
            start.assert_not_called()

    def test_confirmed_windowless_tree_is_replaced_once(self):
        with (patch.object(q.Path, "is_file", return_value=True),
              patch.object(q, "pids", return_value={7}),
              patch.object(q, "running", side_effect=[True, False, False]),
              patch.object(q, "current", return_value=False),
              patch.object(q, "windows", side_effect=[(None, None), (None, None), (None, 9)]),
              patch.object(q, "minimized", return_value=None),
              patch.object(q, "qq_roots", return_value={7}),
              patch.object(q, "terminate", return_value=True) as kill,
              patch.object(q.time, "sleep"),
              patch.object(q.subprocess, "Popen") as start):
            self.assertIn("正在启动", q.launch(restart=True))
            kill.assert_called_once_with(7)
            self.assertEqual(start.call_count, 1)
            cmd = start.call_args.args[0]
            self.assertEqual(cmd[1:4], ["/silent", "/box:"+q.BOX, str(q.QQ)])
            self.assertIn("--force-renderer-accessibility", cmd)

    def test_new_launch_returns_immediately_and_suppresses_duplicate_clicks(self):
        with (patch.object(q.Path,"is_file",return_value=True),
              patch.object(q,"pids",return_value=set()),patch.object(q,"running",return_value=False),
              patch.object(q,"windows",return_value=(None,None)),patch.object(q,"current",return_value=False),
              patch.object(q.time,"monotonic",return_value=100),patch.object(q.time,"sleep") as wait,
              patch.object(q.subprocess,"Popen") as start):
            self.assertIn("正在启动",q.launch())
            self.assertTrue(q.missing_status(set())["starting"])
            self.assertIn("正在等待",q.launch())
            start.assert_called_once()
            wait.assert_not_called()
            with patch.object(q.time,"monotonic",return_value=113):
                status=q.missing_status(set())
                self.assertFalse(status["starting"])
                self.assertTrue(status["startTimedOut"])

    def test_preview_clears_pending_launch_as_soon_as_the_window_is_embedded(self):
        q._starting_until=112
        with patch.object(q.main,"preview",return_value=True),patch.object(q,"sync_call"):
            self.assertTrue(q.preview([0,0,900,700,1000]))
        self.assertEqual(q._starting_until,0)

    def test_failed_termination_never_duplicates_qq(self):
        with (patch.object(q.Path, "is_file", return_value=True),
              patch.object(q, "pids", return_value={7}),
              patch.object(q, "running", return_value=True),
              patch.object(q, "current", return_value=False),
              patch.object(q, "windows", return_value=(None, None)),
              patch.object(q, "minimized", return_value=None),
              patch.object(q, "qq_roots", return_value={7}),
              patch.object(q, "terminate", return_value=False),
              patch.object(q.subprocess, "Popen") as start):
            with self.assertRaises(RuntimeError):
                q.launch(restart=True)
            start.assert_not_called()

    def test_studio_refuses_restart_while_small_qq_uses_the_microphone(self):
        mic=Mock(flow=1)
        bridge=SimpleNamespace(snapshot=Mock(return_value=({mic:{7}},{})))
        from bridge import require
        bridge.require=require
        with (patch.object(studio,"engine",SimpleNamespace(names=(),pending=lambda:False),create=True),
              patch.object(studio,"b",bridge,create=True),patch.object(q,"pids",return_value={7}),
              patch.object(q,"launch") as launch):
            with self.assertRaisesRegex(RuntimeError,"正在使用麦克风"):
                studio.action('restartSandbox',[False])
            launch.assert_not_called()

    def test_close_suspends_capture_until_user_opens_qq(self):
        with (patch.object(q,"_capture_suspended",False),patch.object(q,"pids",return_value={7}),
              patch.object(q,"qq_roots",return_value={7}),patch.object(q,"current",return_value=False),
              patch.object(q,"windows",return_value=(0,7)),patch.object(q,"gui") as gui,
              patch.object(q,"detach") as detach,patch.object(q.main,"preview") as preview):
            self.assertIn("请求关闭",q.close_application())
            self.assertFalse(q.preview([0,0,100,100,100],{7}))
            gui.PostMessage.assert_called_once_with(7,q.k.WM_CLOSE,0,0)
            detach.assert_called_once()
            preview.assert_not_called()
            gui.IsIconic.return_value=False
            with patch.object(q,"dependencies",return_value={"qq":True,"sandboxie":True}):
                q.launch()
            self.assertFalse(q._capture_suspended)

    def test_force_close_rechecks_sandbox_membership_before_stopping(self):
        with (patch.object(q,"_capture_suspended",False),patch.object(q,"pids",side_effect=[{7},set(),set()]),
              patch.object(q,"qq_roots",side_effect=[{7},set()]),patch.object(q,"current",return_value=False),
              patch.object(q,"windows",return_value=(0,None)),patch.object(q,"release"),
              patch.object(q,"terminate") as terminate):
            self.assertIn("已关闭",q.close_application(force=True))
            terminate.assert_not_called()
