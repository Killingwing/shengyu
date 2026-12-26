"""Read the official release channel, using GitHub CLI for private access."""
import json
import os
import re
import shutil
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, getproxies, proxy_bypass, urlopen

VERSION = "0.1.6"
REPOSITORY = "Killingwing/shengyu"
ARCHIVE = "shengyu-windows-x64.zip"
MAX_ARCHIVE = 128 * 1024**2
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def github_cli(path, accept, *, stdout=subprocess.PIPE, timeout=15):
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("私有仓库更新需要安装 GitHub CLI 并登录有访问权限的账号。")
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    proxy = getproxies().get("https")
    if proxy and not proxy_bypass("api.github.com") and not any(key.lower() == "https_proxy" for key in env):
        env["HTTPS_PROXY"] = proxy
    try:
        result = subprocess.run(
            [gh, "api", "--hostname", "github.com", "-H", f"Accept: {accept}", path],
            stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL, env=env,
            timeout=timeout, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("暂时无法连接 GitHub，请稍后重试。") from exc
    if result.returncode:
        raise RuntimeError("无法读取私有发行版，请检查 GitHub CLI 登录和仓库权限。")
    return result.stdout


def github_request(path, accept="application/vnd.github+json", timeout=6):
    return urlopen(Request(f"https://api.github.com/{path}", headers={
        "Accept": accept, "User-Agent": f"Shengyu/{VERSION}",
    }), timeout=timeout)


def latest_release():
    status = {"version": VERSION}
    if not REPOSITORY:
        return {**status, "message": f"当前版本 {VERSION}。此构建尚未配置更新源。"}

    path = f"repos/{REPOSITORY}/releases/latest"
    private = False
    try:
        with github_request(path) as response:
            release = json.load(response)
    except HTTPError as exc:
        if exc.code != 404:
            raise RuntimeError("暂时无法检查更新，请稍后重试。") from exc
        try:
            release = json.loads(github_cli(path, "application/vnd.github+json"))
            private = True
        except (RuntimeError, ValueError):
            return {**status, "message": "请用 GitHub CLI 登录有仓库访问权限的账号，或在浏览器查看发行页。",
                    "releasePage": True}
    except (OSError, ValueError) as exc:
        raise RuntimeError("暂时无法检查更新，请稍后重试。") from exc

    tag = release.get("tag_name") if isinstance(release, dict) else None
    match = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", str(tag), re.ASCII)
    if not match:
        raise RuntimeError("GitHub 上的正式版版本号格式有误。")
    if tuple(map(int, match.groups())) <= tuple(map(int, VERSION.split("."))):
        return {**status, "message": f"当前版本 {VERSION} 已是最新。"}

    status.update(message=f"发现新版本 {tag}。", available=True, tag=tag)
    for item in release.get("assets", []):
        if (isinstance(item, dict) and item.get("name") == ARCHIVE and item.get("state") == "uploaded"
                and type(item.get("id")) is int and item["id"] > 0
                and type(item.get("size")) is int and 0 < item["size"] <= MAX_ARCHIVE
                and re.fullmatch(r"sha256:[0-9a-f]{64}", str(item.get("digest")))):
            status.update(asset=item["id"], size=item["size"], sha256=item["digest"][7:], private=private)
            break
    return status
