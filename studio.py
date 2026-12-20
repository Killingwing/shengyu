"""WebView2 UI. Core Audio calls run on one dedicated MTA worker."""
from pathlib import Path
import os, sys, ctypes, threading, subprocess, time, json
from concurrent.futures import ThreadPoolExecutor

BASE=Path(__file__).resolve().parent
DATA=Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData'/'Local')/'Shengyu' if getattr(sys,'frozen',False) else BASE
LEGACY_ROBOT=(BASE.parent/'src'/'panel'/'server.py').is_file()
pool=ThreadPoolExecutor(1)
window_pool=ThreadPoolExecutor(1)
lock=threading.Lock()
closing=threading.Event()
update_lock=threading.Lock()
WINDOW_ADAPTERS={'qq':'sandbox_qq','wechat':'sandbox_wechat'}


def window_adapter(page):
    from importlib import import_module
    if not isinstance(page,str) or page not in WINDOW_ADAPTERS:
        raise RuntimeError("此页面没有接入窗口应用")
    return import_module(WINDOW_ADAPTERS[page])


def roots(state):
    return {p for p,(n,_) in state[1].items() if n=="qq.exe" and room.qq_root(state[1],p)==p}


def wechat_box(processes, refresh=False):
    import sandbox_wechat
    candidates=tuple(sorted(pid for pid,(name,_) in processes.items() if name in sandbox_wechat.NAMES))
    previous,when,ids=wechat_box.cache
    if candidates!=previous or refresh or time.monotonic()-when>=2:
        try:
            ids=sandbox_wechat.pids() & set(candidates) if candidates else set()
        except RuntimeError:
            ids=set()
        wechat_box.cache=(candidates,time.monotonic(),ids)
    roots=[(pid,processes[pid][0]) for pid in ids if room.manual_process_root(processes,pid,processes[pid][0])==pid]
    return ids,roots[0] if len(roots)==1 else None


wechat_box.cache=((),0,set())


def init():
    global room,b,w,engine,proof,pages
    import room, bridge as b, wasapi as w
    from addon_pages import Pages
    DATA.mkdir(parents=True,exist_ok=True)
    engine=room.Room(DATA)
    pages=Pages(DATA/'.pages.json',LEGACY_ROBOT)
    proof=None


def account(op):
    if not LEGACY_ROBOT:
        raise RuntimeError("此安装未接入旧机器人。")
    if str(BASE.parent) not in sys.path:
        sys.path.append(str(BASE.parent))
    from src.panel import server as panel
    from urllib.parse import urlparse
    shell=panel.NAPCAT_SHELL.resolve()
    if not all(x.resolve().is_relative_to(BASE.parent) for x in
               (shell,panel.NAPCAT_USERDATA,panel.QQ_PROFILE,panel.QQ_APPDATA,panel.QQ_LOCALAPPDATA)):
        raise RuntimeError("小号环境路径异常，已停止")
    if not panel.NAPCAT_EXE.resolve().is_relative_to(shell):
        raise RuntimeError("未找到独立的 NapCat 客户端")
    port=urlparse(panel._webui()[0]).port
    running=panel._port_open(port)
    if not running:
        if op=='login' and not panel._napcat_main_pid():
            if not panel.start_napcat().get("ok"):
                raise RuntimeError("小号环境启动失败，请检查原机器人面板")
        return dict(wait=True,message="正在等待 NapCat 启动…")
    # Only contact the project's own local service, never a different QQ.
    import psutil
    owners={x.pid for x in psutil.net_connections(kind="tcp") if x.status=="LISTEN" and x.laddr.port==port}
    if not owners or not all(pid and Path(psutil.Process(pid).exe()).resolve().is_relative_to(shell) for pid in owners):
        raise RuntimeError("未能确认是本项目的 NapCat 服务，已停止")
    status=panel.napcat_login_state()
    if status.get("isLogin") and not status.get("isOffline"):
        return dict(message="NapCat 已登录，可读取好友和群。语音拨号尚未接入。",online=True)
    if op=='check' or status.get("error"):
        return dict(wait=True,message="等待手机确认登录…")
    qr=panel.napcat_qrcode(refresh=True)
    url=qr.get("url","")
    if urlparse(url).hostname!="txz.qq.com" or not url.startswith("https://"):
        return dict(wait=True,message="登录二维码尚未就绪，请稍候。")
    image=panel._qr_png(url)
    if not image:
        raise RuntimeError("无法生成二维码，请使用原机器人面板扫码")
    return dict(qr=image,wait=True,message="请用手机 QQ 小号扫码，并核对登录账号。")


