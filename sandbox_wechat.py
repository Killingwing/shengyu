"""Run the installed WeChat client in its own Sandboxie profile."""
import os
from pathlib import Path
import subprocess
import time

import psutil
import win32con as k
import win32gui as gui
import win32process

from sandbox_qq import Dock, _find_start, _from_command_dir, _registry_install_entries

BOX = "ShengyuWeChat"
NAMES = {"weixin.exe", "wechat.exe"}
WINDOW_PREFIX = f"sandbox:{BOX}:".casefold()
surface = None
starting_until = 0
suspended = False
docked = {}
fit_workspace = False


def executable():
    override = os.environ.get("SHENGYU_WECHAT_EXE")
    if override:
        path = Path(override)
        if path.name.lower() in NAMES and path.is_file():
            return path
    for proc in psutil.process_iter(["name", "exe"]):
        if (proc.info.get("name") or "").lower() in NAMES and proc.info.get("exe"):
            path = Path(proc.info["exe"])
            if path.is_file():
                return path
    for name, location, command in _registry_install_entries():
        if name.lower().strip() not in {"微信", "wechat", "weixin"}:
            continue
        for name in ("Weixin.exe", "WeChat.exe"):
            path = Path(location) / name
            if location and path.is_file():
                return path
            path = _from_command_dir(command, name)
            if path:
                return path
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if not os.environ.get(env):
            continue
        for app in ("Weixin", "WeChat"):
            path = Path(os.environ[env]) / "Tencent" / app / f"{app}.exe"
            if path.is_file():
                return path
    return None


