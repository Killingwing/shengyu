"""Catalog and local state for optional desktop pages."""
import json
import re
from urllib.request import urlopen


DOWNLOADS = {
    "qq": "https://im.qq.com/pcqq/",
    "wechat": "https://pc.weixin.qq.com/",
    "sandboxie": "https://github.com/sandboxie-plus/Sandboxie/releases/latest",
}


def download_url(dependency):
    if not isinstance(dependency, str) or dependency not in DOWNLOADS:
        raise RuntimeError("未找到此依赖的官方来源")
    if dependency == "sandboxie":
        try:
            with urlopen("https://api.github.com/repos/sandboxie-plus/Sandboxie/releases/latest", timeout=5) as response:
                release = json.load(response)
            tag = release["tag_name"]
            asset = f"Sandboxie-Plus-x64-{tag}.exe"
            if re.fullmatch(r"v\d+\.\d+\.\d+", tag) and any(item["name"] == asset for item in release["assets"]):
                return f"https://github.com/sandboxie-plus/Sandboxie/releases/download/{tag}/{asset}"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return DOWNLOADS[dependency]


class Pages:
    def __init__(self, file, legacy_robot):
        self.file = file
        self.catalog = {"qq": "QQ 小号", "wechat": "微信小号"}
        if legacy_robot:
            self.catalog["qq-bot"] = "QQ 机器人"
        try:
            saved = json.loads(file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            saved = []
        self.open = {page for page in self.catalog if isinstance(saved, list) and page in saved}

    def describe(self):
        return [{"id": page, "label": label, "open": page in self.open}
                for page, label in self.catalog.items()]

    def set_open(self, page, value):
        if not isinstance(page, str) or page not in self.catalog:
            raise RuntimeError("此页面尚未适配")
        updated = self.open | {page} if value else self.open - {page}
        if updated != self.open:
            pending = self.file.with_suffix(".tmp")
            pending.write_text(json.dumps(sorted(updated)), encoding="utf-8")
            pending.replace(self.file)
            self.open = updated
        return self.describe()