def action(op,args):
    global proof
    if op=='previewWorkspace':
        return window_adapter(args[0]).preview_workspace(args[1])
    if op=='hideWorkspace':
        window_adapter(args[0]).detach()
        return {}
    if op=='closeApplication':
        adapter=window_adapter(args[0] if args else None)
        b.require(not engine.names and not engine.pending(),"请先结束通话并离开房间")
        ids=adapter.pids()
        sessions,_=b.snapshot()
        b.require(not any(d.flow and ids & owners for d,owners in sessions.items()),"应用正在使用麦克风，请先结束通话")
        message=window_pool.submit(adapter.close_application,len(args)>1 and args[1] is True).result(timeout=10)
        return dict(message=message)
    if op in ('addPage','closePage'):
        page=args[0]
        if op=='closePage' and isinstance(page,str) and page in WINDOW_ADAPTERS:
            window_pool.submit(window_adapter(page).detach)
        return dict(pages=pages.set_open(page,op=='addPage'))
    if op in ('wechatDependencies','launchWechat','restoreWechat','resizeWechat','quietSandboxie'):
        import sandbox_wechat
        if op=='wechatDependencies':
            return sandbox_wechat.dependencies()
        if op=='quietSandboxie':
            sandbox_wechat.disable_manager_autostart()
            return dict(message='已关闭管理器自动弹出。如果托盘已有图标，可右键退出管理器。')
        if op=='resizeWechat':
            window_pool.submit(sandbox_wechat.resize_workspace,args==[True]).result()
            return {}
        if op=='restoreWechat':
            window_pool.submit(sandbox_wechat.restore)
            return {}
        b.require(not (set(engine.names) & sandbox_wechat.NAMES),"请先结束微信通话并离开房间")
        return dict(message=window_pool.submit(sandbox_wechat.launch).result(timeout=20))
    if op=='qqDependencies':
        import sandbox_qq
        return sandbox_qq.dependencies()
    if op=='openDependency':
        import webbrowser
        from addon_pages import download_url
        if not webbrowser.open(download_url(args[0] if args else None)):
            raise RuntimeError("无法打开默认浏览器")
        return {}
    if op=='openRelease':
        import updates, webbrowser
        if updates.REPOSITORY:
            webbrowser.open(f'https://github.com/{updates.REPOSITORY}/releases/latest')
        return {}
    if op=='soundSettings':
        os.startfile("ms-settings:sound")
        return {}
    if op=='leave':
        engine.leave()
    if op=='monitor':
        engine.set_monitor(args[0] if args else None)
    if op in ('login','qr','check'):
        b.require(not engine.names and not engine.pending(),"请先离开房间")
        if op=='login':
            import sandbox_qq
            b.require(not sandbox_qq.running(sandbox_qq.pids()),"独立 QQ 已运行，避免重复登录，请使用上方的换号入口。")
        return account(op)
    if op in ('restoreWindow','foldWindow','moveWindow'):
        import sandbox_qq as q
        item=q.main if not args or not args[0] else q.extras.get(args[0])
        if item and item.current():
            if op=='foldWindow':
                item.collapsed=True
                item.detach()
            elif op=='moveWindow':
                item.move(*args[1:])
            else:
                item.restore()
        return {}
    if op=='focus':
        import sandbox_qq
        return dict(message=window_pool.submit(sandbox_qq.launch,True).result(timeout=15))
    if op in ('sandbox','restartSandbox'):
        import sandbox_qq
        restart=op=='restartSandbox'
        if restart:
            b.require(not engine.names and not engine.pending(),"请先结束通话并离开房间")
            ids=sandbox_qq.pids()
            sessions,_=b.snapshot()
            b.require(not any(d.flow and ids & owners for d,owners in sessions.items()),"小号正在使用麦克风，请先结束通话")
        if engine.manual_root and engine.manual_name=="qq.exe" and engine.names:
            if engine.manual_root not in sandbox_qq.pids():
                engine.leave()
        try:
            return dict(message=window_pool.submit(sandbox_qq.launch,software=args==[True],restart=restart).result(timeout=15))
        except sandbox_qq.WindowlessQQ as exc:
            return dict(message=str(exc),restart=True)
    if op=='contacts':
        import qq_directory
        d=qq_directory.load_directory()
        return dict(message=d.message,account=d.account_id,people=[[c.kind,c.name,c.id] for c in d.contacts])
    if op=='test':
        b.require(not engine.names and not engine.pending(),"请先恢复设置")
        proof=None
        proof=room.quiet_test(closing)
    state=b.snapshot()
    choices=room.apps(state)
    active=roots(state)
    import sandbox_qq
    import sandbox_wechat
    sandbox=active & sandbox_qq.members(tuple(sorted(active)),op=='enter')
    small=next(iter(sandbox)) if len(sandbox)==1 else None
    desktop=next((pid for pid in active-sandbox
                  if (path:=Path(w.process_path(pid))).parent.name.lower()=="qqnt"
                  and not path.is_relative_to(BASE.parent)),None)
    if desktop:
        choices["qq.exe"]=desktop
    else:
        choices.pop("qq.exe",None)
    wechat_ids,wechat=wechat_box(state[1],op=='enter')
    for name in sandbox_wechat.NAMES:
        if not any(exe==name and pid not in wechat_ids for pid,(exe,_) in state[1].items()):
            choices.pop(name,None)
    if op=='enter':
        ai,peer=args[:2]
        voice=args[2] if len(args)>2 else ''
        pitch=int(args[3]) if len(args)>3 else 0
        # Accept the old [ai, peer, legacy_pitch] call shape as well.
        if isinstance(voice,(int,float)) or (isinstance(voice,str) and voice.lstrip('+-').isdigit()):
            pitch,voice=int(voice),''
        b.require(ai in choices and ai not in sandbox_wechat.NAMES | {"qq.exe"},"请选择正在运行的语音应用")
        manual=None
        if peer=='@box':
            b.require(small,"未确认沙箱 QQ 进程，请先打开小号")
            manual=(small,"qq.exe")
        elif peer=='@wechat':
            b.require(wechat,"未确认沙箱微信进程，请先打开微信小号")
            manual=wechat
        elif peer:
            b.require(peer in choices,"未找到可安全使用的通话应用")
        names=(ai,peer) if peer and not manual else (ai,)
        for name in set(names) & {'weixin.exe','wechat.exe'}:
            from sandbox_wechat import require_single_audio_instance
            require_single_audio_instance(name, state[1])
        if not proof:
            proof=room.quiet_test(closing)
        b.require(not closing.is_set(),"已取消进入房间")
        manual_root,manual_name=manual or (None,"qq.exe")
        engine.enter(names,proof,manual_root=manual_root,manual_name=manual_name,
                     voice=voice,rvc_pitch=pitch,pitch=pitch if not voice and len(args)<=3 else 0)
    import rvc_backend
    result=dict(names=sorted(choices),box=bool(small),wechatBox=bool(wechat),live=bool(engine.names),
                pending=engine.pending(),tested=bool(proof),activity=None,pages=pages.describe(),
                voices=rvc_backend.available_models())
    try:
        ports=room.endpoints(state)
        result["devices"]=[d.name.split(" (")[0] for pair in ports for d in pair]
        result["monitorOutputs"]=[(d.id,d.name) for d in room.monitor_outputs(state[0],ports)]
        if engine.names:
            if len(engine.names)==1 and engine.names[0]!='qq.exe' and small:
                engine.adopt_small(small)
            if engine.manual_root:
                result["alert"]=(engine.guard.error if engine.guard else "") or room.qq_warning(
                    state,ports[1],engine.manual_root,engine.manual_name)
            if engine.fx:
                result["devices"][0]="Steam 虚拟中转"
                result["fx"]=round(engine.fx.peak_ms,2)
                if hasattr(engine.fx,'describe'):
                    result["voice"]=engine.fx.describe()
            result["activity"]=engine.verify()
            result["monitorAvailable"]=bool(engine.manual_root or len(engine.names)==2)
        else:
            room.verify_defaults(ports, devices=state[0])
    except room.RoomDefaultDeviceError as exc:
        result["alert"]=result["monitorBlocked"]=str(exc)
        result["monitorSoundSettings"]=True
    except Exception as exc:
        result["alert"]=result.get("alert") or str(exc)
        result["monitorBlocked"]=str(exc)
        if engine.fx and hasattr(engine.fx,'describe'):
            result["voice"]=engine.fx.describe()
    if engine.monitor:
        result["monitorOutput"]=engine.monitor.output
        result["monitorReady"]=engine.monitor.ready
        result["monitorError"]=engine.monitor.error
    return result


