"""Only launch the installed QQ through the dedicated Sandboxie box."""
import os
import ctypes
import re
import subprocess
from pathlib import Path
import time
import win32con as k
import win32gui as gui
import win32process
import psutil

from window_workspace import set_parent

BOX = "ShengyuQQ"
_roots = None
_members = set()
_tag="ShengyuQQ.EmbeddedMain"
_starting_until = 0.0
_capture_suspended = False
surface = None
MAIN_TITLES = {"QQ", "QQ 登录", "QQ登录"}


def _registry_install_entries():
    """Yield (display name, install location, uninstall command) for installed apps."""
    import winreg
    sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                base = winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with base:
                for index in range(256):
                    try:
                        child = winreg.OpenKey(base, winreg.EnumKey(base, index))
                    except OSError:
                        break
                    with child:
                        values = {}
                        for name in ("DisplayName", "InstallLocation", "UninstallString"):
                            try:
                                value, kind = winreg.QueryValueEx(child, name)
                                values[name] = value if isinstance(value, str) else ""
                            except OSError:
                                values[name] = ""
                        if values["DisplayName"]:
                            yield values["DisplayName"], values["InstallLocation"], values["UninstallString"]


def _from_command_dir(command, executable):
    text = command.strip()
    if not text:
        return None
    match = re.match(r'^"([^"]+)"|^(\S+\.exe)', text, re.I)
    raw = (match.group(1) or match.group(2)) if match else text.split(" -")[0].strip('"')
    try:
        candidate = Path(raw).parent / executable
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def _find_start():
    """Find Sandboxie-Plus without assuming the system drive or Program Files path."""
    override = os.environ.get("SHENGYU_SANDBOXIE_START", "").strip()
    if override and Path(override).is_file():
        return Path(override)
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            candidate = Path(base) / "Sandboxie-Plus" / "Start.exe"
            if candidate.is_file():
                return candidate
    for name, location, command in _registry_install_entries():
        if "sandboxie-plus" not in name.lower():
            continue
        candidates = []
        if location:
            candidates.append(Path(location) / "Start.exe")
        parsed = _from_command_dir(command, "Start.exe")
        if parsed:
            candidates.append(parsed)
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    return Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Sandboxie-Plus" / "Start.exe"


def _find_qq():
    """Locate the installed QQNT executable; never launch desktop QQ from here."""
    override = os.environ.get("SHENGYU_QQ_EXE", "").strip()
    if override and Path(override).is_file():
        return Path(override)
    # A currently running QQ is the most reliable hint for custom drives/folders.
    try:
        for proc in psutil.process_iter(["name", "exe"]):
            if str(proc.info.get("name") or "").lower() == "qq.exe" and proc.info.get("exe"):
                candidate = Path(proc.info["exe"])
                if candidate.is_file():
                    return candidate
    except (psutil.Error, OSError):
        pass
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramW6432")):
        if not base:
            continue
        for relative in (Path("Tencent") / "QQNT" / "QQ.exe", Path("Tencent") / "QQ" / "Bin" / "QQ.exe"):
            candidate = Path(base) / relative
            if candidate.is_file():
                return candidate
    for name, location, command in _registry_install_entries():
        if name.strip().lower() not in {"qq", "腾讯qq", "tencent qq"}:
            continue
        if location and (Path(location) / "QQ.exe").is_file():
            return Path(location) / "QQ.exe"
        parsed = _from_command_dir(command, "QQ.exe")
        if parsed:
            return parsed
    return Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tencent" / "QQNT" / "QQ.exe"


START = _find_start()
QQ = _find_qq()


def dependencies():
    global START, QQ
    if not START.is_file():
        START = _find_start()
    if not QQ.is_file():
        QQ = _find_qq()
    return {"qq": QQ.is_file(), "sandboxie": START.is_file()}


def marked(h):
    return ctypes.windll.user32.GetPropW(ctypes.c_void_p(h),_tag)==1


def members(roots, refresh=False):
    global _roots, _members
    if refresh or roots != _roots:
        _members = pids() if roots else set()
        _roots = roots
    return _members


