"""Check the official GitHub release channel only when requested."""
import json
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

VERSION = "0.1.0"
REPOSITORY = "Killingwing/shengyu"


def latest_release():
    if not REPOSITORY:
        return {"message": f"当前版本 {VERSION}。此构建尚未配置更新源。"}

    request = Request(f"https://api.github.com/repos/{REPOSITORY}/releases/latest", headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"Shengyu/{VERSION}",
    })
    try:
        with urlopen(request, timeout=6) as response:
            release = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return {"message": f"当前版本 {VERSION}。请登录 GitHub 查看发行版本。", "releasePage": True}
        raise RuntimeError("暂时无法检查更新，请稍后重试。") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError("暂时无法检查更新，请稍后重试。") from exc

    tag = release.get("tag_name") if isinstance(release, dict) else None
    match = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", str(tag))
    if not match:
        raise RuntimeError("GitHub 上的正式版版本号格式有误。")
    if tuple(map(int, match.groups())) <= tuple(map(int, VERSION.split("."))):
        return {"message": f"当前版本 {VERSION} 已是最新。"}
    return {"message": f"当前版本 {VERSION}，发现新版本 {tag}。", "available": True}
