"""Stage and validate a Windows update before the current GUI exits."""
import base64
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

import updates

PROGRAM = "Shengyu.exe"
BUNDLE_FILES = {PROGRAM, "_internal", "README.md", "LICENSE", "third-party-notices"}


def unpack(archive, output):
    with zipfile.ZipFile(archive) as bundle:
        seen = set()
        if sum(item.file_size for item in bundle.infolist()) > 512 * 1024**2:
            raise RuntimeError("更新包解压后的体积超出限制。")
        for item in bundle.infolist():
            parts = item.orig_filename.rstrip("/").split("/")
            if (parts[0] != "Shengyu" or (len(parts) > 1 and parts[1] not in BUNDLE_FILES)
                    or any(not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+', part)
                           or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                           for part in parts)
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise RuntimeError("更新包包含无效路径。")
            key = "/".join(parts).casefold()
            if key in seen:
                raise RuntimeError("更新包包含重复路径。")
            seen.add(key)
            target = output.joinpath(*parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(item) as source, target.open("xb") as destination:
                    shutil.copyfileobj(source, destination)


def prepare(install, release, progress=None):
    if (install == install.parent or (install / PROGRAM).is_symlink()
            or not (install / "_internal").is_dir() or
            any(entry.name not in BUNDLE_FILES for entry in install.iterdir())):
        raise RuntimeError("请将官方便携包单独解压到一个文件夹后再使用一键更新。")
    try:
        stage = Path(tempfile.mkdtemp(prefix=".shengyu-update-", dir=install.parent))
    except OSError as exc:
        raise RuntimeError("无法在安装目录旁暂存更新，请检查目录权限。") from exc
    try:
        archive = stage / updates.ARCHIVE
        path = f"repos/{updates.REPOSITORY}/releases/assets/{release['asset']}"
        if progress:
            progress(archive, release["size"])
        with archive.open("wb") as file:
            if release["private"]:
                updates.github_cli(path, "application/octet-stream", stdout=file, timeout=180)
            else:
                with updates.github_request(path, "application/octet-stream", timeout=20) as source:
                    remaining = release["size"]
                    while remaining:
                        chunk = source.read(min(1024**2, remaining))
                        if not chunk:
                            break
                        file.write(chunk)
                        remaining -= len(chunk)
                    if source.read(1):
                        raise RuntimeError("下载大小与发行记录不符。")
        if progress:
            progress(None, release["size"])
        if archive.stat().st_size != release["size"]:
            raise RuntimeError("更新包校验失败，请重新下载。")
        digest = hashlib.sha256()
        with archive.open("rb") as file:
            for chunk in iter(lambda: file.read(1024**2), b""):
                digest.update(chunk)
        if digest.hexdigest() != release["sha256"]:
            raise RuntimeError("更新包校验失败，请重新下载。")
        unpack(archive, stage)
        archive.unlink()
        exe = stage / "Shengyu" / PROGRAM
        if not exe.is_file() or not (exe.parent / "_internal").is_dir():
            raise RuntimeError("更新包缺少应用文件。")
        check = subprocess.run([str(exe), "--check-installation"], cwd=exe.parent,
                               env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                               timeout=30, creationflags=updates.NO_WINDOW)
        if check.returncode:
            raise RuntimeError("新版启动自检失败。")
        return stage
    except (OSError, subprocess.TimeoutExpired, zipfile.BadZipFile) as exc:
        shutil.rmtree(stage, ignore_errors=True)
        raise RuntimeError("无法完成下载或解压，请检查网络和安装目录权限。") from exc
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def restart(install, stage):
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1",
           "SHENGYU_UPDATE_PID": str(os.getpid()), "SHENGYU_UPDATE_PATH": str(install),
           "SHENGYU_UPDATE_STAGE": str(stage)}
    script = r"""
        $ErrorActionPreference = 'Stop'
        $install = $env:SHENGYU_UPDATE_PATH
        $stage = $env:SHENGYU_UPDATE_STAGE
        $backup = Join-Path $stage 'previous'
        $program = Join-Path $install 'Shengyu.exe'
        $stopped = $false
        $oldMoved = $false
        $newMoved = $false
        try {
            $app = Get-Process -Id ([int]$env:SHENGYU_UPDATE_PID) -ErrorAction SilentlyContinue
            if ($app -and !$app.WaitForExit(45000)) { throw 'Shengyu is still open.' }
            $stopped = $true
            [IO.Directory]::Move($install, $backup)
            $oldMoved = $true
            [IO.Directory]::Move((Join-Path $stage 'Shengyu'), $install)
            $newMoved = $true
            Start-Process -FilePath $program -WorkingDirectory $install
        } catch {
            try {
                if ($newMoved) { [IO.Directory]::Move($install, (Join-Path $stage 'Shengyu')) }
                if ($oldMoved) { [IO.Directory]::Move($backup, $install) }
                if ($stopped -and (Test-Path -LiteralPath $program)) {
                    Start-Process -FilePath $program -WorkingDirectory $install
                }
            } finally {
                (New-Object -ComObject WScript.Shell).Popup(
                    "Shengyu update failed.$([Environment]::NewLine)$stage", 0, "Shengyu", 16)
            }
        }
    """
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                     cwd=install.parent, env=env, creationflags=updates.NO_WINDOW)
