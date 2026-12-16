#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TCA Server REST 客户端（SaaS / 私有化共用）—— tca_engine.py 与 tca_cli.py 共用。

精简移植自 tca-localscan 的 scripts/tca/tca_api.py：
- 鉴权头：TCA-USERID / TCA-TIMESTAMP / TCA-TICKET
      ticket = SHA256(f"{ts}{user_id}#{token}#{user_id}{ts}").hexdigest().upper()
- 统一响应信封 {"data", "code", "msg"}：先 unwrap_envelope 再取业务数据；
- DRF 分页 {"count", "results", "next"}：跟随 next 翻页（next 必须与 server_url 同源）。

封装的物料接口（server/main/api/orgs/<org_sid>/nodes/...）：
  - get_scan_config_ini(org_sid, system)   POST scanconfigini/            -> bytes
  - get_docker_images(org_sid)             GET  dockerimages/             -> dict
  - get_latest_version(org_sid)            GET  latestversion/            -> str
  - get_version_files(org_sid, version)    GET  versions/v-<ver>/files/   -> list

安全约束：
- 不在任何日志 / 异常中输出 token / ticket；异常只带 HTTP 状态与 ≤200 字节响应片段；
- 只允许 http/https，拒绝带 userinfo 的 URL；
- TCA_VERIFY_SSL=false 仅在私有化版生效（自签证书场景），开启时告警。

纯标准库，Python 3.8+。
"""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

DEFAULT_TIMEOUT = 30  # 秒
DOWNLOAD_TIMEOUT = 300  # 秒
SNIPPET_LIMIT = 200

# scheme_scope 取值约定："pt" = 项目级方案（扫描需带 --team-name）；其余 = 团队级方案
SCHEME_SCOPE_PROJECT = "pt"

ENVELOPE_OK_CODE = 0


class TCAAPIError(Exception):
    """TCA API 调用失败。上层可根据 http_status 决定是否降级。"""

    def __init__(self, message: str, http_status: Optional[int] = None,
                 response_snippet: str = "", url: str = ""):
        super().__init__(message)
        self.http_status = http_status
        self.response_snippet = (response_snippet or "")[:SNIPPET_LIMIT]
        self.url = _strip_query(url)

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.http_status is not None:
            parts.append(f"HTTP {self.http_status}")
        if self.url:
            parts.append(f"URL={self.url}")
        if self.response_snippet:
            parts.append(f"body={self.response_snippet!r}")
        return " | ".join(parts)


def _strip_query(url: str) -> str:
    """日志/异常里只保留 scheme://host/path（去掉可能含签名的 query）。"""
    if not url:
        return ""
    try:
        p = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))
    except ValueError:
        return ""


strip_query = _strip_query


# ─────────────────────────── URL 校验 ───────────────────────────