def config(*args):
    ini = _find_start().with_name("SbieIni.exe")
    try:
        result = subprocess.run([str(ini), *args], check=True, capture_output=True, timeout=4,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("无法读取或修改微信沙箱，请检查 Sandboxie Plus 和权限。") from exc
    return {line.strip().casefold() for line in result.stdout.decode("mbcs", errors="replace").splitlines()}


def required_rules():
    files = {r"%AppData%\Tencent\xwechat", r"%AppData%\Tencent\WeChat", r"%AppData%\Tencent\Weixin",
             r"%Local AppData%\Tencent\xwechat", r"%Local AppData%\Tencent\WeChat",
             r"%Local AppData%\Tencent\Weixin", r"*\xwechat_files", r"*\WeChat Files"}
    keys = {r"HKEY_CURRENT_USER\Software\Tencent\WeChat", r"HKEY_CURRENT_USER\Software\Tencent\Weixin",
            r"HKEY_CURRENT_USER\Software\Tencent\xwechat"}
    return {"WriteFilePath": files, "WriteKeyPath": keys}


def configured():
    return ("y" in config("query", BOX, "Enabled") and all(
        {value.casefold() for value in values} <= config("query", BOX, key)
        for key, values in required_rules().items()
    ))


def configure():
    if configured():
        configure_compatibility()
        return
    if config("query", BOX, "*"):
        raise RuntimeError("已存在同名沙箱，但微信登录隔离规则不完整。请在 Sandboxie 中核对该沙箱。")
    # Enable the box only after all profile rules have been written.
    config("set", BOX, "Enabled", "n")
    for key, values in required_rules().items():
        for value in sorted(values):
            config("append", BOX, key, value)
    config("set", BOX, "AutoDelete", "n")
    config("set", BOX, "Enabled", "y")
    if not configured():
        raise RuntimeError("未能确认微信沙箱的登录隔离规则。")
    configure_compatibility()


def configure_compatibility():
    if config("query", BOX, "AutoRecover") != {"n"}:
        config("set", BOX, "AutoRecover", "n")
    border = "#00FFFF,off,6"
    if config("query", BOX, "BorderColor") != {border.casefold()}:
        config("set", BOX, "BorderColor", border)
    image = "chrome,WeChatAppEx.exe"
    if image.casefold() not in config("query", BOX, "SpecialImage"):
        config("append", BOX, "SpecialImage", image)


def disable_manager_autostart():
    config("set", "UserSettings_", "SbieCtrl_EnableAutoStart", "n")


def dependencies():
    sb = _find_start()
    return {"wechat": executable() is not None, "sandboxie": sb.is_file() and sb.with_name("SbieIni.exe").is_file()}


def members():
    if "y" not in config("query", BOX, "Enabled"):
        return set()
    try:
        result = subprocess.run([str(_find_start()), "/box:" + BOX, "/listpids"], check=True,
                                capture_output=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("暂时无法确认微信小号的进程。") from exc
    items = result.stdout.replace(b"\x00", b"").split()
    if not items or not all(item.isdigit() for item in items) or int(items[0]) != len(items)-1:
        raise RuntimeError("无法确认微信小号的进程。")
    return {int(item) for item in items[1:]}


def pids():
    answer = set()
    for pid in members():
        try:
            if psutil.Process(pid).name().lower() in NAMES:
                answer.add(pid)
        except psutil.NoSuchProcess:
            pass
    return answer


def require_single_audio_instance(name, processes):
    peers={pid for pid,(exe,_) in processes.items() if exe==name}
    if len([pid for pid in peers if processes[pid][1] not in peers]) > 1:
        raise RuntimeError("同时打开了多个微信实例。请先退出其他微信，再接入语音房间。")


class WeChatDock(Dock):
    def accepts(self, h):
        return gui.GetClassName(h).casefold().startswith(WINDOW_PREFIX)


def windows(ids, hidden=False):
    result = []
    def visit(h, _):
        if win32process.GetWindowThreadProcessId(h)[1] not in ids or not gui.GetClassName(h).casefold().startswith(WINDOW_PREFIX):
            return
        if not hidden and not gui.IsWindowVisible(h):
            return
        left, top, right, bottom = gui.GetWindowRect(h)
        if gui.GetWindowText(h) and (gui.IsIconic(h) or (right-left >= 200 and bottom-top >= 180)):
            result.append(h)
    if ids:
        gui.EnumWindows(visit, None)
    return result


def launch():
    global starting_until, suspended
    path = executable()
    if not path or not dependencies()["sandboxie"]:
        raise RuntimeError("请先安装官方微信和 Sandboxie Plus。")
    configure()
    suspended = False
    ids = pids()
    if ids:
        if not docked:
            candidates = windows(ids, hidden=True)
            if candidates:
                gui.ShowWindow(candidates[0], k.SW_RESTORE)
            else:
                return "微信小号在后台。请先关闭应用，再重新打开。"
        return "微信小号已运行。"
    if time.monotonic() < starting_until:
        return "正在等待小号窗口出现…"
    start = _find_start()
    subprocess.Popen([str(start), "/box:" + BOX, "/silent", str(path)], cwd=path.parent)
    starting_until = time.monotonic() + 15
    return "正在启动微信小号，请在微信窗口扫码。"


def preview_workspace(bounds):
    global starting_until
    ids = pids()
    if suspended or surface is None:
        return {"visible": False, "running": bool(ids), "suspended": suspended}
    for h, item in list(docked.items()):
        if not item.current() or item.dock[1] not in ids:
            item.release()
            del docked[h]
    candidates = windows(ids)
    if docked or candidates:
        box = surface.show(bounds)
        if box:
            for h in reversed(candidates):
                docked.setdefault(h, WeChatDock())
            primary = max(docked, key=lambda h: window_area(h))
            for h, item in list(docked.items()):
                if not item.preview(box, call=(surface.hwnd, h), workspace=surface.hwnd,
                                    fit=fit_workspace if h == primary else False):
                    del docked[h]
    if not docked:
        surface.hide()
    else:
        starting_until = 0
    return {"visible": bool(docked), "running": bool(ids), "starting": time.monotonic() < starting_until,
            "startTimedOut": bool(starting_until) and time.monotonic() >= starting_until,
            "collapsed": any(item.collapsed for item in docked.values()), "fitted": fit_workspace}


def window_area(hwnd):
    if not gui.IsWindow(hwnd):
        return 0
    try:
        left, top, right, bottom = gui.GetWindowRect(hwnd)
        return (right-left)*(bottom-top)
    except gui.error:
        if not gui.IsWindow(hwnd):
            return 0
        raise


def resize_workspace(fit):
    global fit_workspace
    fit_workspace = fit
    restore()


def restore():
    for item in docked.values():
        item.restore()


def detach():
    for item in docked.values():
        item.detach()
    if surface is not None:
        surface.hide()


def release():
    for item in docked.values():
        item.release()
    docked.clear()
    if surface is not None:
        surface.hide()


def running_on_exit():
    if not _find_start().with_name("SbieIni.exe").is_file():
        return False
    if pids():
        return True
    if time.monotonic() < starting_until:
        raise RuntimeError("微信小号正在启动，请等窗口出现后再退出。")
    return False


def close_on_exit():
    close_application()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not pids():
            return
        time.sleep(.15)
    result = subprocess.run([str(_find_start()), "/silent", "/box:" + BOX, "/terminate"],
                            timeout=5, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode or pids():
        raise RuntimeError("微信小号仍在后台，请在小号页关闭后再退出。")


def close_application(force=False):
    global suspended, starting_until
    ids = pids()
    suspended = True
    starting_until = 0
    if force:
        for pid in ids:
            try:
                proc = psutil.Process(pid)
                if proc.name().lower() in NAMES and pid in pids():
                    proc.terminate()
            except psutil.NoSuchProcess:
                continue
        release()
        return "已请求结束微信小号后台进程。"
    handles = set(windows(ids, hidden=True)) | {h for h, item in docked.items() if item.current() and item.dock[1] in ids}
    try:
        for h in handles:
            if gui.IsWindow(h) and win32process.GetWindowThreadProcessId(h)[1] in ids:
                gui.PostMessage(h, k.WM_CLOSE, 0, 0)
    finally:
        detach()
    return "已请求关闭微信小号。"