def pids():
    if not START.is_file():
        return set()
    result = subprocess.run([str(START), "/box:"+BOX, "/listpids"],
                            capture_output=True,timeout=6,creationflags=subprocess.CREATE_NO_WINDOW)
    raw = result.stdout.replace(b"\x00",b"").split()
    return {int(v) for v in raw[1:] if v.isdigit()}


def windows(ids=None,hidden=False):
    if ids is None:
        ids=pids()
    boxes=[]
    hosts=[]
    def visit(h,_):
        if bool(gui.IsWindowVisible(h))==hidden:
            return
        pid=win32process.GetWindowThreadProcessId(h)[1]
        if pid==os.getpid() and gui.GetWindowText(h).startswith("声屿"):
            hosts.append(h)
        elif pid in ids and gui.GetClassName(h)==f"Sandbox:{BOX}:Chrome_WidgetWin_1":
            try:
                if Path(psutil.Process(pid).exe())==QQ:
                    if hidden:
                        x,y,r,b=gui.GetWindowRect(h)
                        if gui.GetParent(h) or r-x<300 or b-y<280:
                            return
                    if not gui.IsIconic(h):
                        x,y,r,b=gui.GetWindowRect(h)
                        if r-x<300 or b-y<280:
                            return
                    if gui.GetWindowText(h) in MAIN_TITLES and not gui.GetParent(h):
                        boxes.append(h)
            except psutil.Error:
                pass
    gui.EnumWindows(visit,None)
    if hidden:
        boxes=[h for h in boxes if marked(h)]
    return (hosts[0] if hosts else None,boxes[0] if boxes and (not hidden or len(boxes)==1) else None)


def minimized(ids=None):
    """Visible, taskbar-minimized small-QQ main window (not yet embedded)."""
    if ids is None:
        ids=pids()
    found=[]
    def visit(h,_):
        if not gui.IsWindowVisible(h) or not gui.IsIconic(h):
            return
        pid=win32process.GetWindowThreadProcessId(h)[1]
        if pid not in ids or gui.GetClassName(h)!=f"Sandbox:{BOX}:Chrome_WidgetWin_1":
            return
        try:
            if Path(psutil.Process(pid).exe())!=QQ:
                return
        except psutil.Error:
            return
        if not gui.GetParent(h) and gui.GetWindowText(h) in MAIN_TITLES:
            found.append(h)
    gui.EnumWindows(visit,None)
    return found[0] if found else None


def qq_roots(ids=None):
    """Root processes of the sandbox QQ tree(s), ignoring helper processes."""
    ids=pids() if ids is None else set(ids)
    owned=set()
    for pid in ids:
        try:
            if Path(psutil.Process(pid).exe())==QQ:
                owned.add(pid)
        except psutil.Error:
            continue
    roots=set()
    for pid in owned:
        try:
            parent=psutil.Process(pid).ppid()
        except psutil.Error:
            continue
        if parent not in owned:
            roots.add(pid)
    return roots


