#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网络环境修正 —— tca_engine.py 使用。

背景：本机常配 HTTP(S)_PROXY 指向回环地址（如 http://127.0.0.1:60245 的本地代理客户端），
而 IDE 沙箱 / 容器环境并不一定能用它出网：
  - Docker 模式：容器里的 127.0.0.1 指向容器自身，透传后工具下载 / 规则仓库拉取直接失败；
  - 二进制模式：codepuppy / quickinit / quickscan 等子进程继承该代理后同样连不通，
    表现为「拉取扫描工具失败」或扫描阶段网络错误。

处理（两处配合，均只在代理指向回环地址时生效）：
1. 扫描入口 strip_loopback_proxies()：从本进程环境移除回环代理，本进程与派生的子进程
   （二进制模式、docker CLI）一律直连。
2. Docker 模式 _docker_env_args()：即使保留代理，也不把回环代理透传进容器。

逃生开关：TCA_KEEP_PROXY=1 时保留回环代理（确有必须经本地代理出网的环境），
此时 Docker 仍不会透传回环代理。

纯标准库，Python 3.8+；不打印任何内容（代理 URL 可能带凭证，绝不输出其取值）。
"""
from __future__ import annotations

import os
from typing import MutableMapping, Optional
from urllib.parse import urlsplit

_PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


def has_proxy(env: Optional[MutableMapping[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return any((env.get(k) or "").strip() for k in _PROXY_KEYS)


def is_loopback_proxy(value: Optional[str]) -> bool:
    """代理地址是否指向本机回环（容器内不可达）。"""
    raw = (value or "").strip()
    if not raw:
        return False
    if "://" not in raw:
        raw = "http://" + raw
    try:
        host = (urlsplit(raw).hostname or "").lower()
    except ValueError:
        return False
    return host in _LOOPBACK_HOSTS or host.startswith("127.")


def loopback_proxy_active(env: Optional[MutableMapping[str, str]] = None) -> bool:
    """是否设置了指向回环地址的代理（本地代理客户端 / IDE 沙箱的典型形态）。"""
    env = os.environ if env is None else env
    return any(is_loopback_proxy(env.get(k)) for k in _PROXY_KEYS)


def strip_loopback_proxies(env: Optional[MutableMapping[str, str]] = None) -> list[str]:
    """移除指向回环地址的代理变量，返回被移除的变量名（只返回名字，不含取值）。

    沙箱注入的本地代理对扫描链路不可用：容器内回环是容器自身，二进制子进程
    （codepuppy / quickinit / quickscan）经它访问外网同样会失败。既然该代理对
    本插件无用，直接从本进程环境移除，本进程与派生的子进程一律直连。

    TCA_KEEP_PROXY=1 / true / yes / on 时不改动（确有必须经本地代理出网的环境）。
    """
    env = os.environ if env is None else env
    if (env.get("TCA_KEEP_PROXY") or "").strip().lower() in ("1", "true", "yes", "on"):
        return []
    removed: list[str] = []
    for key in _PROXY_KEYS:
        value = env.get(key)
        if value and is_loopback_proxy(value):
            del env[key]
            removed.append(key)
    return removed
