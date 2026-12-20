import unittest
from unittest.mock import patch

import window_workspace as workspace


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.workarea = workspace.NativeWorkspace.__new__(workspace.NativeWorkspace)
        self.workarea.host = 1
        self.workarea.hwnd = 2
        self.workarea.rect = None
        self.workarea.shown = None
        self.workarea.shape = None

    def test_native_container_is_an_unowned_popup(self):
        with patch.object(workspace, "gui") as gui:
            gui.IsWindow.return_value = False
            gui.CreateWindowEx.return_value = 2
            self.workarea._pump(workspace.Future())
        args = gui.CreateWindowEx.call_args.args
        self.assertTrue(args[3] & workspace.k.WS_POPUP)
        self.assertFalse(args[3] & workspace.k.WS_CHILD)
        self.assertEqual(args[8], 0)

    def test_workspace_clips_and_follows_the_foreground_main_window(self):
        with patch.object(workspace, "gui") as gui, patch.object(self.workarea,"_clip_to_children",return_value=True):
            gui.IsIconic.return_value = False
            gui.IsWindowVisible.return_value = True
            gui.GetClientRect.return_value = (0, 0, 800, 500)
            gui.ClientToScreen.return_value = (116, 280)
            gui.GetForegroundWindow.return_value = 1
            self.assertEqual(self.workarea.show([20,100,1000,600,1000]), [0,0,784,420,784])
            self.workarea._sync()
            gui.SetWindowPos.assert_called_once_with(2, workspace.k.HWND_TOP, 116, 280, 784, 420,
                                                     workspace.k.SWP_NOACTIVATE|workspace.k.SWP_SHOWWINDOW)
            self.workarea._sync()
            self.assertEqual(gui.SetWindowPos.call_count, 1)
            gui.GetForegroundWindow.return_value = 2
            self.workarea._sync()
            self.assertEqual(gui.SetWindowPos.call_count, 2)
            gui.GetForegroundWindow.return_value = 99
            self.workarea._sync()
            gui.ShowWindow.assert_called_once_with(2, workspace.k.SW_HIDE)

    def test_empty_or_invalid_area_is_never_shown(self):
        with patch.object(workspace, "gui") as gui:
            gui.GetClientRect.return_value = (0, 0, 800, 500)
            self.assertIsNone(self.workarea.show([0, 600, 800, 200, 800]))
            with self.assertRaises(RuntimeError):
                self.workarea.show([0,0,float('inf'),200,800])
            gui.SetWindowPos.assert_not_called()
