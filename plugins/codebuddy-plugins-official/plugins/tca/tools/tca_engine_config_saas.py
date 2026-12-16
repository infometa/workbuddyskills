#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCA分析引擎配置 —— SaaS 版（腾讯云代码分析公网版，https://tca.tencent.com）。

这是【插件发布物料】，不是用户运行时配置。由 tca_engine_config.py 按
edition=saas 加载（未设置任何 edition 时的默认版本）。

用户运行时的个人配置（plugin_token / server_url / org_sid / team_name / scheme_id /
docker_image / use_local_tools）存放在 ~/.tca/saas/settings.yaml（全局）与
<项目>/.codebuddy/.tca/settings.yaml（项目级，非空字段优先），由 set-* / init-config 命令或手动编辑维护。
"""

from pathlib import Path

# ── 版本身份 ──
EDITION_NAME = "saas"
EDITION_DISPLAY = "SaaS 版"

# ── 通用物料根目录（SaaS 版独立子目录，与 private 及 tca-localscan 共用 ~/.tca/<edition> 布局）──
TCA_HOME = Path.home() / ".tca" / "saas"

# ── 客户端版本（随插件升级手动更新；拼接到二进制下载 URL 的 ?version= 参数）──
PUPPY_VERSION = "20261026.1"

# ── 二进制客户端公开下载地址（coding.net）──
# {version} 由 PUPPY_VERSION 填入；四种架构直链，随插件升级在此维护。
# 注意：coding.net 公网通道暂无 macOS arm64 包，macOS 统一使用 x86_64 包（Rosetta 运行）。
_DOWNLOAD_BASE = "https://public-files.coding.net/public-files/coding-codedog/client"
TCA_CLIENT_URL_TEMPLATES = {
    "linux_x86_64":  _DOWNLOAD_BASE + "/tca-client-x86_64-linux-release_tiyan.zip?version={version}",
    "linux_aarch64": _DOWNLOAD_BASE + "/tca-client-aarch64-linux-release_tiyan.zip?version={version}",
    "darwin_x86_64": _DOWNLOAD_BASE + "/tca-client-x86_64-mac-release_tiyan.zip?version={version}",
    "darwin_aarch64": _DOWNLOAD_BASE + "/tca-client-x86_64-mac-release_tiyan.zip?version={version}",
    "windows":        _DOWNLOAD_BASE + "/tca-client-AMD64-windows-release_tiyan.zip?version={version}",
}

# ── Docker 镜像 ──
# 镜像基础名 + 按架构的 tag 映射；用户可在 settings.yaml 的 docker_image 覆盖。
DOCKER_IMAGE_BASE = "tencenttca/tca-client-trial"
DOCKER_IMAGE_TAGS = {"amd64": "latest", "arm64": "latest"}
# settings 未配置 docker_image 时的兜底值（与 tca-localscan 的 SAAS_DEFAULT_DOCKER_IMAGE 对齐）
DEFAULT_DOCKER_IMAGE = "tencenttca/tca-client-trial:latest"

# ── Docker 容器内挂载路径（对齐官网 saas/private 规范）──
CONTAINER_DATA_DIR = "/workspace/tca/codedog/data"
CONTAINER_SOURCE_DIR = "/workspace/sourcedir"

# ── 零配置兜底使用的默认分析方案标签 ──
DEFAULT_SCHEME_LABEL = "cbsec-o"
# 敏感信息检测
SENSITIVE_INFO_SCHEME_LABEL = "cnb-b"

# ── TCA 服务端 / 站点 ──
# settings 未配置 server_url 时的兜底值
DEFAULT_SERVER_URL = "https://tca.tencent.com"
# 生成网页链接的站点基址（空串表示由 server_url 推导）
WEB_BASE = "https://tca.tencent.com"
# 获取个人令牌（plugin_token）的页面说明
TOKEN_PAGE_HINT = "https://tca.tencent.com → 个人中心 → 个人令牌 → 复制插件令牌"
# server_url 是否强制 https
REQUIRE_HTTPS = True
# 推广链接（报告页脚 / 结果提示）
PROMO_LINK = "https://tca.tencent.com/"

# ── 使用情况上报 ──
# 地址留空 = 不上报（所有上报函数直接返回，不起线程）。确定公网地址后在此填写（必须 https）。
USAGE_REPORT_URL = ""

# ── settings.yaml 字段（对齐 tca-localscan）──
# 可分层字段：全局 / 项目级都可写，项目级非空优先
LAYERED_FIELDS = (
    "plugin_token",
    "server_url",
    "org_sid",
    "team_name",
    "scheme_id",
    "scheme_scope",
    "docker_image",
    # 本地扫描路径过滤（正则，逗号分隔；命令行 --regex-include / --regex-exclude 优先）
    "regex_include",
    "regex_exclude",
)
# 运行时开关字段（项目级优先；宽松解析为 bool）
RUNTIME_FLAG_FIELDS = ("use_local_tools",)
# 项目级覆盖时打印提示的字段（会改变网络目标或执行内容）
SENSITIVE_OVERRIDE_FIELDS = ("server_url", "docker_image")
# init-config 生成模板的字段（有序）
SETTINGS_TEMPLATE_FIELDS = (
    "plugin_token",
    "org_sid",
    "team_name",
    "scheme_id",
    "server_url",
    "docker_image",
    "use_local_tools",
    "regex_include",
    "regex_exclude",
)
# 模板默认值（未列出的字段为空）
SETTINGS_TEMPLATE_DEFAULTS = {
    "server_url": DEFAULT_SERVER_URL,
    "docker_image": DEFAULT_DOCKER_IMAGE,
    "use_local_tools": False,
}
# 完整配置模式（使用用户方案 scheme_id）需要的字段
FULL_CONFIG_REQUIRED_FIELDS = ("plugin_token", "org_sid", "scheme_id")

SETTINGS_YAML_HEADER = """\
# TCA分析引擎配置（SaaS 版）
#
# 全局配置：~/.tca/saas/settings.yaml
# 项目配置：<项目根>/.codebuddy/.tca/settings.yaml（所有字段均可写；项目级非空字段优先生效）
#
# 字段说明：
#   plugin_token   个人插件令牌（获取：https://tca.tencent.com → 个人中心 → 个人令牌）
#                  令牌只需写在本文件中，请勿粘贴到对话里
#   org_sid        团队编号（团队 URL 中 /t/<org_sid>/ 部分）
#   team_name      项目名称（远端 API CLI 必填；本地扫描仅项目方案需要）
#   scheme_id      分析方案 ID（留空则使用默认安全方案兜底扫描）
#   server_url     TCA 服务地址（默认 https://tca.tencent.com）
#   docker_image   客户端镜像（默认 tencenttca/tca-client-trial:latest）
#   use_local_tools  true 时跳过工具拉取，使用本地已有工具（离线场景）
#   regex_include  只分析这些路径（正则，基于项目根的相对路径，英文逗号分隔；与扫描范围取交集）
#   regex_exclude  额外过滤路径（正则，英文逗号分隔；追加到内置默认过滤列表），
#                  例如 'node_modules/.*,dist/.*,vendor/.*'
#                  含反斜杠的正则请用单引号包裹（如 'src/main\\.py'），双引号内的 \\. 不是合法 YAML 转义
#
# 提示：项目级覆盖 server_url / docker_image 会改变令牌发送目标或执行的镜像，
#       请只在可信项目中使用。
"""