class API:
    _download = (None, 0)

    def _track_download(self, path, total):
        self._download=(path,total)

    def _update_progress(self):
        path,total=self._download
        if path is None:
            return dict(downloaded=total,total=total)
        try:
            return dict(downloaded=min(total,path.stat().st_size),total=total)
        except OSError:
            return dict(downloaded=0,total=total)

    def _install_update(self, tag):
        import shutil, update_install, updates
        b.require(getattr(sys,'frozen',False),"一键更新仅适用于官方便携版")
        b.require(update_lock.acquire(blocking=False),"正在下载更新")
        stage=None
        try:
            def check_room():
                b.require(not closing.is_set(),"声屿正在退出")
                b.require(not engine.names and not engine.pending(),"请先结束通话并离开房间")
            with lock:
                check_room()
            release=updates.latest_release()
            b.require(release.get("tag")==tag and release.get("asset"),"发行版已变化或没有可用的更新包，请重新检查")
            install=Path(sys.executable).resolve().parent
            stage=update_install.prepare(install,release,self._track_download)
            with lock:
                check_room()
                b.require(self._begin_close((install,stage)),"声屿正在退出")
                stage=None
            return dict(message="正在退出并安装更新…")
        finally:
            if stage:
                shutil.rmtree(stage,ignore_errors=True)
            self._download=(None,0)
            update_lock.release()

    def request(self,op,args=None):
        try:
            if op in ('updates','startupUpdate'):
                import updates
                if op=='startupUpdate' and not getattr(sys,'frozen',False):
                    return dict(version=updates.VERSION)
                result=updates.latest_release()
                return {k:v for k,v in result.items() if k in ('version','tag','message','available','releasePage')} | {
                    'installable':bool(result.get('asset') and getattr(sys,'frozen',False))}
            if op=='updateProgress':
                return self._update_progress()
            if op=='installUpdate':
                return self._install_update(args[0] if args else None)
            if op in ('previewWorkspace','hideWorkspace','restoreWindow','foldWindow','moveWindow'):
                if closing.is_set():
                    return {}
                return window_pool.submit(action,op,args).result()
            with lock:
                if closing.is_set():
                    return dict(error="正在恢复设置并退出…")
                return pool.submit(action,op,args).result()
        except Exception as exc:
            if "80070057" in str(exc):
                return dict(error="Windows 尚未识别应用的音频会话。请先在应用里开启一次语音再结束，保持窗口打开，重新进入房间。首次开启时可能使用实体设备。")
            return dict(error=str(exc) if isinstance(exc,RuntimeError) else "操作未完成，请检查应用和设备后重试。")


