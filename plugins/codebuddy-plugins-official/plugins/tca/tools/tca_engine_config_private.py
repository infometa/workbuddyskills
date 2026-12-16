#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCA分析引擎配置 —— Private 版（私有化部署）。

这是【插件发布物料】，不是用户运行时配置。由 tca_engine_config.py 按
edition=private 加载（项目级 .codebuddy/.tca/settings.yaml 的 edition 或 ~/.tca/active_edition 为 private 时）。

【私有化的特殊性】
客户端二进制包、Docker 镜像、客户端版本号都由客户自建的 TCA Server / 制品库 / 镜像仓库提供，
插件端无法预置默认值。运行时按以下顺序解析（对齐 tca-localscan 的 tca_provision）：

  - server_url（必填）   settings.yaml（项目级优先，其次全局）；无公网默认值
  - Docker 镜像          settings.docker_image → Server dockerimages 接口按架构挑选 → 降级二进制模式
  - 二进制客户端         settings.download_base + puppy_version 按 PRIVATE_CLIENT_FILE_NAMES 拼 URL
                         → Server latestversion + versions/<v>/files 接口挑选安装包
  - config.ini           ~/.tca/private/docker_mode/config.ini → Server scanconfigini 接口自动拉取
                         → 手动放置引导

用户运行时配置存放在 ~/.tca/private/settings.yaml（全局）与 <项目>/.codebuddy/.tca/settings.yaml（项目级，非空字段优先）。
"""

from pathlib import Path

# ── 版本身份 ──
EDITION_NAME = "private"
EDITION_DISPLAY = "私有化版"

# ── 通用物料根目录（Private 版独立子目录，与 saas 及 tca-localscan 共用 ~/.tca/<edition> 布局）──
TCA_HOME = Path.home() / ".tca" / "private"

# ── 客户端版本：无预置值，由 settings.puppy_version 或 Server latestversion 接口提供 ──
PUPPY_VERSION = ""

# ── 二进制下载前缀：无预置值，由 settings.download_base 提供 ──
_DOWNLOAD_BASE = ""

# ── 各架构二进制客户端 URL 模板：无预置值（private 在运行时按 download_base 拼装或走 Server 接口）──
TCA_CLIENT_URL_TEMPLATES = {
    "linux_x86_64":   "",
    "linux_aarch64":  "",
    "darwin_x86_64":  "",
    "darwin_aarch64": "",
    "windows":        "",
}

# ── settings.download_base 下各架构安装包文件名（与 Server versions/<v>/files 返回的命名一致）──
# download_base 解析规则：
#   - 含 {file} / {version} 占位符时按模板替换；
#   - 否则拼为 <download_base>/<file>，若填写了 puppy_version 则追加 ?version=<puppy_version>。
# 制品库命名不同时，可用占位符模板自定义；或留空 download_base 改走 Server 接口。
PRIVATE_CLIENT_FILE_NAMES = {
    "linux_x86_64":   "x86_64-linux-release_private.zip",
    "linux_aarch64":  "aarch64-linux-release_private.zip",
    "darwin_x86_64":  "x86_64-mac-release_private.zip",
    "darwin_aarch64": "x86_64-mac-release_private.zip",
    "windows":        "AMD64-windows-release_private.zip",
}

# ── Docker 镜像：无预置值，由 settings.docker_image 或 Server dockerimages 接口提供 ──
DOCKER_IMAGE_BASE = ""
DOCKER_IMAGE_TAGS = {"amd64": "amd64-latest", "arm64": "arm64-latest"}
DEFAULT_DOCKER_IMAGE = ""

# ── 以下为 TCA 客户端通用契约，与 SaaS 版一致 ──
CONTAINER_DATA_DIR = "/workspace/tca/codedog/data"
CONTAINER_SOURCE_DIR = "/workspace/sourcedir"

DEFAULT_SCHEME_LABEL = "cbsec-o"
SENSITIVE_INFO_SCHEME_LABEL = "cnb-b"

# ── TCA 服务端 / 站点 ──
# 私有化无默认值：server_url 必须由用户在 settings.yaml 中提供
DEFAULT_SERVER_URL = ""
# 空串表示网页链接站点由 server_url 推导
WEB_BASE = ""
TOKEN_PAGE_HINT = "<你的 TCA 站点> → 个人中心 → 个人令牌 → 复制插件令牌"
# 私有化允许 http（内网部署常见），使用 http 时打印告警
REQUIRE_HTTPS = False
# 私有化不展示公网推广链接
PROMO_LINK = ""

# ── 使用情况上报：私有化关闭 ──
USAGE_REPORT_URL = ""

# ── settings.yaml 字段（对齐 tca-localscan）──
LAYERED_FIELDS = (
    "plugin_token",
    "server_url",
    "org_sid",
    "team_name",
    "scheme_id",
    "scheme_scope",
    "docker_image",
    "puppy_version",
    "download_base",
    # 本地扫描路径过滤（正则，逗号分隔；命令行 --regex-include / --regex-exclude 优先）
    "regex_include",
    "regex_exclude",
)
RUNTIME_FLAG_FIELDS = ("use_local_tools",)
SENSITIVE_OVERRIDE_FIELDS = ("server_url", "docker_image", "download_base", "puppy_version")
SETTINGS_TEMPLATE_FIELDS = (
    "server_url",
    "plugin_token",
    "org_sid",
    "team_name",
    "scheme_id",
    "docker_image",
    "puppy_version",
    "download_base",
    "use_local_tools",
    "regex_include",
    "regex_exclude",
)
SETTINGS_TEMPLATE_DEFAULTS = {
    "use_local_tools": False,
}
FULL_CONFIG_REQUIRED_FIELDS = ("server_url", "plugin_token", "org_sid", "scheme_id")

SETTINGS_YAML_HEADER = """\
# TCA分析引擎配置（私有化版）
#
# 全局配置：~/.tca/private/settings.yaml
# 项目配置：<项目根>/.codebuddy/.tca/settings.yaml（所有字段均可写；项目级非空字段优先生效）
#
# 字段说明：
#   server_url     【必填】私有化 TCA 服务地址，例如 https://tca.example.com
#   plugin_token   个人插件令牌（获取：<TCA 站点> → 个人中心 → 个人令牌）
#                  令牌只需写在本文件中，请勿粘贴到对话里
#   org_sid        团队编号（团队 URL 中 /t/<org_sid>/ 部分）
#   team_name      项目名称（远端 API CLI 必填；本地扫描仅项目方案需要）
#   scheme_id      分析方案 ID（留空则使用默认安全方案兜底扫描）
#   docker_image   客户端镜像（留空则向 server 查询；查询失败降级为二进制模式）
#   puppy_version  客户端版本（与 download_base 一起使用；留空则向 server 查询最新版本）
#   download_base  二进制安装包下载目录（留空则向 server 查询安装包）
#   use_local_tools  true 时跳过工具拉取，使用本地已有工具（离线场景）
#   regex_include  只分析这些路径（正则，基于项目根的相对路径，英文逗号分隔；与扫描范围取交集）
#   regex_exclude  额外过滤路径（正则，英文逗号分隔；追加到内置默认过滤列表），
#                  例如 'node_modules/.*,dist/.*,vendor/.*'
#                  含反斜杠的正则请用单引号包裹（如 'src/main\\.py'），双引号内的 \\. 不是合法 YAML 转义
#
# 环境变量 TCA_VERIFY_SSL=false 可关闭 HTTPS 证书校验（自签证书场景，不推荐）。
# 提示：项目级覆盖 server_url / docker_image / download_base / puppy_version 会改变
#       令牌发送目标或执行的程序，请只在可信项目中使用。
"""