def validate_server_url(raw: str, *, require_https: bool) -> Tuple[str, Optional[str]]:
    """校验 server_url。返回 (规范化 URL（无末尾 /）, 告警或 None)。

    - 只允许 http / https；必须有主机名；拒绝 userinfo（user:pass@host）；
    - require_https=True 时拒绝 http；否则允许 http 但返回告警。

    Raises:
        ValueError: 不合法时（消息不含 URL 中的敏感片段）。
    """
    s = str(raw or "").strip()
    if not s:
        raise ValueError("server_url 为空")
    try:
        p = urllib.parse.urlsplit(s)
    except ValueError:
        raise ValueError("server_url 不是合法 URL") from None
    scheme = (p.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("server_url 只支持 http/https")
    if "@" in (p.netloc or ""):
        raise ValueError("server_url 不允许包含用户信息（user:pass@）")
    if not p.hostname:
        raise ValueError("server_url 缺少主机名")
    if p.query or p.fragment:
        raise ValueError("server_url 不应包含查询参数或片段")
    warning = None
    if scheme == "http":
        if require_https:
            raise ValueError("server_url 必须使用 https")
        warning = "server_url 使用 http 明文传输，令牌签名与扫描配置可能被窃听，建议改用 https"
    normalized = urllib.parse.urlunsplit((scheme, p.netloc, p.path.rstrip("/"), "", ""))
    return normalized, warning


def same_origin(url_a: str, url_b: str) -> bool:
    try:
        a, b = urllib.parse.urlsplit(url_a), urllib.parse.urlsplit(url_b)
    except ValueError:
        return False
    return (a.scheme.lower(), (a.hostname or "").lower(), a.port) == (
        b.scheme.lower(), (b.hostname or "").lower(), b.port)


def validate_download_url(url: str, *, server_url: str = "", trusted_base: str = "") -> str:
    """校验下载链接：只允许 http/https、无 userinfo；http 仅允许与 server_url / trusted_base 同源。"""
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        raise ValueError("下载地址不是合法 URL") from None
    scheme = (p.scheme or "").lower()
    if scheme not in ("http", "https") or not p.hostname:
        raise ValueError("下载地址只支持 http/https")
    if "@" in (p.netloc or ""):
        raise ValueError("下载地址不允许包含用户信息")
    if scheme == "http":
        ok = any(base and same_origin(url, base) for base in (server_url, trusted_base))
        if not ok:
            raise ValueError("http 下载地址必须与 server_url / download_base 同源")
    return str(url).strip()


# ─────────────────────────── 鉴权 / SSL ───────────────────────────


def generate_auth_headers(user_id: str, token: str,
                          timestamp: Optional[int] = None) -> Dict[str, str]:
    """生成 TCA ticket 鉴权头（与 tca-localscan / IDE 插件算法一致）。"""
    if timestamp is None:
        timestamp = int(time.time())
    sig = f"{timestamp}{user_id}#{token}#{user_id}{timestamp}"
    ticket = hashlib.sha256(sig.encode("utf-8")).hexdigest().upper()
    return {
        "TCA-USERID": str(user_id),
        "TCA-TIMESTAMP": str(timestamp),
        "TCA-TICKET": ticket,
    }


_ssl_warned = False


def verify_ssl_enabled(allow_disable: bool) -> bool:
    """读取 TCA_VERIFY_SSL；仅 allow_disable=True（私有化版）时允许关闭证书校验。"""
    global _ssl_warned
    raw = os.environ.get("TCA_VERIFY_SSL", "").strip().lower()
    if raw not in ("0", "false", "no", "off"):
        return True
    if not allow_disable:
        return True
    if not _ssl_warned:
        print("[WARN] TCA_VERIFY_SSL=false：已关闭 HTTPS 证书校验，仅建议在可信内网的自签证书环境使用",
              file=sys.stderr)
        _ssl_warned = True
    return False


def _ssl_context(url: str, verify_ssl: bool) -> Optional[ssl.SSLContext]:
    if verify_ssl or not url.lower().startswith("https"):
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


# ─────────────────────────── 信封 / 分页 ───────────────────────────


def is_envelope(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if "data" in payload and "code" in payload:
        return True
    return "code" in payload and "msg" in payload


def unwrap_envelope(payload: Any, *, url: str = "", http_status: Optional[int] = None) -> Any:
    """剥离统一信封：code==0 返回 data；否则抛 TCAAPIError；非信封原样返回。"""
    if not is_envelope(payload):
        return payload
    code = payload.get("code")
    if code != ENVELOPE_OK_CODE:
        msg = payload.get("msg") or "未知错误"
        status = payload.get("status_code")
        if not isinstance(status, int):
            status = http_status
        raise TCAAPIError(f"TCA 业务错误（code={code}）：{msg}", http_status=status, url=url)
    return payload.get("data")


def unwrap_paginated(data: Any) -> Tuple[List[Any], Optional[str]]:
    if isinstance(data, dict) and "results" in data:
        results = data.get("results")
        if not isinstance(results, list):
            raise TCAAPIError("分页响应 results 不是数组")
        nxt = data.get("next")
        return results, (nxt if isinstance(nxt, str) and nxt else None)
    if isinstance(data, list):
        return data, None
    raise TCAAPIError("分页响应结构异常")


# ─────────────────────────── HTTP ───────────────────────────


class _RedirectRejected(urllib.error.URLError):
    """重定向目标不被允许（携带去掉 query 的目标地址，不含请求头）。"""


class _RestrictedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """限制重定向，防止鉴权头 / 下载被引到别处。

    - authenticated=True（携带 TCA-* 鉴权头）：只允许跳转到与原始 origin 完全相同的地址
      （scheme + host + port 一致，因此也不可能 https→http 降级）；否则拒绝。
    - authenticated=False（客户端安装包下载，不带凭证）：允许跳到同 origin，或任意 https 地址
      （兼容 CDN），拒绝降级到 http / 其他协议。
    """

    max_redirections = 5

    def __init__(self, origin_url: str, authenticated: bool):
        super().__init__()
        self._origin_url = origin_url
        self._authenticated = authenticated

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        allowed = same_origin(newurl, self._origin_url)
        if not allowed and not self._authenticated:
            allowed = urllib.parse.urlsplit(newurl).scheme.lower() == "https"
        if not allowed:
            raise _RedirectRejected(f"拒绝跟随重定向到 {_strip_query(newurl)}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(req: urllib.request.Request, *, timeout: int, verify_ssl: bool, authenticated: bool):
    ctx = _ssl_context(req.full_url, verify_ssl)
    handlers: List[Any] = [_RestrictedRedirectHandler(req.full_url, authenticated)]
    if ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


def http_request(method: str, url: str, headers: Dict[str, str], *,
                 data: Optional[bytes] = None, timeout: int = DEFAULT_TIMEOUT,
                 verify_ssl: bool = True) -> Tuple[int, bytes]:
    """底层 HTTP 请求；非 2xx 抛 TCAAPIError（不含请求头）。返回 (status, body)。

    只跟随同 origin 的重定向（鉴权头不会被带到 server_url 以外的主机）。
    """
    req = urllib.request.Request(url=url, data=data, method=method, headers=headers)
    try:
        with _open(req, timeout=timeout, verify_ssl=verify_ssl, authenticated=True) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        snippet = ""
        try:
            snippet = e.read(SNIPPET_LIMIT).decode("utf-8", errors="replace")
        except Exception:
            pass
        raise TCAAPIError(f"HTTP 错误：{e.reason}", http_status=e.code,
                          response_snippet=snippet, url=url) from None
    except urllib.error.URLError as e:
        raise TCAAPIError(f"网络错误：{e.reason}", url=url) from None
    except (TimeoutError, OSError) as e:
        raise TCAAPIError(f"网络错误：{type(e).__name__}", url=url) from None


def _parse_json(body: bytes, status: int, url: str) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TCAAPIError("响应不是合法 JSON", http_status=status,
                          response_snippet=body[:SNIPPET_LIMIT].decode("utf-8", "replace"),
                          url=url) from None


class ServerClient:
    """TCA Server 客户端（ticket 鉴权）。

    Args:
        server_url: 已经 validate_server_url 规范化的地址
        user_id / token: 由 plugin_token 在内存中解码得到
        verify_ssl: 是否校验 HTTPS 证书
    """

    def __init__(self, server_url: str, user_id: str, token: str, verify_ssl: bool = True):
        if not server_url:
            raise ValueError("server_url 不可为空")
        if not user_id or not token:
            raise ValueError("user_id / token 均为必填（请检查 plugin_token）")
        self.server_url = server_url.rstrip("/")
        self.user_id = str(user_id)
        self._token = str(token)
        self.verify_ssl = verify_ssl

    def __repr__(self) -> str:  # 防止意外打印出 token
        return f"ServerClient(server_url={self.server_url!r}, user_id={self.user_id!r})"

    # -- 基础调用 --

    def url(self, path: str, params: Optional[Dict[str, Any]] = None) -> str:
        u = f"{self.server_url}/{path.lstrip('/')}"
        if params:
            q = {k: v for k, v in params.items() if v is not None}
            if q:
                u = f"{u}?{urllib.parse.urlencode(q, doseq=True)}"
        return u

    def auth_headers(self) -> Dict[str, str]:
        return generate_auth_headers(self.user_id, self._token)

    def request(self, method: str, url: str, *, body: Optional[Dict[str, Any]] = None,
                timeout: int = DEFAULT_TIMEOUT) -> Tuple[int, bytes]:
        if not same_origin(url, self.server_url):
            raise TCAAPIError("拒绝向 server_url 以外的地址发送鉴权请求", url=url)
        headers = dict(self.auth_headers())
        headers["Accept"] = "application/json"
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        return http_request(method, url, headers, data=data, timeout=timeout,
                            verify_ssl=self.verify_ssl)

    def request_json(self, method: str, path_or_url: str, *,
                     params: Optional[Dict[str, Any]] = None,
                     body: Optional[Dict[str, Any]] = None,
                     timeout: int = DEFAULT_TIMEOUT) -> Any:
        """发送请求并剥离统一信封，返回业务 data。"""
        url = path_or_url if path_or_url.startswith(("http://", "https://")) else self.url(path_or_url, params)
        status, raw = self.request(method, url, body=body, timeout=timeout)
        if not raw:
            return None
        return unwrap_envelope(_parse_json(raw, status, url), url=url, http_status=status)

    def get_all_pages(self, path: str, params: Optional[Dict[str, Any]] = None,
                      max_pages: int = 20) -> List[Any]:
        data = self.request_json("GET", path, params=params)
        results, nxt = unwrap_paginated(data)
        out = list(results)
        seen = set()
        pages = 1
        while nxt and pages < max_pages and nxt not in seen:
            seen.add(nxt)
            page_results, nxt = unwrap_paginated(self.request_json("GET", nxt))
            out.extend(page_results)
            pages += 1
        return out

    # -- 物料接口 --

    def get_scan_config_ini(self, org_sid: str, system: str) -> bytes:
        """POST server/main/api/orgs/<org_sid>/nodes/scanconfigini/ → config.ini 原始字节。"""
        url = self.url(f"server/main/api/orgs/{_seg(org_sid)}/nodes/scanconfigini/")
        status, raw = self.request("POST", url, body={"system": system})
        if not raw:
            raise TCAAPIError("scanconfigini 返回空内容", http_status=status, url=url)
        if raw.lstrip()[:1] in (b"{", b"["):
            payload = None
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            if is_envelope(payload):
                unwrap_envelope(payload, url=url, http_status=status)
            raise TCAAPIError("scanconfigini 返回 JSON 而非 config.ini 内容", http_status=status, url=url)
        return raw

    def get_docker_images(self, org_sid: str) -> Dict[str, Any]:
        data = self.request_json("GET", f"server/main/api/orgs/{_seg(org_sid)}/nodes/dockerimages/")
        if not isinstance(data, dict):
            raise TCAAPIError("dockerimages 响应结构异常")
        return data

    def get_latest_version(self, org_sid: str) -> str:
        data = self.request_json("GET", f"server/main/api/orgs/{_seg(org_sid)}/nodes/latestversion/")
        version = data.get("version") if isinstance(data, dict) else None
        if not version:
            raise TCAAPIError("latestversion 响应缺少 version 字段")
        return str(version)

    def get_version_files(self, org_sid: str, version: str) -> List[Dict[str, Any]]:
        ver = str(version or "").strip()
        if ver.lower().startswith("v-"):
            ver = ver[2:]
        if not ver:
            raise TCAAPIError("get_version_files 需要非空的 version")
        files = self.get_all_pages(
            f"server/main/api/orgs/{_seg(org_sid)}/nodes/versions/v-{_seg(ver)}/files/")
        return [f for f in files if isinstance(f, dict)]


def _seg(value: Any) -> str:
    """URL 路径段编码（防止 org_sid / team_name 中的 / ? # 改写路径）。"""
    return urllib.parse.quote(str(value).strip(), safe="")


def download_file(url: str, dest: Path, *, verify_ssl: bool = True,
                  timeout: int = DOWNLOAD_TIMEOUT,
                  progress_cb: Optional[Callable[[int, int], None]] = None) -> int:
    """流式下载到临时文件，成功后原子 rename 到 dest；返回字节数。不附带鉴权头。

    重定向只允许同 origin 或 https 目标（拒绝降级到 http）。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url=url)
    try:
        with _open(req, timeout=timeout, verify_ssl=verify_ssl, authenticated=False) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress_cb:
                        progress_cb(done, total)
        os.replace(str(tmp), str(dest))
        return done
    except urllib.error.HTTPError as e:
        raise TCAAPIError(f"下载失败：{e.reason}", http_status=e.code, url=url) from None
    except (urllib.error.URLError, OSError) as e:
        raise TCAAPIError(f"下载失败：{getattr(e, 'reason', type(e).__name__)}", url=url) from None
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ─────────────────────────── 选包 ───────────────────────────

# 平台 key 与 tca_engine.get_download_url 的 key 保持一致
_BINARY_PLATFORM_PREFIX: Dict[str, Tuple[str, ...]] = {
    "linux_x86_64":   ("x86_64-linux",),
    "linux_aarch64":  ("aarch64-linux",),
    "darwin_x86_64":  ("x86_64-mac",),
    # 优先原生 arm64，服务端未提供时回退 x86_64（Rosetta）
    "darwin_aarch64": ("arm64-mac", "aarch64-mac", "x86_64-mac"),
    "windows":        ("amd64-windows", "x86_64-windows"),
}


def pick_binary_file(files: Iterable[Dict[str, Any]], platform_key: str) -> Optional[Dict[str, Any]]:
    """从 versions files 中挑选本机平台的安装包（文件名前缀匹配，大小写不敏感）。"""
    prefixes = _BINARY_PLATFORM_PREFIX.get(platform_key, ())
    items = [f for f in files if isinstance(f, dict)]
    for prefix in prefixes:
        for f in items:
            name = f.get("name")
            if not isinstance(name, str) or not name.lower().startswith(prefix):
                continue
            if str(f.get("download_url") or "").strip():
                return f
    return None


def pick_docker_image(images: Dict[str, Any], arch: str) -> Optional[str]:
    """从 dockerimages 响应中按架构挑选镜像（client_arm_image / client_amd_image）。"""
    if not isinstance(images, dict):
        return None
    is_arm = str(arch or "").strip().lower() in ("arm64", "aarch64", "arm")
    image = images.get("client_arm_image" if is_arm else "client_amd_image") or ""
    if isinstance(image, str):
        return image.replace('"', "").strip() or None
    return None


__all__ = [
    "TCAAPIError", "ServerClient",
    "generate_auth_headers", "verify_ssl_enabled",
    "validate_server_url", "validate_download_url", "same_origin",
    "is_envelope", "unwrap_envelope", "unwrap_paginated",
    "download_file", "pick_binary_file", "pick_docker_image",
    "DEFAULT_TIMEOUT", "DOWNLOAD_TIMEOUT", "SCHEME_SCOPE_PROJECT",
]