def main():
    import webview
    k=ctypes.windll.kernel32
    k.CreateMutexW.restype=ctypes.c_void_p
    mutex=k.CreateMutexW(None,False,ctypes.c_wchar_p(r"Local\QQVoiceBridgePanelV1"))
    if not mutex or k.GetLastError()==183:
        ctypes.windll.user32.MessageBoxW(None,"请先退出已打开的语音桥或房间。","声屿",0)
        return
    pool.submit(init).result()
    api=API()
    win=webview.create_window("声屿   ·   AI 语音房间",html=(BASE/'studio.html').read_text(encoding='utf8'),
           js_api=api,width=1050,height=760,min_size=(860,640),background_color='#f4f6f9')
    def create_workspace():
        from window_workspace import NativeWorkspace
        import sandbox_qq, sandbox_wechat
        hwnd=win.native.Handle.ToInt64()
        sandbox_qq.surface=NativeWorkspace(hwnd)
        sandbox_wechat.surface=NativeWorkspace(hwnd,client_only=True)
    win.events.before_show+=create_workspace
    finished=threading.Event()
    close_lock=threading.Lock()
    def cleanup(update):
        import sandbox_qq, sandbox_wechat
        hwnd=ctypes.c_void_p(win.native.Handle.ToInt64())

        def cancel(message=None):
            if update:
                cancel_update(update,message or "已取消更新。")
            else:
                if message:
                    ctypes.windll.user32.MessageBoxW(hwnd,message,"声屿",0x30)
                closing.clear()
                win.set_title("声屿   ·   AI 语音房间")

        try:
            # Drain any launch already accepted before the close request.
            with lock:
                wechat_running=window_pool.submit(sandbox_wechat.running_on_exit).result()
        except Exception as exc:
            cancel(str(exc))
            return
        if wechat_running and ctypes.windll.user32.MessageBoxW(
                hwnd,"微信小号还在运行。继续将关闭微信小号，并结束其中的通话。\n确定继续吗？",
                "退出并更新声屿" if update else "退出声屿",0x134)!=6:
            cancel()
            return

        win.set_title("声屿 · 正在释放线路并恢复设置…")
        try:
            with lock:
                pool.submit(engine.leave).result()
        except Exception as exc:
            if update:
                cancel_update(update,str(exc))
                return
            if ctypes.windll.user32.MessageBoxW(None,str(exc)+"\n仍要保留恢复记录并退出吗？","恢复未完成",0x40134)!=6:
                closing.clear()
                win.set_title("声屿   ·   AI 语音房间")
                return
        try:
            if wechat_running:
                window_pool.submit(sandbox_wechat.close_on_exit).result()
            window_pool.submit(sandbox_qq.release).result(timeout=8)
            window_pool.submit(sandbox_wechat.release).result(timeout=8)
        except Exception as exc:
            cancel(str(exc) if isinstance(exc,RuntimeError) else "小号窗口清理失败，请在小号页关闭后重试。")
            return
        if update:
            try:
                import update_install
                update_install.restart(*update)
            except OSError:
                cancel_update(update,"无法启动更新程序，请重试。")
                return
        finished.set()
        win.destroy()

    def cancel_update(update,message):
        import shutil
        shutil.rmtree(update[1],ignore_errors=True)
        closing.clear()
        win.set_title("声屿   ·   AI 语音房间")
        win.evaluate_js("resumeUpdate(" + json.dumps(message) + ")")

    def begin_close(update=None):
        with close_lock:
            if closing.is_set():
                return False
            closing.set()
            threading.Thread(target=cleanup,args=(update,),daemon=True).start()
        return True

    def close():
        if finished.is_set():
            return True
        begin_close()
        return False
    api._begin_close=begin_close
    win.events.closing+=close
    webview.start(gui='edgechromium',private_mode=True)


if __name__=='__main__':
    if sys.argv[1:]==['--check-installation']:
        try:
            import webview, wasapi, sandbox_qq, sandbox_wechat, window_workspace
            (BASE/'studio.html').read_text(encoding='utf8')
            (BASE/'voice_models.json').read_text(encoding='utf8')
        except Exception:
            sys.exit(1)
        sys.exit(0)
    try:
        main()
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None,str(exc),"声屿启动失败",16)
    finally:
        window_pool.shutdown(wait=False,cancel_futures=True)
        pool.shutdown()
