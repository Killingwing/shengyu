"""Read-only contacts for an existing local NapCat login.

No server configuration changes, QR login, messaging, dialing or disk cache.
Call load_directory() on a worker thread when the user opens/refreshes the list.
"""
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import unicodedata


_ROOT = Path(__file__).resolve().parents[1] / "apps" / "NapCat"
_FOLDER = "NapCat*.Shell/versions/*/resources/app/napcat/config"
_READ = {"get_login_info", "get_friend_list", "get_group_list"}
_LIMIT = 12 * 1024 * 1024


@dataclass(frozen=True, repr=False)
class Contact:
    kind: str
    id: str
    name: str
    nickname: str = ""

    def matches(self, query: str) -> bool:
        key = _fold(query)
        return any(key in _fold(value) for value in (self.id, self.name, self.nickname))


@dataclass(frozen=True)
class Directory:
    available: bool
    message: str
    account_id: str = field(default="", repr=False)
    contacts: tuple[Contact, ...] = field(default=(), repr=False)


@dataclass(frozen=True, repr=False)
class _Server:
    account: str
    host: str
    port: int
    token: str


def _fold(value):
    return unicodedata.normalize("NFKC", value.strip()).casefold()


def _label(value):
    if not isinstance(value, str):
        return ""
    # Do not let control characters in a remote nickname hide the target ID.
    return " ".join("".join(ch for ch in value
                            if unicodedata.category(ch) not in {"Cc", "Cf", "Cs"}).split())[:120]


def _id(value):
    value = str(value)
    return value if re.fullmatch(r"[1-9][0-9]{0,19}", value) else ""


def _configured(root):
    endpoints = set()
    for path in root.glob(_FOLDER + "/onebot11_*.json"):
        account = _id(path.stem.removeprefix("onebot11_"))
        if not account or not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
            servers = cfg["network"]["httpServers"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(servers, list):
            continue
        for item in servers:
            if not isinstance(item, dict) or item.get("enable") is not True:
                continue
            host = str(item.get("host") or "127.0.0.1").strip().lower()
            if host in {"127.0.0.1", "localhost", "0.0.0.0"}:
                host = "127.0.0.1"
            elif host in {"::", "::1", "[::1]"}:
                host = "::1"
            else:
                continue
            port = str(item.get("port", 6700))
            if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
                continue
            token = item.get("token", "")
            if isinstance(token, str) and re.fullmatch(r"[!-~]*", token):
                endpoints.add(_Server(account, host, int(port), token))
    return endpoints


def _read(server, action):
    if action not in _READ or server.host not in ("127.0.0.1", "::1"):
        raise ValueError("仅支持本机通讯录查询")
    # HTTPConnection does not honor proxy environment variables or redirects.
    conn = HTTPConnection(server.host, server.port, timeout=2.5)
    conn.set_debuglevel(0)
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if server.token:
        headers["Authorization"] = "Bearer " + server.token
    try:
        conn.request("POST", "/" + action, body=b"{}", headers=headers)
        response = conn.getresponse()
        if response.status in (401, 403):
            raise PermissionError()
        if response.status != 200:
            raise ValueError()
        raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError()
        result = json.loads(raw)
        if result.get("status") != "ok" or result.get("retcode") != 0:
            raise ValueError()
        return result["data"]
    finally:
        conn.close()


def _listings(kind, rows):
    if not isinstance(rows, list):
        raise ValueError()
    entries = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = _id(row.get("user_id" if kind == "friend" else "group_id"))
        if not key:
            continue
        nickname = _label(row.get("nickname")) if kind == "friend" else ""
        name = _label(row.get("remark" if kind == "friend" else "group_name"))
        entries[key] = Contact(kind, key, name or nickname or key, nickname)
    return sorted(entries.values(), key=lambda item: (_fold(item.name), item.id))


def load_directory(account_id: str = "") -> Directory:
    """Return an ephemeral contact list or a safe user-facing failure message."""
    try:
        endpoints = _configured(_ROOT)
        if account_id:
            endpoints = {s for s in endpoints if s.account == str(account_id)}
        if not endpoints:
            return Directory(False, "未找到该账号已启用的本机 NapCat 通讯录。")
        if len(endpoints) != 1:
            return Directory(False, "发现多份 NapCat 配置，暂不自动选择账号。")
        server = next(iter(endpoints))
        if _id(_read(server, "get_login_info")["user_id"]) != server.account:
            return Directory(False, "登录账号与配置不符，已停止读取。")
        friends = _listings("friend", _read(server, "get_friend_list"))
        groups = _listings("group", _read(server, "get_group_list"))
        if _id(_read(server, "get_login_info")["user_id"]) != server.account:
            return Directory(False, "QQ 账号已变化，请重新读取。")
        return Directory(True, f"{len(friends)} 位好友 · {len(groups)} 个群",
                         server.account, tuple(friends + groups))
    except PermissionError:
        return Directory(False, "本机 NapCat 未授权读取通讯录。")
    except (OSError, HTTPException):
        return Directory(False, "NapCat 未连接。请确认小号已登录，再刷新。")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return Directory(False, "通讯录暂不可用，请检查 NapCat 登录状态。")