def terminate(root):
    """Stop one windowless/hung small-QQ tree. Never used for the desktop QQ."""
    subprocess.run(["taskkill","/PID",str(root),"/T","/F"],capture_output=True,
                   timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
    until=time.monotonic()+2.5
    while time.monotonic()<until:
        try:
            psutil.Process(root)
        except psutil.NoSuchProcess:
            return True
        except psutil.Error:
            return False
        time.sleep(.1)
    return False


class WindowlessQQ(RuntimeError):
    pass


# Keep the original style and placement until the native child is released.
class Dock:
    dock=None
    parked=False
    collapsed=False
    layout=None
    min_width=0
    min_height=0
    in_workspace=False
    original_owner=0


    def accepts(self,h):
        return gui.GetClassName(h)==f"Sandbox:{BOX}:Chrome_WidgetWin_1"

    def current(self):
        if not self.dock:
            return False
        h,pid,host,*_=self.dock
        return (gui.IsWindow(h) and win32process.GetWindowThreadProcessId(h)[1]==pid
                and self.accepts(h) and gui.GetParent(h)==host)


    def detach(self):
        if self.current() and not self.parked:
            self.parked=True
            gui.ShowWindow(self.dock[0],k.SW_HIDE)


    def release(self,minimize=True):
        if self.current():
            h,pid,host,style,rect=self.dock
            gui.ShowWindow(h,k.SW_HIDE)
            (set_parent if self.in_workspace else gui.SetParent)(h,0)
            gui.SetWindowLong(h,k.GWL_STYLE,style & ~k.WS_VISIBLE)
            if (self.original_owner and gui.IsWindow(self.original_owner)
                    and win32process.GetWindowThreadProcessId(self.original_owner)[1]==pid):
                gui.SetWindowLong(h,k.GWL_HWNDPARENT,self.original_owner)
            x,y,right,bottom=rect
            gui.SetWindowPos(h,0,x,y,right-x,bottom-y,0x34)
            if minimize:
                gui.ShowWindow(h,k.SW_SHOWMINNOACTIVE)
        self.dock=None
        self.parked=False


    def preview(self,bounds,ids=None,call=None,workspace=None,candidate=None,fit=None):
        if not self.current():
            self.dock=None
            host,h=call or candidate or windows(ids)
            if not host or not h:
                return False
            owner=gui.GetParent(h)
            if owner and (not call or gui.GetWindowLong(h,k.GWL_STYLE)&k.WS_CHILD):
                return False
            self.in_workspace=workspace is not None
            parent_window=set_parent if self.in_workspace else gui.SetParent
            if workspace is not None:
                host=workspace
            if gui.IsIconic(h):
                gui.ShowWindow(h,k.SW_SHOWNOACTIVATE)
            pid=win32process.GetWindowThreadProcessId(h)[1]
            style=gui.GetWindowLong(h,k.GWL_STYLE)
            rect=gui.GetWindowRect(h)
            gui.ShowWindow(h,k.SW_HIDE)
            try:
                gui.SetWindowLong(h,k.GWL_STYLE,(style & 0x7fffffff & ~k.WS_VISIBLE)|k.WS_CHILD)
                parent_window(h,host)
                if gui.GetParent(h)!=host:
                    raise RuntimeError("窗口嵌入失败")
            except Exception:
                if gui.GetParent(h)==host:
                    parent_window(h,0)
                gui.SetWindowLong(h,k.GWL_STYLE,style)
                if owner and gui.IsWindow(owner):
                    gui.SetWindowLong(h,k.GWL_HWNDPARENT,owner)
                gui.ShowWindow(h,k.SW_SHOWNOACTIVATE)
                raise
            self.dock=(h,pid,host,style,rect)
            self.original_owner=owner
            self.layout=None
            self.workspace_size=rect[2]-rect[0],rect[3]-rect[1]
            self.placed_size=None
            self.fitted=False
            self.collapsed=False
            self.min_width=self.min_height=0
            if not call:
                ctypes.windll.user32.SetPropW(ctypes.c_void_p(h),_tag,1)
            self.parked=True
        h,pid,host,style,rect=self.dock
        if gui.IsIconic(h):
            self.collapsed=True
            self.detach()
        if bounds is None or self.collapsed:
            self.detach()
            return True
        if not self.parked and not gui.GetWindowLong(h,k.GWL_STYLE)&k.WS_VISIBLE:
            self.release(minimize=False)
            return False
        if gui.IsIconic(host):
            return True
        x,y,width,height,view=map(float,bounds)
        ratio=1 if self.in_workspace else gui.GetClientRect(host)[2]/max(view,1)
        x,y,width,height=[round(v*ratio) for v in (x,y,width,height)]
        if min(width,height)<=0:
            return True
        cw,ch=(width,height) if self.in_workspace else gui.GetClientRect(host)[2:]
        edge=8
        # The automatic size is fitted to the current host. Remember that
        # fitted size (not the unfitted CSS width) so narrowing the host
        # shrinks the dock and widening it gives the space back, while a
        # size the user dragged manually still differs and is preserved.
        autoW=min(max(1,cw-edge),max(width,self.min_width))
        autoH=min(max(1,ch-edge),max(height,self.min_height))
        if not self.layout:
            if self.in_workspace or call or not style & k.WS_THICKFRAME:
                width0=min(width,rect[2]-rect[0])
                height0=min(height,rect[3]-rect[1])
            else:
                width0,height0=width,height
            left=x+(width-width0)//2
            top=y+(height-height0)//2
            if self.in_workspace and fit is None:
                original_left,original_top=gui.ScreenToClient(host,rect[:2])
                if 0<=original_left<width and 0<=original_top<height:
                    left,top=original_left,original_top
        else:
            # Preserve the user's moves and resizes relative to the panel.
            a,b,c,d=gui.GetWindowRect(h)
            left,top=gui.ScreenToClient(host,(a,b))
            ox,oy,ow,oh=self.layout
            width0,height0=c-a,d-b
            if not self.in_workspace and not call and style & k.WS_THICKFRAME:
                if abs(width0-ow)<3: width0=autoW
                if abs(height0-oh)<3: height0=autoH
            left=x+max(0,min(left-ox,width-width0))
            top=y+max(0,min(top-oy,height-height0))
            if fit is None and not self.parked and (left,top,width0,height0)==(*gui.ScreenToClient(host,(a,b)),c-a,d-b):
                self.layout=(x,y,autoW,autoH)
                return True
        if fit is not None:
            if not fit and not self.fitted and self.layout and (width0,height0)!=self.placed_size:
                self.workspace_size=width0,height0
            width0,height0=(width-2*edge,height-2*edge) if fit else self.workspace_size
            if fit or self.fitted or not self.layout:
                left=x+max(0,(width-width0)//2)
                top=y+max(0,(height-height0)//2)
            self.fitted=fit
        # WebView CSS pixels can be slightly larger than this process's
        # logical Win32 client area under display scaling. Clamp the native
        # child to the real client rect so its bottom/right never get clipped
        # outside the 声屿 window, including when tabs or alerts wrap.
        # Chromium/QQ can enforce a minimum size larger than the request
        # (main window here: about 820x580 logical pixels). Learn that real
        # minimum and move the window up/left instead of asking for a size
        # Windows silently ignores.
        width0=min(max(1,cw-edge),max(width0,self.min_width))
        height0=min(max(1,ch-edge),max(height0,self.min_height))
        # QQ enforces its own minimum height. If the browser layout leaves
        # less room than that (narrow hosts wrap the toolbar and push the
        # placeholder down), grow the host instead of sliding QQ up over
        # the tabs. This is a dynamic minimum only while a native window is
        # docked; other pages can still be made compact freely.
        need=top+height0+edge
        # The default layout already exceeds the logical client height by a
        # few pixels under display scaling; don't grow for that harmless slack.
        if not self.in_workspace and need>ch+16 and gui.GetWindowPlacement(host)[1]!=k.SW_SHOWMAXIMIZED:
            hr=gui.GetWindowRect(host)
            gui.SetWindowPos(host,0,hr[0],hr[1],hr[2]-hr[0],hr[3]-hr[1]+need-ch,
                             k.SWP_NOZORDER|k.SWP_NOACTIVATE)
            cw,ch=gui.GetClientRect(host)[2:]
        left=max(0,min(left,max(0,cw-edge-width0)))
        top=max(0,min(top,max(0,ch-edge-height0)))
        if fit is not None and not self.parked and (left,top,width0,height0)==(
                *gui.ScreenToClient(host,(a,b)),c-a,d-b):
            return True
        flags=k.SWP_NOACTIVATE
        flags |= k.SWP_SHOWWINDOW|k.SWP_FRAMECHANGED if self.parked else k.SWP_NOZORDER
        gui.SetWindowPos(h,k.HWND_TOP,left,top,width0,height0,flags)
        x1,y1,x2,y2=gui.GetWindowRect(h)
        aw,ah=x2-x1,y2-y1
        if aw>width0 or ah>height0:
            self.min_width=max(self.min_width,aw)
            self.min_height=max(self.min_height,ah)
            left=max(0,min(left,max(0,cw-edge-aw)))
            top=max(0,min(top,max(0,ch-edge-ah)))
            gui.SetWindowPos(h,k.HWND_TOP,left,top,aw,ah,flags)
        self.layout=(x,y,autoW,autoH)
        self.placed_size=aw,ah
        self.parked=False
        return True

    def move(self,dx,dy,view,resize):
        if not self.layout or self.collapsed or self.parked:
            return
        h,_,host,*_=self.dock
        cw,ch=gui.GetClientRect(host)[2:]
        edge=8
        ratio=cw/max(1,view)
        x,y,width,height=self.layout
        a,b,c,d=gui.GetWindowRect(h)
        left,top=gui.ScreenToClient(host,(a,b))
        w,hgt=c-a,d-b
        if resize:
            maxw=max(1,cw-edge-left)
            maxh=max(1,ch-edge-top)
            w=min(maxw,max(min(maxw,round(320*ratio)),w+round(dx*ratio)))
            hgt=min(maxh,max(min(maxh,round(240*ratio)),hgt+round(dy*ratio)))
        else:
            left=max(0,min(max(0,cw-edge-w),left+round(dx*ratio)))
            top=max(0,min(max(0,ch-edge-hgt),top+round(dy*ratio)))
        gui.SetWindowPos(h,k.HWND_TOP,left,top,w,hgt,k.SWP_NOACTIVATE)

    def restore(self):
        if self.current():
            h=self.dock[0]
            self.collapsed=False
            if gui.IsIconic(h):
                gui.ShowWindow(h,k.SW_RESTORE)
            if not self.parked:
                gui.BringWindowToTop(h)


main=Dock()
extras={}
current=main.current


def sync_call(bounds=None):
    if _capture_suspended or not current():
        return
    principal,pid,host,*_=main.dock
    def visit(h,_):
        if (gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1]==pid
                and gui.GetClassName(h)==f"Sandbox:{BOX}:Chrome_WidgetWin_1"
                and gui.GetParent(h) in (0,principal) and gui.GetWindowText(h)):
            a,b,c,d=gui.GetWindowRect(h)
            if c-a>=220 and d-b>=140:
                extras.setdefault(h,Dock())
    gui.EnumWindows(visit,None)
    for h,item in list(extras.items()):
        if item.dock and item.dock[1:3]!=(pid,host):
            item.release()
            del extras[h]
            continue
        if item.dock and not item.current():
            del extras[h]
            continue
        mount={"workspace":host} if surface is not None else {}
        if not item.preview(bounds,call=(host,h),**mount):
            del extras[h]


def preview(bounds,ids=None):
    global _starting_until
    if _capture_suspended:
        return False
    if surface is None:
        visible=main.preview(bounds,ids)
    else:
        candidate=windows(ids) if not current() else None
        if candidate is not None and not all(candidate):
            visible=False
        else:
            bounds=surface.show(bounds)
            if bounds is None:
                return False
            visible=main.preview(bounds,ids,workspace=surface.hwnd,candidate=candidate)
    if visible:
        _starting_until=0.0
        sync_call(bounds)
    else:
        if surface is not None:
            surface.hide()
        for item in extras.values():
            item.release()
        extras.clear()
    return visible


def preview_workspace(bounds):
    ids=None if current() else pids()
    if preview(bounds,ids) and current():
        tabs=[]
        for key,item in extras.items():
            if item.current():
                title=gui.GetWindowText(key)
                label=title if title in ("语音通话","设置","视频通话") else "窗口 "+str(len(tabs)+1)
                tabs.append([key,label,item.collapsed])
        return dict(visible=True,tabs=tabs,collapsed=main.collapsed)
    return missing_status(ids)


def detach():
    for item in extras.values():
        item.detach()
    main.detach()
    if surface is not None:
        surface.hide()


def release():
    for item in extras.values():
        item.release()
    extras.clear()
    main.release()
    if surface is not None:
        surface.hide()


def close_application(force=False):
    """Close only QQ processes in this adapter's sandbox, then stop docking."""
    global _capture_suspended,_starting_until
    ids=pids()
    roots=qq_roots(ids)
    hwnd=main.dock[0] if current() and main.dock[1] in ids else windows(ids)[1]
    _capture_suspended=True
    _starting_until=0.0
    if force:
        for root in roots:
            if root in qq_roots(pids()) and not terminate(root):
                raise RuntimeError("未能结束小号进程，请关闭 QQ 后重试。")
        release()
        if running(pids()):
            raise RuntimeError("QQ 小号仍在后台，请稍后重试。")
        return "小号 QQ 已关闭。"
    try:
        if hwnd:
            gui.PostMessage(hwnd,k.WM_CLOSE,0,0)
    finally:
        detach()
    return "已请求关闭小号 QQ。"


def running(ids):
    for pid in ids:
        try:
            if Path(psutil.Process(pid).exe())==QQ:
                return True
        except psutil.NoSuchProcess:
            continue
    return False


def missing_status(ids=None):
    folder=Path(os.environ.get("SystemDrive","C:")+"/Sandbox")/os.environ["USERNAME"]/BOX/"user/all/Microsoft/Windows/WER/ReportQueue"
    try:
        crashes=sum(time.time()-f.stat().st_mtime<300 for f in folder.glob("AppCrash_QQ.exe_*/Report.wer"))
    except OSError:
        crashes=0
    starting=time.monotonic()<_starting_until
    return dict(visible=False,running=running(pids() if ids is None else ids),crashes=crashes,suspended=_capture_suspended,
                starting=starting, startTimedOut=bool(_starting_until) and not starting)


def launch(focus=False,software=False,restart=False):
    global _starting_until,_capture_suspended
    if not all(dependencies().values()):
        raise RuntimeError("缺少 QQ 或独立环境，请检查安装。")
    _capture_suspended=False
    ids=pids()
    target=windows(ids)[1]
    if current() or (target and not gui.IsIconic(target)):
        return "小号窗口已就绪，可直接操作。"
    if time.monotonic()<_starting_until:
        return "正在等待小号窗口出现…"
    if running(ids):
        h=windows(ids,hidden=True)[1]
        if h:
            gui.ShowWindow(h,k.SW_SHOWNOACTIVATE)
            _starting_until=time.monotonic()+3
            return "已请求恢复小号窗口。"
        h=minimized(ids)
        if h:
            gui.ShowWindow(h,k.SW_RESTORE)
            if focus:
                try:
                    gui.SetForegroundWindow(h)
                except Exception:
                    pass
            _starting_until=time.monotonic()+3
            return "已请求恢复小号窗口，请稍候。"
        roots=qq_roots(ids)
        if not roots:
            raise RuntimeError("小号仍在运行，暂时无法确定主窗口。未重复启动。")
        if not restart:
            raise WindowlessQQ("小号仍在后台运行，暂时找不到窗口。确认没有通话后可重启小号。")
        for root in roots:
            if not terminate(root):
                raise RuntimeError("小号窗口已丢失，且未能关闭旧进程。请稍后重试。")
        until=time.monotonic()+2
        while time.monotonic()<until and running(pids()):
            time.sleep(.1)
        if running(pids()):
            raise RuntimeError("小号尚未完全退出，请稍后重试。")
    # Chromium only publishes its UI Automation descendants when renderer
    # accessibility is requested at startup; without this the small QQ shows
    # up as an opaque "Chrome Legacy Window" and outbound calls cannot find
    # its buttons.  This affects the sandbox profile only.
    cmd=[str(START),"/silent","/box:"+BOX,str(QQ),"--force-renderer-accessibility"]
    if software:
        cmd.append("--disable-gpu")
    subprocess.Popen(cmd,cwd=QQ.parent)
    _starting_until=time.monotonic()+12
    return "正在启动小号，请等待窗口出现…"
