import unittest
from unittest.mock import patch

import window_workspace as workspace


class WorkspaceTests(unittest.TestCase):
    def test_native_container_clips_to_the_web_work_area(self):
        with patch.object(workspace,"gui") as gui:
            gui.CreateWindowEx.return_value=2
            gui.GetClientRect.return_value=(0,0,800,500)
            workarea=workspace.NativeWorkspace(1)
            self.assertEqual(workarea.show([20,100,1000,600,1000]),[0,0,784,420,784])
            gui.SetWindowPos.assert_called_once_with(2,workspace.k.HWND_TOP,16,80,784,420,
                                                     workspace.k.SWP_NOACTIVATE|workspace.k.SWP_SHOWWINDOW)
            workarea.show([20,100,1000,600,1000])
            self.assertEqual(gui.SetWindowPos.call_count,1)
            workarea.hide()
            gui.ShowWindow.assert_called_once_with(2,workspace.k.SW_HIDE)

    def test_empty_or_invalid_area_is_never_shown(self):
        with patch.object(workspace,"gui") as gui:
            gui.GetClientRect.return_value=(0,0,800,500)
            workarea=workspace.NativeWorkspace(1)
            self.assertIsNone(workarea.show([0,600,800,200,800]))
            with self.assertRaises(RuntimeError):
                workarea.show([0,0,float('inf'),200,800])
            gui.SetWindowPos.assert_not_called()
