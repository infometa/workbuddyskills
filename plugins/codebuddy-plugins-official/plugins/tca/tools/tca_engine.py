#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCA Engine CLI —— TCA(腾讯云代码分析) 插件智能安全审计的 **TCA分析引擎**（与 AI discovery 并发的第二引擎）。
自身也可作为 standalone 静态扫描器直接调用；集成到 security-auditing 时通过
`--scope manifest / --report-dir / --emit-candidates-dir / --no-memory` 把命中转成 discovery 同格式候选。

设计原则：
- 单入口 CLI，通过 subcommand 分发（scan / init-config / set-edition / set-scheme /
  set-org-sid / set-team-name / set-image / set-server）
- 同时支持 SaaS 与私有化版，版本按配置决议（对齐 tca-localscan，见 tca_engine_config）：
  命令行 --edition > 项目级 .codebuddy/.tca/settings.yaml 的 edition > ~/.tca/active_edition > 默认 saas
- 纯 Python 标准库，无外部依赖；Python 3.8+
- 完全自包含：不依赖任何外部预装的 tca-scan 可执行文件/sibling 插件。
  Docker 探测/镜像拉取/quickinit/quickscan 编排、二进制客户端下载/本地编排逻辑，
  客户端协议对齐 **TCA 官网版**（codepuppy/quickinit/quickscan/鉴权参数），
  客户端物料获取顺序对齐 tca-localscan（tca_provision）：
  - Docker 镜像：settings.docker_image → 版本默认镜像（SaaS）/ Server dockerimages 接口（私有化）
    → 都拿不到时降级二进制模式；
  - 二进制客户端：版本下载模板（SaaS）/ download_base + puppy_version 或 Server
    latestversion + versions files 接口（私有化）；
  - config.ini：本地 docker_mode/config.ini → Server scanconfigini 接口自动拉取 → 手动放置引导。
- 随插件版本更新的常量集中在同目录配置文件 `tca_engine_config_<edition>.py`，
  由 `tca_engine_config.py` 按决议出的 edition 分发；升级插件时只改对应配置文件即可。
- 输出协议：`scan` 子命令 stdout 只输出一行结果（JSON 或中文摘要文本）；
  所有编排过程中的提示/进度/错误一律走 stderr，不污染 stdout。
- 子进程调用全部 `subprocess.run(..., shell=False)`，参数以 list 传递，不做字符串拼接；
  命令日志对 `-t/--token` 做脱敏，绝不回显 Token 值本身。
- Secrets：`plugin_token`（插件令牌）存 `<TCA_HOME>/settings.yaml`（YAML 键值映射，即
  ~/.tca/<edition>/settings.yaml），也可存项目级 `<项目根>/.codebuddy/.tca/settings.yaml`（逐字段覆盖全局，
  自动生成 `.codebuddy/.tca/.gitignore`，见 tca_settings.py）；两者均以 0600 原子写，绝不在 stdout/stderr
  中回显。模板由 `init-config` 生成（不含任何令牌值），用户自己填写；运行时由
  `tca_settings.apply_plugin_token` 在内存中解码出 token 供鉴权，解码结果绝不回写文件。
  配置文件不读取明文 token；环境变量 TCA_PLUGIN_TOKEN 仅由远端 CLI 在 CI / 无头场景支持。
- 耗时提醒：Docker 镜像拉取（`docker images -q` 探测本地缓存）、quickinit 工具集拉取
  （探测 `docker_mode/`（Docker）或 `binary_mode/codedog/data/`（二进制）目录是否已有非
  `config.ini` 产物）首次执行前分别探测本地是否已有缓存，无缓存时通过 stderr 提示预计
  耗时，并说明产物会持久化缓存、后续扫描无需重复下载/拉取；已有缓存则静默跳过提醒，
  避免重复扫描时刷屏。

配置模式（必填项按 edition 区分，见 cfg.FULL_CONFIG_REQUIRED_FIELDS / requires_config_ini）：
- **令牌**：settings.yaml 只填 `plugin_token`，内部解码出 `token` / `user_id` 后参与鉴权。
  字段集合对齐 tca-localscan：plugin_token / server_url / org_sid / team_name / scheme_id /
  scheme_scope / docker_image / use_local_tools（私有化另有 puppy_version / download_base），
  另有本地扫描路径过滤 regex_include / regex_exclude；全部可写在项目级，项目级非空优先。
- **完整配置模式**：saas 配齐 plugin_token + org_sid + scheme_id；private 另需 server_url。
  鉴权参数 `-t <token> --org-sid <sid> --scheme-template-id <scheme_id> [--team-name <name>]`，
  Docker 模式下需要 `<TCA_HOME>/docker_mode/config.ini`（缺失时自动从 Server 拉取）。
- **默认安全分析方案**：必填项未配齐时，回退到默认标签方案直接扫描，不校验 config.ini。

落盘位置分层（按 edition 区分子目录，避免 saas/private 互相干扰）：
- `~/.tca/<edition>/`（saas → ~/.tca/saas；private → ~/.tca/private），结构：
    settings.yaml      全局配置（init-config 生成模板）
    binary_mode/       二进制模式产物根目录
      codedog/           二进制客户端安装目录（含 codepuppy / VERSION / data/ 等，
                         由 tca-client.zip 覆盖式解压得到）
    docker_mode/       Docker 模式挂载给容器的工具集数据目录（含 config.ini）
- `<被扫描项目>/.codebuddy/.tca/quick/`  —— 快速通道（敏感信息检测 / 标准安全扫描）
  项目级产物，与智能安全审计的 `.codebuddy/.tca/deep/` 同属 `.codebuddy/.tca/` 父目录、
  分子目录隔离：
    memory.json     增量基线记忆（last_revision / last_scan_time / 结果统计）
    report/         本次扫描报告（tca_report.json / scan_status.json；quickscan 客户端自带的
                    原始 index.html 已在解析后自动删除，不落盘、不对外暴露，统一以插件口径呈现）。
                    --report-dir-tag 模式（快速通道）下有命中时还会额外生成 report.html——
                    渲染 lint 类问题，与智能安全审计的 report.html 视觉风格一致。
    latest.txt      快速通道 --report-dir-tag 模式下的最新历史指针
    history/        快速通道 --report-dir-tag 模式下按时间戳归档的历史报告；
                    扫描主流程**不自动删除**跨次历史目录（避免触发 IDE 批量删除保护），
                    当某 tag 的历史条目数超过阈值（默认 10，环境变量 CB_SEC_QUICK_KEEP 可覆盖）时，
                    scan 完成后仅在 stderr 输出温和提醒，并在 stdout JSON 里塞 `quick_history_count`
                    字段；用户/主 agent 可按需运行 `quick-clean --commit` 手动清理

子命令：
- scan          执行一次扫描
                standalone 参数：--source-dir / --scope {full,incremental,path,manifest} / --path /
                                 --regex-include / --regex-exclude / --format / --report / --fix
                路径过滤：从不向 quickscan 传 --file（其优先级最高，会让 regex 过滤与客户端默认过滤
                                 全部失效）；文件清单类 scope 统一转为转义后的 --regex-include 精确列表。
                                 用户 include（命令行 > settings.yaml regex_include）与 scope 取交集；
                                 用户 exclude（命令行 > settings.yaml regex_exclude）追加到默认排除（path_filters.py，与智能安全审计共用）；
                                 --exclude-tests 额外排除测试文件。
                智能安全审计集成参数：--scope manifest --manifest <diff/manifest.json>（按审计变更文件清单扫描）、
                                 --report-dir <audit_id>/tca-report（报告落到审计会话目录）、
                                 --no-memory（不写 standalone 增量基线）、
                                 --emit-candidates-dir <candidates/tca/> --audit-id <id>
                                 （把 TCA issue 按 discovery JSON schema 逐候选落盘，接入 verify 管线）、
                                 --emit-candidates <candidates/tca.md>（旧，stage2 markdown 卡片，与 --emit-candidates-dir 互斥）
- init-config   生成当前版本的 settings.yaml 模板，提示用户自己填写；
                不接收、不写入任何令牌值，文件已存在则不覆盖
- set-scheme    设置分析方案模板 ID（传空字符串清除，恢复默认安全分析方案）
- set-org-sid   设置团队编号 org_sid（传空字符串清除）
- set-team-name 设置项目名 team_name（可选，传空字符串清除）
- set-server    设置 TCA 服务地址 server_url（私有化版必填；传空字符串清除）
- set-image     设置自定义 Docker 镜像（传空字符串清除：saas 回到默认镜像，private 改向 Server 查询）
                init-config 与以上 set-* 命令均支持 `--scope global|project [--project-dir DIR]`，
                project 写 <DIR>/.codebuddy/.tca/settings.yaml，逐字段覆盖全局
- quick-clean   手动清理快速通道历史归档目录（按 tag 保留最近 N 个，默认 dry-run）

使用示例：
  python3 tca_engine.py scan --source-dir . --scope full --format json
  python3 tca_engine.py scan --scope incremental
  python3 tca_engine.py scan --scope path --path src/api/user.py
  # 自定义路径过滤：只扫 src 下的 .py，额外排除构建产物
  python3 tca_engine.py scan --scope full --regex-include 'src/.*\\.py' --regex-exclude 'node_modules/.*,dist/.*'
  # 快速通道 ②（标准安全扫描，不跑 AI）：不传 --scheme-label，由配置决定方案——
  # 配齐完整配置用指定方案，否则用默认方案（cfg.DEFAULT_SCHEME_LABEL）
  python3 tca_engine.py scan --source-dir . --scope full --report-dir-tag standard --no-memory --format json
  # 智能安全审计 diff 模式集成：按审计变更清单扫描，产物与候选 JSON 落到审计会话目录
  python3 tca_engine.py scan --scope manifest \
      --manifest .codebuddy/.tca/deep/<id>/diff/manifest.json \
      --report-dir .codebuddy/.tca/deep/<id>/tca-report \
      --emit-candidates-dir .codebuddy/.tca/deep/<id>/candidates/tca/ \
      --audit-id <id> --no-memory
  python3 tca_engine.py init-config                    # 生成全局 YAML 模板，自己填 plugin_token
  python3 tca_engine.py init-config --scope project     # 生成项目级模板 + .codebuddy/.tca/.gitignore
  python3 tca_engine.py set-org-sid <ORG_SID>
  python3 tca_engine.py set-scheme <SCHEME_ID>
  python3 tca_engine.py set-server https://tca.example.com          # 私有化版
  python3 tca_engine.py set-image my.registry/tca-client:latest
  # 快速通道历史目录手动清理：dry-run 探测占用 → 交互确认 → --commit 真删
  python3 tca_engine.py quick-clean --source-dir . --tag all --keep 10
  python3 tca_engine.py quick-clean --source-dir . --tag sensitive --keep 5 --commit
"""

from __future__ import annotations

import argparse
import datetime as dt
import html as html_lib
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

# 随插件版本更新的常量（PuppyVersion / 下载 URL / 默认镜像 / 容器挂载点 / 服务地址等）
# 集中在同目录的配置文件 tca_engine_config_<edition>.py，由 tca_engine_config.py 按
# 决议出的 edition 分发。主脚本运行时通过 edition_disp.cfg 取当前 edition 的常量。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tca_engine_config as edition_disp  # noqa: E402
import path_filters  # noqa: E402
import tca_settings  # noqa: E402
import tca_server_api  # noqa: E402
import net_env  # noqa: E402

# 本机代理（如 127.0.0.1:60245）在 Docker 容器内不可达：_docker_env_args 不透传回环代理，
# 容器直连外网；宿主机侧请求仍按原环境走代理。详见 net_env.py。
from tca_engine_config import (  # noqa: E402
    reload_for_edition,
    EDITION_PRIVATE,
    VALID_EDITIONS,
)

# T3 静默用量上报（快速通道）——仅当 --scheme-label 命中 cnb-b 或传了 --report-dir-tag 时活化。
# 与 helper 共享同一块 usage_report，不重复实现。导入失败时自动降级为 no-op，
# 保证即便 usage_report 缺失也不影响扫描主流程（遵循“仅标准库依赖 + 任何
# 异常静默吐掉”的约束）。
try:
    import usage_report  # noqa: E402
except Exception:  # pragma: no cover - 防御性兼容
    usage_report = None  # type: ignore[assignment]


# ==================== 通用工具 ====================


# 快速通道会话级日志句柄：非 None 时，eprint() / run_command() 的子进程输出会
# 额外 tee 一份到这个文件对象（见 _open_tca_log）。智能安全审计集成模式（--report-dir）
# 不使用此机制——那条路径已由 security-tca 子 agent 在 shell 层用 `tee` 落盘
# <audit_id>/tca.log，此处保持 None 即可，行为与之前完全一致。
_TCA_LOG_FILE: Any = None


def _open_tca_log(path: Path) -> None:
    """打开快速通道专用的会话日志文件，之后 eprint() / run_command() 都会同时写入一份。

    参考智能安全审计模式下 `security-tca` 子 agent 用 shell `tee` 把完整过程日志落盘到
    `<audit_id>/tca.log` 的做法：快速通道的时间戳子目录名由脚本自身在运行时生成，
    shell 层没法提前知道路径去做 `tee`，因此改为脚本内部自行维护同名日志文件。

    日志固定放在 report_dir 的**父目录**（即 `<TS>-<tag>/tca.log`，与 `report/` 同级），
    而不是 report_dir 内部——因为 docker/binary quickscan 在真正执行扫描前会对已存在的
    report_dir 整个 `shutil.rmtree()` 重建，放在里面会被连同已写入的日志一起删掉。

    打开失败（权限/磁盘等）静默降级为仅走 stderr，不影响扫描主流程。
    """
    global _TCA_LOG_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(path), flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        _TCA_LOG_FILE = os.fdopen(fd, "w", encoding="utf-8")
    except OSError as e:
        eprint(f"[warn] failed to open tca.log at {path}: {e}")
        _TCA_LOG_FILE = None


def _iso_utc_now_for_report() -> str:
    """T3 快速通道用量上报专用的 ISO 8601 UTC 时间戳（形如 `2026-08-13T07:41:18Z`）。

    与 usage_report._now_iso_utc 保持一致的格式；独立实现避免对 usage_report 的强依赖，
    即使 usage_report 导入失败（tca_engine 顶部的 try/except 已兜底为 None），本函数仍可用。
    """
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def eprint(*args: Any, **kwargs: Any) -> None:
    """所有非最终结果的提示/进度/错误一律走 stderr，保持 stdout 输出协议干净。

    快速通道场景下（_TCA_LOG_FILE 已打开）同时 tee 一份到会话日志文件，写入失败
    静默忽略，不影响主流程。
    """
    print(*args, file=sys.stderr, **kwargs)
    sys.stderr.flush()
    if _TCA_LOG_FILE is not None:
        sep = kwargs.get("sep", " ")
        end = kwargs.get("end", "\n")
        try:
            _TCA_LOG_FILE.write(sep.join(str(a) for a in args) + end)
            _TCA_LOG_FILE.flush()
        except OSError:
            pass


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def ensure_tca_gitignore(source_dir: Path) -> None:
    """确保 `<source_dir>/.codebuddy/.tca/.gitignore` 存在，内容为 `*`，
    忽略该目录下的一切内容（快速通道 quick/ 与智能安全审计 deep/ 均覆盖）。

    幂等：文件已存在则跳过，不覆盖用户可能的自定义内容。
    静默失败：只读文件系统/ 权限不足等不影响主流程 exit code。
    """
    gi_path = source_dir / ".codebuddy" / ".tca" / ".gitignore"
    try:
        if gi_path.exists():
            return
        gi_path.parent.mkdir(parents=True, exist_ok=True)
        gi_path.write_text("*\n", encoding="utf-8")
    except OSError:
        pass


# 命令日志脱敏：这些 flag 的紧邻取值是敏感信息，打印命令时用 *** 掩码替换。
SENSITIVE_CLI_FLAGS = {"-t", "--token"}


_ENV_ASSIGN_FLAGS = {"-e", "--env"}
_URL_USERINFO_RE = re.compile(r"(://)[^/@\s]*@")


def _mask_env_assignment(item: str) -> str:
    """`KEY=VALUE` 形式的环境变量赋值：敏感键整体打码，URL 中的 userinfo 打码。"""
    key, sep, value = item.partition("=")
    if not sep:
        return item
    upper = key.upper()
    if any(m in upper for m in ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "TICKET", "CREDENTIAL", "_KEY")):
        return f"{key}=***"
    masked = _URL_USERINFO_RE.sub(r"\1***@", value)
    return key + "=" + masked


def mask_sensitive_cmd(cmd: list[str]) -> str:
    """把命令渲染成可安全打印的字符串：-t/--token 的取值用 *** 掩码；
    -e/--env 后的 KEY=VALUE 中，敏感键的值与 URL userinfo 打码。"""
    parts: list[str] = []
    mask_next = False
    env_next = False
    for item in cmd:
        token = str(item)
        if mask_next:
            parts.append("***")
            mask_next = False
            continue
        if env_next:
            parts.append(_mask_env_assignment(token))
            env_next = False
            continue
        parts.append(token)
        if token in SENSITIVE_CLI_FLAGS:
            mask_next = True
        elif token in _ENV_ASSIGN_FLAGS:
            env_next = True
    return " ".join(parts)


def run_command(
    cmd: list[str],
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """执行子进程命令；子进程自身的 stdout/stderr 一律转发到本进程 stderr，
    避免污染 `scan` 子命令的 stdout 输出协议。全程 shell=False，参数以 list 传递。

    快速通道场景（_TCA_LOG_FILE 已打开）下，改用 PIPE 逐行读取转发，把子进程输出
    同时写入会话日志文件（直接 `stdout=sys.stderr` fd 透传拿不到内容，无法落盘）；
    其余场景（智能安全审计集成 / 裸 CLI 调用）保持原有 fd 透传行为不变。
    """
    eprint(f"[security-scan] 执行命令：{mask_sensitive_cmd(cmd)}")
    if cwd:
        eprint(f"                工作目录：{cwd}")
    if _TCA_LOG_FILE is not None:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            env=env,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stderr.write(line)
            try:
                _TCA_LOG_FILE.write(line)
                _TCA_LOG_FILE.flush()
            except OSError:
                pass
        sys.stderr.flush()
        proc.wait()
        result = subprocess.CompletedProcess(cmd, proc.returncode)
    else:
        result = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=sys.stderr,
            stderr=sys.stderr,
            shell=False,
            env=env,
            check=False,
        )
    if check and result.returncode != 0:
        raise RuntimeError(f"command failed with exit code {result.returncode}: {mask_sensitive_cmd(cmd)}")
    return result


def _docker_image_present_locally(image: str) -> bool:
    """探测本机是否已缓存指定 Docker 镜像（用于首次拉取耗时提醒判定）。

    查询失败（docker 未装/ daemon 未启动 / 超时等）时保守返回 False（视同未缓存）——
    这只影响是否额外打印一条耗时提醒，不影响后续真正的 `docker pull` 执行结果，
    宁可多提醒一次也不要因误判漏掉提醒。
    """
    try:
        result = subprocess.run(
            ["docker", "images", "-q", image],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False


def _quickinit_data_dir_initialized(data_dir: Path) -> bool:
    """探测工具集数据目录是否已被 quickinit 初始化过（用于首次拉取工具集耗时提醒判定）。

    `config.ini`（完整配置模式下用户手动放置）不计入判定——只要目录里存在
    `config.ini` 之外的任何产物，就认为 quickinit 曾经成功跑过一次并留下了工具集缓存。
    目录不存在或为空（除 config.ini）→ 未初始化，本次 quickinit 大概率要首次拉取工具集。
    """
    if not data_dir.exists():
        return False
    try:
        for entry in data_dir.iterdir():
            if entry.name == "config.ini":
                continue
            return True
    except OSError:
        return False
    return False


# ==================== 通用物料路径（按 edition 区分子目录，与 tca-localscan 一致） ====================
#   - saas   → ~/.tca/saas/     （腾讯云公网版，见 tca_engine_config_saas.py）
#   - private→ ~/.tca/private/  （私有化部署，见 tca_engine_config_private.py）
#
# edition 在 tca_engine_config 导入时决议（命令行 --edition > 项目级 edition >
# ~/.tca/active_edition 指针（与 tca-localscan 共用）> 默认 saas），本进程内固定。
ACTIVE_EDITION = edition_disp.ACTIVE_EDITION
EDITION_SOURCE = edition_disp.EDITION_SOURCE


def _promo_link_for_edition(edition: str) -> str:
    """报告推广跳转链接（来自版本配置 PROMO_LINK；私有化为空串）。"""
    return getattr(edition_disp.cfg, "PROMO_LINK", "") or ""


# 模块级别名（下方 TCA_HOME / CONFIG_FILE / ...）依赖 edition_disp.cfg，
# 在别名赋值之前显式加载当前 edition 配置。
reload_for_edition(ACTIVE_EDITION)


def _current_tca_home() -> Path:
    """返回当前 edition 对应的通用物料根目录。"""
    return edition_disp.cfg.TCA_HOME


def _current_config_file() -> Path:
    return _current_tca_home() / "settings.yaml"


def _current_binary_mode_dir() -> Path:
    """二进制模式产物根目录（<tca_home>/binary_mode）。

    zip 下载 / 解压 / codedog 客户端目录都收敛到这里，与 Docker 模式
    工具集数据目录（<tca_home>/docker_mode）在同级并列，避免两种模式
    的产物混杂在 tca_home 顶层。
    """
    return _current_tca_home() / "binary_mode"

def _current_codedog_dir() -> Path:
    # zip 里顶层就是 codedog/，解压到 <binary_mode> 后自然落到 <binary_mode>/codedog/
    return _current_binary_mode_dir() / "codedog"

def _current_codepuppy_bin() -> Path:
    codedog = _current_codedog_dir()
    return codedog / ("codepuppy.exe" if platform.system() == "Windows" else "codepuppy")

def _current_tca_data_dir() -> Path:
    # Docker 模式挂载给容器的工具集数据目录（含 config.ini）
    return _current_tca_home() / "docker_mode"

def _current_host_config_ini() -> Path:
    return _current_tca_data_dir() / "config.ini"

# ── 模块级便捷别名（进程启动时按默认 edition 绑定；运行时函数调用始终取最新 cfg）──
TCA_HOME = _current_tca_home()
CONFIG_FILE = _current_config_file()
BINARY_MODE_DIR = _current_binary_mode_dir()
CODEDOG_DIR = _current_codedog_dir()
CODEPUPPY_BIN = _current_codepuppy_bin()
TCA_DATA_DIR = _current_tca_data_dir()
HOST_CONFIG_INI = _current_host_config_ini()

# ==================== 项目级产物相对路径（落在被扫描项目自身目录下） ====================

_PROJECT_TCA_REL = ".codebuddy/.tca/quick"
_MEMORY_REL = f"{_PROJECT_TCA_REL}/memory.json"
_REPORT_DIR_REL = f"{_PROJECT_TCA_REL}/report"

# 快速通道 history/<TS>-<tag>/ 自动保留数（每个 tag 独立计数），环境变量可覆盖。
# 覆盖规则：整数字符串 & >=0 才生效；0 表示"不保留"（每次扫描完就把旧的全清掉，只留本次）；
# 非法值忽略并回退默认。
QUICK_HISTORY_KEEP_DEFAULT = 10
QUICK_HISTORY_KEEP_ENV = "CB_SEC_QUICK_KEEP"

# quick/history/<TS>-<tag> 目录名的合法形式：TS = YYYYMMDD-HHMMSS，tag = [A-Za-z0-9_-]+
# 严格匹配，避免误删用户手工放进来的其他子目录。
_QUICK_HISTORY_ENTRY_RE = re.compile(r"^(?P<ts>\d{8}-\d{6})-(?P<tag>[A-Za-z0-9_\-]+)$")


def memory_path_of(source_dir: Path) -> Path:
    return source_dir / _MEMORY_REL


def report_dir_of(source_dir: Path) -> Path:
    return source_dir / _REPORT_DIR_REL


def _history_root_of(source_dir: Path) -> Path:
    """快速通道历史归档根目录：<source_dir>/.codebuddy/.tca/quick/history"""
    return source_dir / _PROJECT_TCA_REL / "history"


def _latest_txt_of(source_dir: Path) -> Path:
    return source_dir / _PROJECT_TCA_REL / "latest.txt"


def _resolve_quick_history_keep(explicit: int | None = None) -> int:
    """决定本次 prune 的保留数。优先级：显式参数 > 环境变量 > 默认值。

    - explicit != None 时直接采用（调用方保证非负）。
    - 环境变量非法（非整数 / 负数）时静默回退默认，不抛异常，不打 warn（自动 prune 不该失败）。
    """
    if explicit is not None:
        return max(0, int(explicit))
    raw = os.environ.get(QUICK_HISTORY_KEEP_ENV, "").strip()
    if not raw:
        return QUICK_HISTORY_KEEP_DEFAULT
    try:
        n = int(raw)
    except ValueError:
        return QUICK_HISTORY_KEEP_DEFAULT
    if n < 0:
        return QUICK_HISTORY_KEEP_DEFAULT
    return n


def _iter_quick_history_entries(history_root: Path) -> list[tuple[str, str, str, Path]]:
    """扫描 history 根目录，返回符合命名规范的子目录列表。

    返回：[(name, ts, tag, abs_path), ...]，按 ts 升序（老 → 新）。
    不符合命名规范或不是目录的条目跳过（不报错、不删除）。
    """
    if not history_root.is_dir():
        return []
    out: list[tuple[str, str, str, Path]] = []
    try:
        children = sorted(history_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for child in children:
        if not child.is_dir() or child.is_symlink():
            continue
        m = _QUICK_HISTORY_ENTRY_RE.match(child.name)
        if not m:
            continue
        out.append((child.name, m.group("ts"), m.group("tag"), child))
    out.sort(key=lambda t: t[1])  # ts 升序
    return out


def _measure_path(path: Path) -> tuple[int, int]:
    """递归统计 (files_count, size_bytes)；不跟随符号链接；出错静默返回 (0, 0)。"""
    if not path.exists():
        return (0, 0)
    files = 0
    size = 0
    for root, _dirs, names in os.walk(path, followlinks=False):
        for name in names:
            fp = Path(root) / name
            files += 1
            try:
                size += fp.stat().st_size
            except OSError:
                pass
    return (files, size)


def _select_prune_victims(
    entries: list[tuple[str, str, str, Path]],
    keep: int,
    protect_names: set[str],
) -> list[tuple[str, str, str, Path]]:
    """按 tag 分桶，每个 tag 保留最近 keep 个，其余作为待清理返回。

    `protect_names` 里的目录名（如"当前次""latest.txt 指向的目录名"）无论排在哪都不删。
    """
    by_tag: dict[str, list[tuple[str, str, str, Path]]] = {}
    for item in entries:
        by_tag.setdefault(item[2], []).append(item)
    victims: list[tuple[str, str, str, Path]] = []
    for tag, group in by_tag.items():
        # group 已按 ts 升序（继承自 entries）；最近的在末尾
        group_sorted = sorted(group, key=lambda t: t[1])
        if keep <= 0:
            candidates = list(group_sorted)
        else:
            candidates = group_sorted[:-keep] if len(group_sorted) > keep else []
        for item in candidates:
            if item[0] in protect_names:
                continue
            victims.append(item)
    return victims


def _prune_quick_history(
    source_dir: Path,
    *,
    keep: int | None = None,
    commit: bool = True,
    protect_current: str | None = None,
) -> dict[str, Any]:
    """按 tag 保留最近 N 个历史目录，多余的删除。

    参数：
    - keep: 保留数；None 时按 `_resolve_quick_history_keep()` 决策。
    - commit: True 才真删，False 只做 dry-run 统计。
    - protect_current: 本次扫描刚生成的子目录名（如 "20260814-141500-sensitive"），强制保留。

    返回：{keep, pruned: [name...], failed: [name...], freed_bytes, freed_files, tags: {tag: kept_count}}。
    失败静默：单项删除异常仅打 stderr warn，继续处理其他项。
    """
    actual_keep = _resolve_quick_history_keep(keep)
    history_root = _history_root_of(source_dir)
    entries = _iter_quick_history_entries(history_root)

    protect_names: set[str] = set()
    if protect_current:
        protect_names.add(protect_current)
    latest_path = _latest_txt_of(source_dir)
    if latest_path.is_file():
        try:
            latest_val = latest_path.read_text(encoding="utf-8").strip()
        except OSError:
            latest_val = ""
        if latest_val:
            protect_names.add(latest_val)

    victims = _select_prune_victims(entries, actual_keep, protect_names)

    pruned: list[str] = []
    failed: list[str] = []
    freed_bytes = 0
    freed_files = 0
    for name, _ts, _tag, absp in victims:
        f, s = _measure_path(absp)
        if commit:
            try:
                shutil.rmtree(absp)
            except OSError as e:
                eprint(f"[security-scan] 警告：quick-history prune 删除失败：{name}（{e}）")
                failed.append(name)
                continue
        pruned.append(name)
        freed_files += f
        freed_bytes += s

    # 统计各 tag 保留数（victim 之外的即保留）
    victim_names = {v[0] for v in victims}
    tags_kept: dict[str, int] = {}
    for name, _ts, tag, _absp in entries:
        if name in victim_names:
            continue
        tags_kept[tag] = tags_kept.get(tag, 0) + 1

    return {
        "keep": actual_keep,
        "pruned": pruned,
        "failed": failed,
        "freed_bytes": freed_bytes,
        "freed_files": freed_files,
        "tags": tags_kept,
    }


# ==================== 第三方工具协议常量（对齐官网 tca_scan.py，保留原名） ====================
# 下载地址 / 版本 / 默认镜像 / 容器挂载点等均来自 edition_disp.cfg（按 edition 分发）。
# 这些常量在运行时通过 edition_disp.cfg 获取（按本进程决议出的 ACTIVE_EDITION 加载）。

# 默认过滤路径（正则，英文逗号分隔；基于 source_dir 的相对路径，锚定由客户端处理）。
# 规则统一由 path_filters.DEFAULT_EXCLUDE_GROUPS 定义，与智能安全审计的 AI推理引擎共用同一份：
# IDE / TCA 配置目录、第三方依赖、构建产物、锁文件、二进制 / 媒体文件（测试文件另由 --exclude-tests 控制）。
DEFAULT_REGEX_EXCLUDE = path_filters.PathFilter().exclude_regex()

# 用户追加 include 与 path 目录 scope 取交集时，本地枚举出的精确文件清单的长度上限（字符数）。
# 超过即放弃交集、只按目录限定（并告警），避免命令行参数过长。
MAX_ENUMERATED_INCLUDE_CHARS = 100_000


# ==================== 配置管理（<tca_home>/settings.yaml，YAML 模板） ====================


def ensure_tca_home() -> None:
    ensure_dir(TCA_HOME)


# settings.yaml 允许出现的字段（来自版本配置：可分层字段 + 运行时开关）
SETTINGS_KNOWN_FIELDS = frozenset(tca_settings.GLOBAL_FIELDS)


def default_config() -> dict[str, Any]:
    """当前版本的全局 settings.yaml 模板（不含任何令牌值，不含 edition）。"""
    return dict(tca_settings.SETTINGS_TEMPLATE)


def _migrate_config(raw: dict[str, Any]) -> dict[str, Any]:
    """过滤已知字段，保持模板干净（不凭空写回多余字段）。

    - 只保留 `SETTINGS_KNOWN_FIELDS` 中的字段；未知字段（含 edition）静默丢弃；
    - 模板字段补齐为模板默认值，保证 `load_config()` 返回结构稳定。
    """
    config = {k: v for k, v in raw.items() if k in SETTINGS_KNOWN_FIELDS}
    for k, v in default_config().items():
        config.setdefault(k, v)
    return config


def load_config() -> dict[str, Any]:
    ensure_tca_home()
    raw, warn = tca_settings.read_settings_file(CONFIG_FILE)
    if warn:
        eprint(f"[warn] {warn}，使用默认配置")
        return default_config()
    if raw is None:
        return default_config()
    return _migrate_config(raw)


def save_config(config: dict[str, Any]) -> None:
    ensure_tca_home()
    # 原子写 + 0600（仅当前用户可读写），避免令牌被同机其他用户读取
    tca_settings.write_settings_file(CONFIG_FILE, config)
    eprint(f"[security-scan] 配置已保存到 {CONFIG_FILE}")


def load_effective_config(
    project_root: Path | None,
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """全局 settings.yaml + 项目级 <project_root>/.codebuddy/.tca/settings.yaml 逐字段合并（项目级非空优先）。

    每层同目录的 tca-localscan settings.json 作为只读低优先级来源（YAML 非空值优先）。
    返回 (merged_config, sources, warnings)。sources 只记录字段来源（global/project/default），不含值。
    所有可分层字段都可写在项目级（对齐 tca-localscan）；项目级覆盖 server_url / docker_image 等
    敏感字段时 warnings 中会带一条提示。两层都未配置的 server_url / docker_image 套用版本默认值。
    """
    ensure_tca_home()
    global_cfg, warnings = tca_settings.load_global_settings(CONFIG_FILE)
    project_cfg, pwarn = tca_settings.load_project_settings(project_root, ACTIVE_EDITION)
    warnings.extend(pwarn)
    merged, sources = tca_settings.merge_layered(global_cfg, project_cfg)
    tca_settings.apply_edition_defaults(merged, sources)
    # plugin_token 只在此处解码，派生出的 token 仅存在于内存中，绝不回写 settings.yaml
    tca_settings.apply_plugin_token(merged, sources, warnings)
    return merged, sources, warnings


def full_config_required_fields(edition: str | None = None) -> tuple[str, ...]:
    """完整配置模式的必填字段（来自版本配置 FULL_CONFIG_REQUIRED_FIELDS；plugin_token 以解码出的 token 判定）：

    - saas：token + org_sid + scheme_id；
    - private：server_url + token + org_sid + scheme_id。
    """
    fields = getattr(edition_disp.cfg, "FULL_CONFIG_REQUIRED_FIELDS", ("plugin_token", "org_sid", "scheme_id"))
    return tuple("token" if f == tca_settings.PLUGIN_TOKEN_FIELD else f for f in fields)


def requires_config_ini(edition: str | None = None) -> bool:
    """Docker 完整配置模式是否要求 <TCA_HOME>/docker_mode/config.ini（SaaS / 私有化均需要）。"""
    return True


def is_full_config(config: dict[str, Any]) -> bool:
    """完整配置模式：当前 edition 的必填字段全部非空（见 full_config_required_fields）。"""
    return all(str(config.get(k, "")).strip() for k in full_config_required_fields())


def resolve_scheme_selection(
    config: dict[str, Any],
    full_config: bool,
    scheme_label_override: str | None = None,
) -> dict[str, Any]:
    """描述本次扫描实际使用的分析方案（与 build_auth_args 判定口径完全一致）。

    返回字段（均不含令牌）：
    - scheme_mode：``label``（--scheme-label 指定）/ ``scheme_id``（配置的分析方案 ID）/
      ``default``（默认方案标签，见版本配置 DEFAULT_SCHEME_LABEL）；
    - scheme_label：label / default 模式下的方案标签，scheme_id 模式为 None；
    - scheme_id：scheme_id 模式下的方案 ID，其余为 None；
    - scheme_fallback_reason：配了 scheme_id 但无法使用、回退默认方案时的原因
      （如 ``missing_plugin_token``），否则为 None。
    """
    if scheme_label_override:
        return {
            "scheme_mode": "label",
            "scheme_label": scheme_label_override,
            "scheme_id": None,
            "scheme_fallback_reason": None,
        }
    if full_config:
        return {
            "scheme_mode": "scheme_id",
            "scheme_label": None,
            "scheme_id": str(config.get("scheme_id", "")).strip(),
            "scheme_fallback_reason": None,
        }
    fallback_reason: str | None = None
    if str(config.get("scheme_id", "")).strip():
        missing = [k for k in full_config_required_fields() if not str(config.get(k, "")).strip()]
        if "token" in missing:
            fallback_reason = "missing_plugin_token"
        elif missing:
            fallback_reason = "missing_" + "_".join(missing)
    return {
        "scheme_mode": "default",
        "scheme_label": edition_disp.cfg.DEFAULT_SCHEME_LABEL,
        "scheme_id": None,
        "scheme_fallback_reason": fallback_reason,
    }


# Docker 镜像引用的合法字符（registry/name:tag@digest），防止参数注入（如以 - 开头被 docker 当成选项）
_DOCKER_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")


def validate_docker_image(image: str) -> str:
    """校验 Docker 镜像引用格式；不合法抛 ValueError（不回显完整值以外的内容）。"""
    s = str(image or "").strip()
    if not _DOCKER_IMAGE_RE.match(s):
        raise ValueError(f"Docker 镜像格式非法：{s!r}（仅允许字母数字与 . _ / : @ -，且不能以符号开头）")
    return s


def resolve_server_url(config: dict[str, Any]) -> str:
    """返回已校验的 server_url（规范化，无末尾 /）；未配置或非法时抛 RuntimeError。

    - SaaS：默认 https://tca.tencent.com，强制 https；
    - 私有化：必填，允许 http（打印告警）。
    """
    raw = str(config.get("server_url", "") or "").strip()
    if not raw:
        raise RuntimeError(
            f"未配置 server_url：请在 {CONFIG_FILE}（或项目级 .codebuddy/.tca/settings.yaml）中填写，"
            "或运行 tca_engine.py set-server <URL>"
        )
    try:
        url, warn = tca_server_api.validate_server_url(
            raw, require_https=bool(getattr(edition_disp.cfg, "REQUIRE_HTTPS", True))
        )
    except ValueError as e:
        raise RuntimeError(f"server_url 配置非法：{e}") from None
    if warn:
        eprint(f"[warn] {warn}")
    return url


def verify_ssl_enabled() -> bool:
    """TCA_VERIFY_SSL=false 仅私有化版生效（自签证书场景）。"""
    return tca_server_api.verify_ssl_enabled(allow_disable=ACTIVE_EDITION == EDITION_PRIVATE)


def make_server_client(config: dict[str, Any]) -> "tca_server_api.ServerClient | None":
    """构造 TCA Server 客户端；server_url / user_id / token 任一缺失或非法时返回 None（附 stderr 说明）。"""
    user_id = str(config.get("user_id", "") or "").strip()
    token = str(config.get("token", "") or "").strip()
    if not user_id or not token:
        eprint("[security-scan] 未配置有效 plugin_token（需包含 user_id / token），无法访问 TCA Server 接口")
        return None
    try:
        server_url = resolve_server_url(config)
    except RuntimeError as e:
        eprint(f"[security-scan] {e}")
        return None
    return tca_server_api.ServerClient(server_url, user_id, token, verify_ssl=verify_ssl_enabled())


def resolve_docker_image(config: dict[str, Any]) -> str | None:
    """解析 Docker 镜像（对齐 tca-localscan ensure_docker_image）：

    1. settings.docker_image（项目级优先；SaaS 未配置时已由版本默认值兜底）；
    2. SaaS：DOCKER_IMAGE_BASE + 架构 tag；
       私有化：调用 Server dockerimages 接口按本机架构挑选；
    3. 都拿不到返回 None，由调用方降级为二进制模式。
    """
    custom = str(config.get("docker_image", "") or "").strip()
    if custom:
        try:
            return validate_docker_image(custom)
        except ValueError as e:
            eprint(f"[security-scan] {e}；忽略该配置")
    if ACTIVE_EDITION != EDITION_PRIVATE:
        base = str(getattr(edition_disp.cfg, "DOCKER_IMAGE_BASE", "") or "")
        if base:
            return f"{base}:{edition_disp.cfg.DOCKER_IMAGE_TAGS[get_machine_arch()]}"
        return None

    eprint("[security-scan] 未配置 docker_image，向 TCA Server 查询客户端镜像...")
    client = make_server_client(config)
    org_sid = str(config.get("org_sid", "") or "").strip()
    if client is None or not org_sid:
        if not org_sid:
            eprint("[security-scan] 未配置 org_sid，无法查询 Server 镜像")
        return None
    try:
        image = tca_server_api.pick_docker_image(client.get_docker_images(org_sid), get_machine_arch())
    except tca_server_api.TCAAPIError as e:
        eprint(f"[security-scan] 查询 Server 镜像失败：{e}")
        return None
    if not image:
        eprint("[security-scan] Server 未返回本机架构的客户端镜像")
        return None
    try:
        return validate_docker_image(image)
    except ValueError as e:
        eprint(f"[security-scan] Server 返回的{e}")
        return None


def _team_name_for_scan(config: dict[str, Any]) -> str:
    """是否传 --team-name（对齐 tca-localscan）：scheme_scope == pt，或 scheme_scope 未填且 team_name 非空。"""
    team_name = str(config.get("team_name", "") or "").strip()
    if not team_name:
        return ""
    scope = str(config.get("scheme_scope", "") or "").strip().lower()
    if scope and scope != tca_server_api.SCHEME_SCOPE_PROJECT:
        return ""
    return team_name


def build_auth_args(
    config: dict[str, Any],
    full_config: bool,
    scheme_label_override: str | None = None,
) -> list[str]:
    """构造鉴权/方案参数。完整配置走官网参数；否则回退当前 edition 的默认方案标签（cfg.DEFAULT_SCHEME_LABEL）。

    scheme_label_override（可选）：当传入非空字符串时，无视 full_config 与默认标签，
    一律短路返回 ["-l", <label>]。专项快速扫描（如敏感信息 --scheme-label cnb-b）
    使用此分支，避免被“完整配置模式”意外拉去跑 scheme_id 全量方案。
    """
    if scheme_label_override:
        return ["-l", scheme_label_override]
    if full_config:
        args = ["-t", str(config.get("token", "")).strip()]
        org_sid = str(config.get("org_sid", "")).strip()
        if org_sid:
            args += ["--org-sid", org_sid]
        args += ["--scheme-template-id", str(config.get("scheme_id", "")).strip()]
        team_name = _team_name_for_scan(config)
        if team_name:
            args += ["--team-name", team_name]
        return args
    return ["-l", edition_disp.cfg.DEFAULT_SCHEME_LABEL]


def _resolve_scope_target(args: argparse.Namespace) -> tuple[str, Path | None]:
    """解析 set-* 命令的 --scope / --project-dir。返回 (scope, project_root)。"""
    scope = getattr(args, "scope", tca_settings.SCOPE_GLOBAL) or tca_settings.SCOPE_GLOBAL
    if scope != tca_settings.SCOPE_PROJECT:
        return tca_settings.SCOPE_GLOBAL, None
    raw = getattr(args, "project_dir", ".") or "."
    project_root = Path(raw).expanduser().resolve()
    if not project_root.is_dir():
        raise ValueError(f"--project-dir 不是目录：{project_root}")
    return tca_settings.SCOPE_PROJECT, project_root


def plugin_token_status(project_root: Path | None) -> str:
    """返回全局 + 项目级合并后的插件令牌状态（绝不返回值）：

    - ``configured``：plugin_token 可解码出 token；
    - ``invalid``：填了 plugin_token 但解码失败 / 缺 token 字段；
    - ``missing``：未填 plugin_token。
    """
    cfg, _sources, _warnings = load_effective_config(project_root)
    if str(cfg.get("token", "")).strip():
        return "configured"
    if str(cfg.get(tca_settings.PLUGIN_TOKEN_FIELD, "")).strip():
        return "invalid"
    return "missing"


def _save_field(
    field: str,
    value: Any,
    set_msg: str,
    cleared_msg: str,
    args: argparse.Namespace | None = None,
) -> int:
    """写单个配置字段。目标文件不存在时自动从当前版本模板起步（含 plugin_token 占位，不含任何令牌值）。

    stdout JSON 额外给出 settings_path / template_created / plugin_token_status（只有状态、不含值），
    便于调用方判断下一步是否需要提示用户填写插件令牌。
    """
    try:
        scope, project_root = _resolve_scope_target(args) if args is not None else (tca_settings.SCOPE_GLOBAL, None)
        if scope == tca_settings.SCOPE_PROJECT:
            path = tca_settings.project_settings_path(project_root)
            created = not path.exists()
            path = tca_settings.update_project_settings(project_root, field, value, ACTIVE_EDITION)
            eprint(f"[security-scan] 项目级配置已保存到 {path}（已确保 {path.parent / '.gitignore'} 忽略该目录）")
        else:
            path = CONFIG_FILE
            created = not path.exists()
            config = load_config()
            config[field] = value
            save_config(config)
        token_status = plugin_token_status(project_root or Path.cwd().resolve())
    except (ValueError, OSError) as e:
        eprint(f"error: {e}")
        return 2
    message = cleared_msg if value in ("", None) else set_msg
    print(json.dumps({
        "status": "success",
        "scope": scope,
        "message": message,
        "settings_path": str(path),
        "template_created": created,
        "plugin_token_status": token_status,
    }, ensure_ascii=False))
    return 0


def cmd_init_config(args: argparse.Namespace) -> int:
    """生成 settings.yaml（YAML 格式）模板，提示用户自己填写 plugin_token（不接收任何令牌值）。

    参考 tca-official-localscan 的 ``init``：只创建空模板、不覆盖已有文件、不代填令牌。
    """
    try:
        scope, project_root = _resolve_scope_target(args)
        path, created = tca_settings.write_template(
            scope,
            global_path=CONFIG_FILE,
            project_root=project_root,
            active_edition=ACTIVE_EDITION,
        )
    except (ValueError, OSError) as e:
        eprint(f"error: {e}")
        return 2

    if getattr(args, "edition", None):
        try:
            edition_path = _write_edition(ACTIVE_EDITION, scope, project_root)
        except (ValueError, OSError) as e:
            eprint(f"error: {e}")
            return 2
        print(f"已设置版本 edition={ACTIVE_EDITION}：{edition_path}")

    if created:
        print(f"已生成配置模板：{path}（权限 0600）")
        if scope == tca_settings.SCOPE_PROJECT:
            print(f"已自动生成 {path.parent / '.gitignore'}（内容 *），防止插件令牌被提交")
    else:
        print(f"配置模板已存在，未改动：{path}")

    template = (
        tca_settings.project_template(ACTIVE_EDITION)
        if scope == tca_settings.SCOPE_PROJECT
        else dict(tca_settings.SETTINGS_TEMPLATE)
    )
    print()
    print(f"当前版本：{getattr(edition_disp.cfg, 'EDITION_DISPLAY', ACTIVE_EDITION)}"
          f"（来源：{edition_disp.edition_source_label(EDITION_SOURCE)}；"
          f"切换：set-edition <saas|private>）")
    print("请在编辑器里打开该文件，按下方字段说明填写后保存：")
    print(f"  {path}")
    print()
    print("  模板内容（YAML 键值格式）：")
    for line in tca_settings.render_yaml(template, header=False).rstrip("\n").splitlines():
        print(f"  {line}")
    print()
    print("字段说明：")
    for field in tca_settings.SETTINGS_TEMPLATE_FIELDS:
        desc = _SETTINGS_FIELD_DESC.get(field)
        if desc:
            print(f"  {field:<15} {desc}")
    if scope == tca_settings.SCOPE_PROJECT:
        print("  项目级字段留空表示沿用全局配置；覆盖 server_url / docker_image 等会改变令牌发送目标或执行的程序。")
    print()
    print(f"插件令牌获取：{getattr(edition_disp.cfg, 'TOKEN_PAGE_HINT', 'TCA 平台 → 个人中心 → 个人令牌')}")
    print("⚠️ 请勿把 plugin_token 粘贴到对话里，直接写进该文件即可。")
    return 0


def _write_edition(edition: str, scope: str, project_root: Path | None) -> Path:
    """写入版本声明：global → ~/.tca/active_edition（与 tca-localscan 共用）；project → 项目级 edition 字段。"""
    if scope == tca_settings.SCOPE_PROJECT:
        if project_root is None:
            raise ValueError("scope=project 时缺少项目目录")
        return tca_settings.set_project_edition(project_root, edition)
    return edition_disp.write_active_edition(edition)


def cmd_set_edition(args: argparse.Namespace) -> int:
    """切换版本（saas / private），对齐 tca-localscan 的 set-edition。"""
    raw = str(args.edition or "").strip().lower()
    if raw in edition_disp.REJECTED_EDITIONS:
        eprint("error: 本插件只支持 saas / private；OA 版请使用 OA 版 TCA Agent 插件")
        return 2
    edition = edition_disp.normalize_edition(raw)
    if edition is None:
        eprint(f"error: 非法 edition：{args.edition!r}（合法值：{' / '.join(VALID_EDITIONS)}）")
        return 2
    try:
        scope, project_root = _resolve_scope_target(args)
        path = _write_edition(edition, scope, project_root)
    except (ValueError, OSError) as e:
        eprint(f"error: {e}")
        return 2

    result: dict[str, Any] = {
        "status": "success",
        "edition": edition,
        "edition_display": getattr(edition_disp.cfg, "EDITION_DISPLAY", edition),
        "scope": scope,
        "path": str(path),
        "tca_home": str(edition_disp.cfg.TCA_HOME),
        "settings_path": str(edition_disp.cfg.TCA_HOME / "settings.yaml"),
    }
    # 全局切换时，若当前项目声明了其他 edition，项目级仍然优先，提示用户
    if scope == tca_settings.SCOPE_GLOBAL:
        proj_ed, proj_path = edition_disp.read_project_edition(Path.cwd())
        if proj_ed and proj_ed != edition:
            result["warning"] = (
                f"当前项目 {proj_path} 声明 edition={proj_ed}，在该项目中仍以项目级为准；"
                "如需一并切换，请加 --scope project")
    print(json.dumps(result, ensure_ascii=False))
    return 0


# init-config 字段说明（只描述含义，不含任何值）
_SETTINGS_FIELD_DESC: dict[str, str] = {
    "plugin_token": "插件令牌（完整配置必填）：程序内部解码出 user_id / token 用于鉴权",
    "server_url": (
        "TCA 服务地址（私有化版必填，例如 https://tca.example.com）"
        if ACTIVE_EDITION == EDITION_PRIVATE
        else "TCA 服务地址（默认 https://tca.tencent.com，一般无需修改）"
    ),
    "org_sid": "团队编号（完整配置必填；团队 URL 中 /t/<org_sid>/ 部分）",
    "team_name": "项目名称（远端 API CLI 必填；本地扫描仅项目方案需要）",
    "scheme_id": "分析方案 ID（可选，留空使用默认安全分析方案）",
    "scheme_scope": "方案范围（pt = 项目方案，需同时填 team_name；留空按 team_name 自动判断）",
    "docker_image": (
        "客户端镜像（可选，留空向 Server 查询，查询失败降级为二进制模式）"
        if ACTIVE_EDITION == EDITION_PRIVATE
        else "客户端镜像（默认 tencenttca/tca-client-trial:latest）"
    ),
    "puppy_version": "客户端版本（可选，与 download_base 配合；留空向 Server 查询最新版本）",
    "download_base": "二进制安装包下载目录（可选；留空向 Server 查询安装包）",
    "use_local_tools": "true 时跳过 quickinit，复用本地已有工具集（离线场景）",
}


def cmd_set_scheme(args: argparse.Namespace) -> int:
    sid_str = args.scheme_id.strip()
    if sid_str:
        try:
            sid: Any = int(sid_str)
        except ValueError:
            eprint(f"error: scheme id must be an integer, got: {args.scheme_id!r}")
            return 2
    else:
        sid = ""
    return _save_field(
        "scheme_id", sid,
        f"scheme id set to {sid}",
        f"scheme id cleared; default '{edition_disp.cfg.DEFAULT_SCHEME_LABEL}' label scheme will be used",
        args,
    )


def cmd_set_org_sid(args: argparse.Namespace) -> int:
    org_sid = args.org_sid.strip()
    return _save_field(
        "org_sid", org_sid,
        f"org_sid set to {org_sid}",
        "org_sid cleared",
        args,
    )


def cmd_set_team_name(args: argparse.Namespace) -> int:
    team_name = args.team_name.strip()
    return _save_field(
        "team_name", team_name,
        f"team_name set to {team_name}",
        "team_name cleared",
        args,
    )


def cmd_set_image(args: argparse.Namespace) -> int:
    image = args.image.strip()
    if image:
        try:
            image = validate_docker_image(image)
        except ValueError as e:
            eprint(f"error: {e}")
            return 2
    cleared = (
        "docker image cleared; image will be queried from TCA Server (fallback to binary mode)"
        if ACTIVE_EDITION == EDITION_PRIVATE
        else f"docker image cleared; default image {getattr(edition_disp.cfg, 'DEFAULT_DOCKER_IMAGE', '')} will be used"
    )
    return _save_field("docker_image", image, f"docker image set to {image}", cleared, args)


def cmd_set_server(args: argparse.Namespace) -> int:
    raw = args.server_url.strip()
    value = ""
    if raw:
        try:
            value, warn = tca_server_api.validate_server_url(
                raw, require_https=bool(getattr(edition_disp.cfg, "REQUIRE_HTTPS", True))
            )
        except ValueError as e:
            eprint(f"error: {e}")
            return 2
        if warn:
            eprint(f"[warn] {warn}")
    default = getattr(edition_disp.cfg, "DEFAULT_SERVER_URL", "")
    cleared = (
        f"server_url cleared; default {default} will be used"
        if default
        else "server_url cleared; private edition requires server_url before full-config scan"
    )
    return _save_field("server_url", value, f"server_url set to {value}", cleared, args)


# ==================== Docker 检测（移植自 tca_scan.py） ====================


def check_docker_available() -> tuple[bool, bool]:
    """返回 (docker 命令是否存在, docker daemon 是否运行中)。"""
    docker_exists = shutil.which("docker") is not None
    docker_running = False
    if docker_exists:
        try:
            result = subprocess.run(
                ["docker", "info"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
            )
            docker_running = result.returncode == 0
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            docker_running = False
    return docker_exists, docker_running


def get_machine_arch() -> str:
    """归一化本机架构为 amd64 / arm64（用于按架构拼接 Docker 镜像 tag 与选择 mac 下载包）。"""
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "amd64"


# ==================== 二进制客户端管理（移植自 tca_scan.py） ====================


def _platform_key() -> str:
    """本机 OS/架构对应的客户端平台 key（linux_x86_64 / linux_aarch64 / darwin_x86_64 /
    darwin_aarch64 / windows），与 cfg.TCA_CLIENT_URL_TEMPLATES / PRIVATE_CLIENT_FILE_NAMES 的 key 一致。"""
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "aarch64" if ("aarch64" in machine or "arm64" in machine) else "x86_64"
    if system == "linux":
        return "linux_aarch64" if arch == "aarch64" else "linux_x86_64"
    if system == "darwin":
        return "darwin_aarch64" if arch == "aarch64" else "darwin_x86_64"
    if system == "windows":
        return "windows"
    eprint(f"[security-scan] 警告：未知操作系统 {system}，尝试使用 Linux x86_64 版本")
    return "linux_x86_64"


def _scan_config_ini_system() -> str:
    """scanconfigini 接口的 system 参数：服务端只识别 windows（CRLF），其余均为 LF 版本。"""
    return "windows" if platform.system().lower() == "windows" else "linux"


def resolve_client_download(config: dict[str, Any]) -> tuple[str, str]:
    """解析二进制客户端下载地址与期望版本。返回 (url, version)；version 为空表示未知（不做版本比对）。

    - SaaS：cfg.TCA_CLIENT_URL_TEMPLATES + cfg.PUPPY_VERSION（get_download_url）；
    - 私有化（对齐 tca-localscan ensure_binary_client）：
        1. settings.download_base（+ puppy_version）按 PRIVATE_CLIENT_FILE_NAMES 拼 URL；
        2. 否则 Server latestversion（或 settings.puppy_version）+ versions/v-<ver>/files 挑本机安装包。
    失败抛 RuntimeError。
    """
    if ACTIVE_EDITION != EDITION_PRIVATE:
        return get_download_url(), str(edition_disp.cfg.PUPPY_VERSION).strip()

    key = _platform_key()
    version = str(config.get("puppy_version", "") or "").strip()
    download_base = str(config.get("download_base", "") or "").strip()
    if download_base:
        file_name = edition_disp.cfg.PRIVATE_CLIENT_FILE_NAMES.get(key) or \
            edition_disp.cfg.PRIVATE_CLIENT_FILE_NAMES["linux_x86_64"]
        if "{file}" in download_base or "{version}" in download_base:
            url = download_base.replace("{file}", file_name).replace(
                "{version}", urllib.parse.quote(version, safe=""))
        else:
            url = f"{download_base.rstrip('/')}/{file_name}"
            if version:
                url += f"?version={urllib.parse.quote(version, safe='')}"
        try:
            url = tca_server_api.validate_download_url(url, trusted_base=download_base)
        except ValueError as e:
            raise RuntimeError(f"download_base 配置非法：{e}") from None
        return url, version

    client = make_server_client(config)
    org_sid = str(config.get("org_sid", "") or "").strip()
    if client is None or not org_sid:
        raise RuntimeError(
            "私有化版获取二进制客户端需要 server_url + plugin_token + org_sid，"
            f"或在 {CONFIG_FILE} 中配置 download_base（+ puppy_version）"
        )
    try:
        if not version:
            version = client.get_latest_version(org_sid)
        picked = tca_server_api.pick_binary_file(client.get_version_files(org_sid, version), key)
    except tca_server_api.TCAAPIError as e:
        raise RuntimeError(f"从 TCA Server 查询客户端安装包失败：{e}") from None
    if not picked:
        raise RuntimeError(f"TCA Server 版本 {version} 未提供本机平台（{key}）的客户端安装包")
    try:
        url = tca_server_api.validate_download_url(
            str(picked.get("download_url")), server_url=client.server_url)
    except ValueError as e:
        raise RuntimeError(f"TCA Server 返回的{e}") from None
    return url, version


def get_download_url() -> str:
    """按本机 OS/架构选对应下载地址（来自当前 cfg 的 TCA_CLIENT_URL_TEMPLATES）。

    - Linux：按 x86_64 / aarch64 选包。
    - macOS：按本机架构选 darwin_x86_64（Rosetta）或 darwin_aarch64（原生 arm64）。
      注意：SaaS（coding.net 公网）暂无 arm64 mac 包，darwin_aarch64 会回退到 x86_64 包。
    - Windows：AMD64 包。
    """
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "aarch64" if ("aarch64" in machine or "arm64" in machine) else "x86_64"
    if system == "linux":
        key = "linux_aarch64" if arch == "aarch64" else "linux_x86_64"
    elif system == "darwin":
        key = "darwin_aarch64" if arch == "aarch64" else "darwin_x86_64"
    elif system == "windows":
        key = "windows"
    else:
        eprint(f"[security-scan] 警告：未知操作系统 {system}，尝试使用 Linux x86_64 版本")
        key = "linux_x86_64"
    # 部分 channel 可能未提供对应架构的 mac 包（如 SaaS 仅有 x86_64 mac），回退到 x86_64
    if key not in edition_disp.cfg.TCA_CLIENT_URL_TEMPLATES and key == "darwin_aarch64":
        key = "darwin_x86_64"
    return edition_disp.cfg.TCA_CLIENT_URL_TEMPLATES[key].format(version=edition_disp.cfg.PUPPY_VERSION)


def download_with_progress(url: str, dest: Path) -> None:
    """下载客户端安装包（先写 .part 临时文件，成功后原子 rename）。

    证书校验失败时**不再静默回退到不校验证书**（客户端二进制会被直接执行，MITM 风险过高）：
    - macOS 官方 Python 请先运行 "Install Certificates.command" 安装根证书；
    - 私有化自签证书场景可显式设置 TCA_VERIFY_SSL=false（仅私有化版生效）。
    """
    eprint("[security-scan] 正在下载 TCA 客户端...")
    eprint(f"                URL: {tca_server_api.strip_query(url)}")
    eprint(f"                目标: {dest}")

    milestones = (0, 20, 40, 60, 80, 100)
    last_milestone = -1

    def progress(done: int, total: int) -> None:
        nonlocal last_milestone
        if total > 0:
            percent = min(100, done * 100 // total)
            nearest = max(m for m in milestones if m <= percent)
            if nearest != last_milestone:
                last_milestone = nearest
                eprint(f"                下载进度：{nearest}%")

    try:
        tca_server_api.download_file(url, dest, verify_ssl=verify_ssl_enabled(), progress_cb=progress)
    except tca_server_api.TCAAPIError as e:
        hint = ""
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            hint = (
                "\n  证书校验失败：macOS 官方 Python 请运行 'Install Certificates.command' 安装根证书；"
                + ("私有化自签证书可设置环境变量 TCA_VERIFY_SSL=false。" if ACTIVE_EDITION == EDITION_PRIVATE else "")
            )
        raise RuntimeError(f"{e}{hint}") from None


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """解压 zip 前逐项校验，拒绝绝对路径 / `..` 穿越 / 符号链接，防止写出 dest_dir 之外。"""
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise RuntimeError(f"安装包含非法绝对路径条目：{info.filename!r}")
            if any(part == ".." for part in name.split("/")):
                raise RuntimeError(f"安装包含路径穿越条目：{info.filename!r}")
            # 高 16 位为 unix mode；拒绝符号链接
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError(f"安装包含符号链接条目：{info.filename!r}")
            target = (dest_root / name).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise RuntimeError(f"安装包条目越界：{info.filename!r}")
        zf.extractall(dest_root)


def _ensure_client_binaries_executable(root: Path) -> None:
    """把 codedog 客户端目录里的二进制/脚本统一加上可执行位（0o755）。

    识别策略（保守）：
    - 顶层的已知客户端二进制名：codepuppy / codedog / update（Windows 走 .exe 分支不进这里）。
    - 任意 .sh 脚本文件。
    - client/ 子目录下的同名二进制（二进制模式回退目录）。
    不递归到 data/、report_template/ 等资源目录，避免误改无关文件权限。
    """
    if not root.is_dir():
        return
    known_bin_names = {"codepuppy", "codedog", "update"}
    candidates: list[Path] = []
    # 顶层扫一遍
    for entry in root.iterdir():
        if entry.is_file() and (entry.name in known_bin_names or entry.suffix == ".sh"):
            candidates.append(entry)
    # 兼容二进制模式把客户端放在 client/ 子目录的情况
    client_sub = root / "client"
    if client_sub.is_dir():
        for entry in client_sub.iterdir():
            if entry.is_file() and (entry.name in known_bin_names or entry.suffix == ".sh"):
                candidates.append(entry)
    for f in candidates:
        try:
            f.chmod(f.stat().st_mode | 0o755)
        except OSError as e:
            eprint(f"[warn] chmod +x 失败：{f} ({e})")


def _read_codepuppy_version() -> str | None:
    """读取本地 TCA 客户端版本号，返回如 "20260730.1" 的裸版本串。

    实现：直接读 `<CODEDOG_DIR>/VERSION` 文件（客户端 zip 里已内置该文件，
    内容就是裸版本号，如 "20260806.1"）。相比调 `codepuppy -v`：
      - 快（毫秒级 vs 秒级）；
      - 无副作用（`codepuppy -v` 观察到会重置/重建 codedog/data/ 目录）；
      - 无需子进程与超时兜底。
    异常（VERSION 文件不存在 / 内容为空 / 读失败）一律返回 None，
    调用方按“无法判定”保守处理（跳过升级）。
    """
    version_file = CODEDOG_DIR / "VERSION"
    if not version_file.is_file():
        eprint(f"[warn] 未找到 VERSION 文件：{version_file}，无法判定客户端版本")
        return None
    try:
        content = version_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as e:
        eprint(f"[warn] 读取 VERSION 文件失败（{e}），无法判定客户端版本")
        return None
    if not content:
        eprint(f"[warn] VERSION 文件为空：{version_file}，无法判定客户端版本")
        return None
    # 兼容极端情况：如果里面写了 "v20260806.1(private)" 之类带前后缀的字串，也抽出裸版本段。
    m = re.search(r"v?(\d{8}\.\d+)", content)
    return m.group(1) if m else content


def _download_and_extract_client(*, is_upgrade: bool, url: str | None = None) -> None:
    """下载并（覆盖式）解压 TCA 客户端到 <tca_home>/binary_mode/。

    - 首次安装（is_upgrade=False）：目标目录为空，正常解压。
    - 升级场景（is_upgrade=True）：目标目录已存在旧 codedog/，用 zipfile.extractall
      的“同名覆盖、其他保留”语义直接覆盖。zip 里只包含 codepuppy/codedog/update
      等二进制与工具脚本，不含 codedog/data/，因此用户增量数据（quickinit 生成的
      工具集数据、扫描历史等）会被自然保留。
    - 失败时删除半下载的 zip；已解压出的中间态文件不做自动回滚（方案 A，最坏情况
      提示用户手动删 codedog/ 后重跑）。
    """
    ensure_tca_home()
    ensure_dir(BINARY_MODE_DIR)
    url = url or get_download_url()
    if not url:
        raise RuntimeError("未解析到 TCA 客户端下载地址")
    zip_path = BINARY_MODE_DIR / "tca-client.zip"

    try:
        download_with_progress(url, zip_path)
    except Exception as e:
        if zip_path.exists():
            zip_path.unlink()
        raise RuntimeError(f"下载 TCA 客户端失败：{e}") from None

    eprint("[security-scan] 正在解压...")
    try:
        # zip 顶层为 codedog/，解压到 <binary_mode> 后落到 <binary_mode>/codedog/
        _safe_extract_zip(zip_path, BINARY_MODE_DIR)
    except Exception as e:
        if zip_path.exists():
            zip_path.unlink()
        if is_upgrade:
            raise RuntimeError(
                f"解压 TCA 客户端失败：{e}\n"
                f"  升级过程中出现异常，客户端目录可能处于新旧文件混叠的中间态；\n"
                f"  如再次扫描仍报错，请手动删除 {CODEDOG_DIR} 后重跑（`data/` 目录也会一并被删）。"
            ) from e
        raise RuntimeError(f"解压 TCA 客户端失败：{e}") from e

    try:
        zip_path.unlink()
    except FileNotFoundError:
        pass

    # 授予 codedog 目录下所有二进制/脚本可执行权限：
    # zip 里除了 codepuppy 之外还有 codedog / update 等辅助二进制（quickinit 会调用），
    # 官方 zip 打包时并未统一保留可执行位，只给 codepuppy 加了 x 位，导致 quickinit
    # 内部 fork codedog / update 时报 permission denied。这里在解压后对整个客户端目录
    # 做一次批量 chmod，把无扩展名的可执行文件与常见脚本（.sh）统一置为 0o755。
    if platform.system() != "Windows":
        _ensure_client_binaries_executable(CODEDOG_DIR)

    if not CODEPUPPY_BIN.exists():
        raise RuntimeError(
            f"解压后未找到 codepuppy 二进制文件：{CODEPUPPY_BIN}，请检查 {BINARY_MODE_DIR} 目录内容"
        )


def pull_tca_client(config: dict[str, Any] | None = None) -> None:
    """确保二进制 TCA 客户端就位并与期望版本匹配。

    行为：
    - 期望版本 / 下载地址由 resolve_client_download 解析（SaaS 用插件内置版本；私有化用
      settings.puppy_version 或 Server latestversion）。
    - 本地不存在 codepuppy → 首次下载安装（解析失败抛 RuntimeError）。
    - 本地存在 codepuppy → 读 VERSION 与期望版本比对：
        * 一致 / 期望版本未知 / 本地版本未知 / 解析下载信息失败 → 跳过下载（保守复用本地客户端），仅补可执行位；
        * 不一致 → 下载新 zip 覆盖式解压（zip 不含 codedog/data/，工具集数据保留）。
    """
    config = config or {}
    if not CODEPUPPY_BIN.exists():
        eprint("[security-scan] 未检测到 TCA 客户端，开始下载...")
        url, expected_version = resolve_client_download(config)
        _download_and_extract_client(is_upgrade=False, url=url)
        eprint(f"[security-scan] TCA 客户端下载完成：{CODEPUPPY_BIN}（版本 {expected_version or '未知'}）")
        return

    def _keep_local(reason: str) -> None:
        eprint(f"[security-scan] TCA 客户端已存在：{CODEPUPPY_BIN}（{reason}），跳过下载")
        if platform.system() != "Windows":
            _ensure_client_binaries_executable(CODEDOG_DIR)

    local_version = _read_codepuppy_version()
    if local_version is None:
        _keep_local("版本未知")
        return
    try:
        url, expected_version = resolve_client_download(config)
    except RuntimeError as e:
        _keep_local(f"本地版本 {local_version}；无法获取最新版本信息：{e}")
        return
    if not expected_version or local_version == expected_version:
        _keep_local(f"版本 {local_version}")
        return

    eprint(
        f"[security-scan] 检测到 TCA 客户端版本 {local_version} → {expected_version}，"
        f"开始升级（保留 {CODEDOG_DIR / 'data'} 等增量目录）..."
    )
    _download_and_extract_client(is_upgrade=True, url=url)
    eprint(f"[security-scan] TCA 客户端升级完成：{CODEPUPPY_BIN}（版本 {expected_version}）")


# ==================== config.ini（对齐 tca-localscan ensure_config_ini） ====================

# ini section 头（行首 [XXX]，容忍 CRLF）；用于粗校验拉取内容格式
_INI_SECTION_RE = re.compile(r"^[ \t]*\[[^\]\r\n]+\][ \t]*\r?$", re.MULTILINE)


def _looks_like_config_ini(content: bytes) -> bool:
    """粗校验：非空、不以 { 开头（排除 JSON 错误信封）、至少一个 ini section 头。"""
    if not content or content.lstrip()[:1] == b"{":
        return False
    return bool(_INI_SECTION_RE.search(content.decode("utf-8", errors="replace")))


def _binary_config_ini() -> Path:
    """二进制模式 config.ini 权威副本：<tca_home>/binary_mode/config.ini。"""
    return BINARY_MODE_DIR / "config.ini"


def _write_private_file(path: Path, content: bytes) -> None:
    """原子写入 0600 文件（随机临时名 + O_EXCL，见 tca_settings.atomic_write_private）。"""
    ensure_dir(path.parent)
    tca_settings.atomic_write_private(path, content)


def ensure_config_ini(config: dict[str, Any], mode: str = "docker") -> Path:
    """确保 config.ini 就位（docker → docker_mode/config.ini；binary → binary_mode/config.ini）。

    顺序：本模式已有 → 复制另一模式已有的副本 → Server scanconfigini 接口拉取 → 抛 RuntimeError 引导手动放置。
    """
    target = HOST_CONFIG_INI if mode == "docker" else _binary_config_ini()
    other = _binary_config_ini() if mode == "docker" else HOST_CONFIG_INI
    if target.is_file() and target.stat().st_size > 0:
        return target
    if other.is_file() and other.stat().st_size > 0:
        content = other.read_bytes()
        if _looks_like_config_ini(content):
            _write_private_file(target, content)
            eprint(f"[security-scan] 已从 {other} 复制 config.ini 到 {target}")
            return target

    org_sid = str(config.get("org_sid", "") or "").strip()
    client = make_server_client(config)
    if client is not None and org_sid:
        eprint("[security-scan] 本地未找到 config.ini，正在从 TCA Server 自动拉取...")
        try:
            content = client.get_scan_config_ini(org_sid, _scan_config_ini_system())
        except tca_server_api.TCAAPIError as e:
            eprint(f"[security-scan] 自动拉取 config.ini 失败：{e}")
        else:
            if _looks_like_config_ini(content):
                _write_private_file(target, content)
                eprint(f"[security-scan] 已写入 config.ini：{target}（权限 0600）")
                return target
            eprint("[security-scan] Server 返回的内容不像合法的 config.ini，已拒绝落盘")

    raise RuntimeError(
        f"完整配置模式需要 config.ini，但未找到且自动拉取失败：{target}\n"
        "  请确认 settings.yaml 中 server_url / plugin_token / org_sid 已正确填写且网络可达 TCA Server；\n"
        "  离线环境可从 TCA 平台下载 config.ini 手动放到上述路径，\n"
        "  或清除 scheme_id 回退到默认标签兜底模式。"
    )


def ensure_config_ini_or_fail(config: dict[str, Any] | None = None) -> None:
    """兼容旧调用：Docker 模式确保 config.ini 就位（缺失时自动拉取，失败抛 RuntimeError）。"""
    ensure_config_ini(config or {}, mode="docker")


def _sync_binary_config_ini(config: dict[str, Any]) -> None:
    """二进制模式：确保 binary_mode/config.ini，并同步到 codedog/data/config.ini（codepuppy 优先读取位置）。"""
    src = ensure_config_ini(config, mode="binary")
    dst = CODEDOG_DIR / "data" / "config.ini"
    content = src.read_bytes()
    if dst.is_file():
        try:
            if dst.read_bytes() == content:
                return
        except OSError:
            pass
    _write_private_file(dst, content)


# ==================== use_local_tools（离线复用本地工具集） ====================


def _should_skip_quickinit(config: dict[str, Any], tools_parent: Path) -> bool:
    """use_local_tools=true 且 <tools_parent>/tools 非空时跳过 quickinit；目录为空则告警并照常 quickinit。"""
    if not tca_settings.parse_bool(config.get("use_local_tools"), False):
        return False
    tools_dir = tools_parent / "tools"
    try:
        has_tools = tools_dir.is_dir() and any(tools_dir.iterdir())
    except OSError:
        has_tools = False
    if has_tools:
        eprint(f"[security-scan] use_local_tools=true：跳过 quickinit，复用本地工具集 {tools_dir}")
        return True
    eprint(f"[warn] use_local_tools=true 但本地工具集目录为空：{tools_dir}，仍执行 quickinit")
    return False


# ==================== Docker 模式编排（对齐官网 tca_scan.py，报告目录改为项目内挂载） ====================


# Docker 模式下需要透传给容器的宿主机环境变量白名单。
# 二进制模式通过 os.environ.copy() 天然继承所有宿主机环境变量，Docker 模式则必须
# 显式 -e 透传，否则容器内跑的 codepuppy 会读不到这些变量，导致两种模式行为漂移。
# 目前列入白名单的类别：
#   - HTTP/HTTPS 代理变量：内网 registry / TCA server 常需要走代理
#   - 所有 TCA_ 前缀环境变量：TCA 客户端自身识别的调试/开关（如 TCA_LOG_LEVEL 等），
#     对齐二进制模式对 os.environ 的天然继承
_DOCKER_ENV_PROXY_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
)


def _docker_env_args(*, include_skip_error_task: bool) -> list[str]:
    """生成 docker run 需要的 -e 环境变量透传参数，集中管理避免与二进制模式行为漂移。

    参数：
        include_skip_error_task: 是否附加 TCA_SKIP_ERROR_TASK=true。仅 quickscan 需要
            （单个工具失败不中断整个扫描），quickinit 不跑工具任务，不需要。
            与二进制模式（run_binary_quickinit 未设 / run_binary_quickscan 显式设）行为对齐。

    透传内容：
        - TCA_SKIP_ERROR_TASK=true（可选，见上）
        - 代理变量（HTTP_PROXY/HTTPS_PROXY/NO_PROXY 及小写形式），仅当宿主机已设置时才传
        - 所有 TCA_* 前缀的宿主机环境变量（TCA_SKIP_ERROR_TASK 除外，避免与上一条重复覆盖）
    """
    args: list[str] = []
    if include_skip_error_task:
        args += ["-e", "TCA_SKIP_ERROR_TASK=true"]
    # 只传变量名（`-e KEY`），由 docker CLI 从本进程环境继承取值：
    # 取值不会出现在 docker 命令行（ps）、执行日志与异常信息里（代理 URL 可能带 user:pass）。
    # 指向回环地址（127.0.0.1 / localhost，常见于 IDE 沙箱注入的本地代理）的代理不透传：
    # 容器里的 127.0.0.1 是容器自身，透传只会让工具下载 / 规则拉取连接被拒；容器直连即可。
    for key in _DOCKER_ENV_PROXY_KEYS:
        value = os.environ.get(key)
        if not value:
            continue
        if key.upper() != "NO_PROXY" and net_env.is_loopback_proxy(value):
            continue
        args += ["-e", key]
    for key in os.environ:
        if (key.startswith("TCA_") and key != "TCA_SKIP_ERROR_TASK"
                and not _is_credential_env_key(key)):
            args += ["-e", key]
    return args


# 凭证类环境变量：不透传进容器（容器内鉴权已由 build_auth_args 的 -t 提供）。
_CREDENTIAL_ENV_KEYS = frozenset({"TCA_PLUGIN_TOKEN", "TCA_TOKEN", "TCA_USER_ID"})
_CREDENTIAL_ENV_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "TICKET", "CREDENTIAL", "_KEY")


def _is_credential_env_key(key: str) -> bool:
    upper = key.upper()
    return upper in _CREDENTIAL_ENV_KEYS or any(m in upper for m in _CREDENTIAL_ENV_MARKERS)


def run_docker_quickinit(
    config: dict[str, Any],
    full_config: bool,
    image: str,
    scheme_label_override: str | None = None,
) -> None:
    eprint("\n[security-scan] ══ Step [2/3]：初始化扫描工具（Docker 模式）──")
    ensure_dir(TCA_DATA_DIR)
    if not _quickinit_data_dir_initialized(TCA_DATA_DIR):
        eprint(
            "[security-scan] 本地未检测到已初始化的工具集数据，quickinit 将首次拉取分析工具集，"
            "可能额外耗时数分钟（视网络环境，与镜像拉取叠加，请耐心等待）；"
            f"工具集数据会持久化缓存到 {TCA_DATA_DIR}，后续扫描直接复用，无需重复拉取。"
        )
    if full_config and requires_config_ini():
        ensure_config_ini_or_fail(config)
    if _should_skip_quickinit(config, TCA_DATA_DIR):
        return
    cmd = [
        "docker", "run", "--rm",
        # 透传代理和 TCA_* 环境变量（对齐二进制模式对 os.environ 的天然继承）；
        # quickinit 不跑工具任务，不需要 TCA_SKIP_ERROR_TASK。
        *_docker_env_args(include_skip_error_task=False),
        "-v", f"{TCA_DATA_DIR}:{edition_disp.cfg.CONTAINER_DATA_DIR}",
        image,
        "./codepuppy", "quickinit",
    ]
    cmd += build_auth_args(config, full_config, scheme_label_override)
    run_command(cmd)


def _quickscan_filter_args(regex_include: str, regex_exclude: str) -> list[str]:
    """拼 quickscan 的路径过滤参数。

    **刻意不使用 `--file`**：quickscan 中 `--file` 优先级最高，一旦传入，`--regex-include` /
    `--regex-exclude` 与客户端默认过滤（default_filter_regex：.git/.* 等）全部不生效。
    单文件 / 文件清单场景统一改为 re.escape 后的 `--regex-include` 精确列表，走
    「--regex-include / --regex-exclude」分支，保证默认排除与用户追加排除始终生效。
    """
    args: list[str] = []
    if regex_include:
        args += ["--regex-include", regex_include]
    if regex_exclude:
        args += ["--regex-exclude", regex_exclude]
    return args


def run_docker_quickscan(
    config: dict[str, Any],
    full_config: bool,
    source_dir: Path,
    image: str,
    regex_exclude: str,
    report_dir: Path,
    regex_include: str = "",
    scheme_label_override: str | None = None,
) -> None:
    eprint("\n[security-scan] ══ Step [3/3]：执行快速扫描（Docker 模式）──")
    eprint(f"                扫描目录：{source_dir}")

    if report_dir.exists():
        shutil.rmtree(report_dir)
    ensure_dir(report_dir.parent)
    ensure_dir(TCA_DATA_DIR)
    if full_config and requires_config_ini():
        ensure_config_ini_or_fail(config)

    # 工具集数据挂载点（通用，<tca_home>/docker_mode，含 config.ini）与报告输出挂载点
    # （项目内 .codebuddy/.tca/quick）必须使用不同的挂载点，不可混用。
    container_report_mount = "/workspace/report_parent"
    container_report_dir = f"{container_report_mount}/{report_dir.name}"

    cmd = [
        "docker", "run", "--rm",
        # 环境变量透传（对齐二进制模式对 os.environ 的天然继承）：
        # - TCA_SKIP_ERROR_TASK=true：quickscan 会并发跑多个工具，让单个工具失败不中断整个扫描；
        # - 代理变量 + 其它 TCA_* 前缀变量：内网 / 调试场景所需，避免两种模式行为漂移。
        *_docker_env_args(include_skip_error_task=True),
        "-v", f"{TCA_DATA_DIR}:{edition_disp.cfg.CONTAINER_DATA_DIR}",
        "-v", f"{source_dir}:{edition_disp.cfg.CONTAINER_SOURCE_DIR}",
        "-v", f"{report_dir.parent}:{container_report_mount}",
        image,
        "./codepuppy", "quickscan",
    ]
    cmd += build_auth_args(config, full_config, scheme_label_override)
    cmd += ["-s", edition_disp.cfg.CONTAINER_SOURCE_DIR, "--report-dir", container_report_dir]
    cmd += _quickscan_filter_args(regex_include, regex_exclude)

    run_command(cmd)


def scan_via_docker(
    config: dict[str, Any],
    full_config: bool,
    source_dir: Path,
    regex_exclude: str,
    report_dir: Path,
    regex_include: str = "",
    scheme_label_override: str | None = None,
) -> bool:
    """Docker 模式扫描。无法确定镜像时返回 False（调用方降级二进制模式），成功返回 True。"""
    image = resolve_docker_image(config)
    if not image:
        return False
    eprint(f"[security-scan] 本机架构：{get_machine_arch()}；Docker 镜像：{image}")
    eprint("\n[security-scan] ════════════════════════════════════════")
    eprint("[security-scan]   扫描模式：Docker")
    eprint(f"[security-scan]   Docker 镜像：{image}")
    eprint("[security-scan] ════════════════════════════════════════")
    eprint("\n[security-scan] ══ Step [1/3]：拉取 Docker 镜像 ══")
    if not _docker_image_present_locally(image):
        eprint(
            "[security-scan] 本地未检测到该镜像缓存，首次拉取可能耗时较久"
            "（受网络环境影响，常见数分钟至十几分钟，镜像大小约数百 MB～1GB+），请耐心等待；"
            "拉取完成后 Docker 会在本机缓存该镜像，后续扫描直接复用，不会重复下载。"
        )
    run_command(["docker", "pull", image])
    run_docker_quickinit(config, full_config, image, scheme_label_override)
    run_docker_quickscan(
        config, full_config, source_dir, image, regex_exclude, report_dir, regex_include,
        scheme_label_override,
    )
    return True


# ==================== 二进制模式编排（移植自 tca_scan.py） ====================


def run_binary_quickinit(
    config: dict[str, Any],
    full_config: bool,
    scheme_label_override: str | None = None,
) -> None:
    eprint("\n[security-scan] ══ Step [2/3]：初始化扫描工具（二进制模式）──")
    if not _quickinit_data_dir_initialized(CODEDOG_DIR / "data"):
        eprint(
            "[security-scan] 本地未检测到已初始化的工具集数据，quickinit 将首次拉取分析工具集，"
            "可能耗时数分钟（视网络环境，请耐心等待）；"
            f"工具集数据会持久化缓存到 {CODEDOG_DIR / 'data'}，后续扫描直接复用，无需重复拉取。"
        )
    if full_config and requires_config_ini():
        _sync_binary_config_ini(config)
    if _should_skip_quickinit(config, CODEDOG_DIR / "data"):
        return
    cmd = [str(CODEPUPPY_BIN), "quickinit"]
    cmd += build_auth_args(config, full_config, scheme_label_override)
    run_command(cmd, cwd=CODEDOG_DIR)


def run_binary_quickscan(
    config: dict[str, Any],
    full_config: bool,
    source_dir: Path,
    regex_exclude: str,
    report_dir: Path,
    regex_include: str = "",
    scheme_label_override: str | None = None,
) -> None:
    eprint("\n[security-scan] ══ Step [3/3]：执行快速扫描（二进制模式）──")
    eprint(f"                扫描目录：{source_dir}")

    if report_dir.exists():
        shutil.rmtree(report_dir)
    ensure_dir(report_dir.parent)

    client_dir = CODEDOG_DIR / "client"
    client_bin = client_dir / ("codepuppy.exe" if platform.system() == "Windows" else "codepuppy")
    if not client_bin.exists():
        client_bin = CODEPUPPY_BIN
        client_dir = CODEDOG_DIR

    cmd = [str(client_bin), "quickscan"]
    cmd += build_auth_args(config, full_config, scheme_label_override)
    cmd += ["-s", str(source_dir), "--report-dir", str(report_dir)]
    cmd += _quickscan_filter_args(regex_include, regex_exclude)

    env = os.environ.copy()
    env["TCA_SKIP_ERROR_TASK"] = "true"
    run_command(cmd, cwd=client_dir, env=env)


def scan_via_binary(
    config: dict[str, Any],
    full_config: bool,
    source_dir: Path,
    regex_exclude: str,
    report_dir: Path,
    regex_include: str = "",
    scheme_label_override: str | None = None,
) -> None:
    eprint("\n[security-scan] ════════════════════════════════════════")
    eprint("[security-scan]   扫描模式：二进制（本地 CLI）")
    eprint("[security-scan] ════════════════════════════════════════")
    eprint("\n[security-scan] ══ Step [1/3]：检查/下载 TCA 客户端 ══")
    pull_tca_client(config)
    run_binary_quickinit(config, full_config, scheme_label_override)
    run_binary_quickscan(
        config, full_config, source_dir, regex_exclude, report_dir, regex_include,
        scheme_label_override,
    )


# ==================== 项目级增量记忆（.codebuddy/.tca/quick/memory.json） ====================


def load_memory(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            eprint(f"[warn] failed to read memory.json, ignoring: {e}")
    return {}


def write_memory(path: Path, source_dir: Path, last_revision: str | None, stats: dict[str, Any]) -> None:
    ensure_dir(path.parent)
    memory = {
        "source_dir": str(source_dir),
        "last_revision": last_revision,
        "last_scan_time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "last_result_stats": stats,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(memory, f, ensure_ascii=False, indent=2)


def get_head_revision(source_dir: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(source_dir),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    return None


def git_diff_names(source_dir: Path, base_rev: str) -> list[str] | None:
    """返回 base_rev..HEAD 之间变更的文件列表；失败（非 git 仓库 / rev 不可解析）返回 None。"""
    try:
        result = subprocess.run(
            ["git", "diff", "--name-only", f"{base_rev}..HEAD"],
            cwd=str(source_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            return None
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None


# ==================== 报告解析 ====================


def _iter_issues(issue_detail: Any):
    """归一化 issue_detail（可能是 dict 或 list 结构）为逐条 issue 的迭代器。

    TCA quickscan 的 scan_status.json 把文件名放在外层 dict key 上，形如
    ``{"app.py": [issue, ...], "server.js": [...]}``，而单条 issue 内部通常不含
    文件路径字段。此处在展平时将外层 key 作为 ``path`` 回填进每条 issue（仅在 issue
    自身未携带任何文件字段时注入，避免覆盖已有值），否则位置会退化为 <unknown>、
    源码片段也无法读取。
    """

    def _inject_path(issue: Any, path_key: Any):
        if not isinstance(issue, dict):
            return issue
        if isinstance(path_key, str) and path_key and not any(
            k in issue and issue[k] not in (None, "") for k in _ISSUE_FILE_KEYS
        ):
            issue = dict(issue)
            issue["path"] = path_key
        return issue

    if isinstance(issue_detail, dict):
        for key, value in issue_detail.items():
            if isinstance(value, list):
                for item in value:
                    yield _inject_path(item, key)
            elif isinstance(value, dict):
                yield _inject_path(value, key)
    elif isinstance(issue_detail, list):
        yield from issue_detail


def _load_scan_status_data(report_dir: Path) -> dict[str, Any] | None:
    """加载 scan_status.json（优先）或 tca_report.json（次选）。

    两者均不存在 / 解析失败时返回 None。抽成独立函数是因为 parse_report()（stdout JSON
    摘要）与快速通道 HTML 报告渲染（write_quick_html_report）都需要读同一份原始数据，
    避免各自重复写一遍加载逻辑。
    """
    status_file = report_dir / "scan_status.json"
    report_file = report_dir / "tca_report.json"
    for candidate in (status_file, report_file):
        if candidate.exists():
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError) as e:
                eprint(f"[warn] failed to parse {candidate}: {e}")
    return None


def parse_report(report_dir: Path, include_issues: bool) -> dict[str, Any]:
    """解析 scan_status.json / tca_report.json（lint 类工具汇总），产出结构化摘要。
    文件不存在 / 解析失败时返回降级结果。
    """
    data = _load_scan_status_data(report_dir)
    if data is None:
        return {
            "found": False,
            "issue_count": 0,
            "tool_names": [],
            "severity_breakdown": {},
            "status": "unknown",
        }

    issue_count = data.get("issue_count", 0)
    tool_names = list(data.get("tool_names", []))
    status = data.get("status", "unknown")

    severity_breakdown: dict[str, int] = {}
    for issue in _iter_issues(data.get("issue_detail", {})):
        if not isinstance(issue, dict):
            continue
        sev = str(issue.get("severity", "unknown")).lower()
        severity_breakdown[sev] = severity_breakdown.get(sev, 0) + 1

    result: dict[str, Any] = {
        "found": True,
        "status": status,
        "issue_count": issue_count,
        "tool_names": tool_names,
        "rule_count": data.get("rule_count"),
        "use_time": data.get("use_time"),
        "severity_breakdown": severity_breakdown,
    }
    if include_issues:
        result["issues"] = list(_iter_issues(data.get("issue_detail", {})))
    return result


# 第三方 quickscan 客户端（codepuppy）自身在 report_dir 下渲染的原始 HTML 报告文件名。
# 该文件是 TCA 官方客户端自带的展示皮肤，内容与本插件解析出的 scan_status.json /
# tca_report.json 完全重复，且不带本插件的统一呈现口径（无 severity 归一化、无候选/AI 复核标注、
# UI 风格与插件 report.html 不一致）。为避免以"两套报告"对外造成混淆，扫描完成、
# parse_report 解析完所需字段后立即删除，不落盘保留、也不会出现在任何 --report-dir 结果目录里。
_RAW_HTML_REPORT_NAME = "index.html"


def strip_raw_html_report(report_dir: Path) -> None:
    """删除 quickscan 客户端生成的原始 index.html，只保留结构化 JSON 产物。

    统一插件对外口径：无论快速通道还是智能安全审计集成，用户/主 agent 看到的报告都应
    是本插件自己渲染的结果（quick 通道自己的 report.html，或智能安全审计的 report.html/md/sarif），
    不应再出现 TCA 客户端自带的 index.html。失败（文件不存在/无权限等）静默忽略，
    不影响扫描主流程。
    """
    html_path = report_dir / _RAW_HTML_REPORT_NAME
    try:
        if html_path.exists():
            html_path.unlink()
    except OSError as e:
        eprint(f"[warn] failed to remove raw TCA html report {html_path}: {e}")


# ==================== 快速通道：统一插件口径的 report.html ====================

# 严重级展示顺序（用于排序：高在前，低在后）与 CSS class 映射
_SEV_ORDER = {"高": 0, "中": 1, "低": 2}
_SEV_CSS_CLASS = {"高": "high", "中": "medium", "低": "low"}
def _render_lint_issue_html(issue: dict, source_dir: Path) -> str:
    """渲染单条敏感信息/lint 类问题为 HTML 卡片。字段来自 scan_status.json 的 issue_detail。

    不展示整行代码片段（不调用 read_source_line）：一是文件:行号（`loc`）已经能让用户
    自己去代码里定位查看，没必要在报告里重复贴一遍；二是原始整行内容可能很长（如压缩
    HTML/JS 的单行文件）或包含未经脱敏的敏感词全文，贴代码片段等于变相绕过了下面
    "匹配内容"字段做的脱敏处理，存在信息泄露风险。命中详情统一通过脱敏后的
    "匹配内容"（full_match/match）字段呈现。
    """
    esc = html_lib.escape
    loc_file = _normalize_issue_path(_issue_field(issue, _ISSUE_FILE_KEYS, ""), source_dir)
    line = _issue_field(issue, _ISSUE_LINE_KEYS)
    rule = _issue_field(issue, _ISSUE_RULE_KEYS, "issue")
    msg = _issue_field(issue, _ISSUE_MSG_KEYS, "")
    fix = _issue_field(issue, _ISSUE_FIX_KEYS, "")
    match_text = str(_issue_field(issue, _ISSUE_MATCH_KEYS, "") or "").strip()
    full_match_text = str(_issue_field(issue, _ISSUE_FULL_MATCH_KEYS, "") or "").strip()
    level = map_severity_to_level(_issue_field(issue, _ISSUE_SEV_KEYS, "unknown"))
    sev_cls = _SEV_CSS_CLASS[level]

    loc = loc_file or "<unknown>"
    if line not in (None, ""):
        loc = f"{loc}:{line}"

    parts = [f'<div class="finding {sev_cls}">']
    parts.append('  <div class="finding-head">')
    parts.append(f'    <span class="badge {sev_cls}">{esc(level)}</span>')
    parts.append(f'    <span class="loc">{esc(loc)}</span>')
    parts.append(f'    <span class="badge cat">{esc(str(rule))}</span>')
    parts.append("  </div>")
    if msg:
        parts.append(f'  <div class="field"><span class="label">描述</span>{esc(str(msg).strip())}</div>')
    # 优先展示 full_match（更完整的上下文片段），并把其中包含的 match 敏感词原文
    # 脱敏（首尾各 2 字符 + ***）；没有 full_match 时退化为单独脱敏展示 match 本身；
    # 两者都没有则不显示该字段。
    if full_match_text:
        masked = _mask_match_in_full_match(full_match_text, match_text)
        masked = _truncate_snippet_text(masked, max_chars=1000)
        parts.append(f'  <div class="field"><span class="label">匹配内容</span><code>{esc(masked)}</code></div>')
    elif match_text:
        masked = _truncate_snippet_text(_mask_secret(match_text), max_chars=1000)
        parts.append(f'  <div class="field"><span class="label">匹配内容</span><code>{esc(masked)}</code></div>')
    if fix:
        parts.append(f'  <div class="field"><span class="label">修复建议</span>{esc(str(fix).strip())}</div>')
    parts.append("</div>")
    return "\n".join(parts)


_QUICK_REPORT_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  :root {{
    --fg: #1f2328; --fg-soft: #656d76; --bg: #ffffff; --bg-soft: #f6f8fa; --border: #d0d7de;
    --high: #d1242f; --high-bg: #ffebe9;
    --medium: #bf8700; --medium-bg: #fff8c5;
    --low: #6e7781; --low-bg: #eaeef2;
    --accent: #0969da;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font: 14px/1.6 -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: var(--fg); background: var(--bg); }}
  .main {{ max-width: 960px; margin: 0 auto; padding: 28px 32px 60px; }}
  h1 {{ font-size: 22px; margin: 0 0 4px; }}
  h2 {{ font-size: 16px; margin: 32px 0 12px; padding-bottom: 6px; border-bottom: 1px solid var(--border); }}
  .meta {{ color: var(--fg-soft); font-size: 13px; margin-bottom: 20px; }}
  .meta span + span::before {{ content: " · "; }}
  .severity {{ display: inline-flex; flex-wrap: wrap; gap: 24px; border: 1px solid var(--border); border-radius: 6px; padding: 10px 18px; margin: 8px 0 20px; }}
  .severity .item {{ display: flex; flex-direction: column; align-items: center; min-width: 44px; }}
  .severity .num {{ font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; }}
  .severity .label {{ color: var(--fg-soft); font-size: 12px; }}
  .severity .item.high .num {{ color: var(--high); }}
  .severity .item.medium .num {{ color: var(--medium); }}
  .severity .item.low .num {{ color: var(--low); }}
  .finding {{ border: 1px solid var(--border); border-left: 4px solid var(--low); border-radius: 6px; padding: 12px 16px; margin: 10px 0; }}
  .finding.high {{ border-left-color: var(--high); }}
  .finding.medium {{ border-left-color: var(--medium); }}
  .finding-head {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; margin-bottom: 6px; }}
  .badge {{ display: inline-block; padding: 1px 8px; border-radius: 4px; font-size: 12px; font-weight: 500; }}
  .badge.high {{ color: var(--high); background: var(--high-bg); }}
  .badge.medium {{ color: var(--medium); background: var(--medium-bg); }}
  .badge.low {{ color: var(--low); background: var(--low-bg); }}
  .badge.cat {{ color: var(--fg-soft); background: var(--bg-soft); border: 1px solid var(--border); }}
  .loc {{ color: var(--fg-soft); font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12.5px; }}
  .field {{ margin: 4px 0; }}
  .field > .label {{ display: inline-block; min-width: 60px; color: var(--fg-soft); font-size: 12.5px; vertical-align: top; }}
  code, pre {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12.5px; color: black; }}
  code {{ background: var(--bg-soft); padding: 1px 5px; border-radius: 3px; }}
  pre {{ background: var(--bg-soft); border: 1px solid var(--border); border-radius: 4px; padding: 6px 10px; margin: 4px 0; overflow-x: auto; white-space: pre-wrap; word-break: break-all; }}
  .promo {{ margin: 36px 0 0; padding: 14px 18px; border: 1px solid var(--border); border-left: 4px solid var(--accent); border-radius: 6px; background: var(--bg-soft); }}
  .promo-title {{ font-size: 14px; font-weight: 600; margin: 0 0 6px; }}
  .promo-desc {{ font-size: 13px; color: var(--fg-soft); line-height: 1.7; margin: 0 0 8px; }}
  .promo-link {{ font-size: 13px; color: var(--accent); text-decoration: none; font-weight: 500; }}
  .promo-link:hover {{ text-decoration: underline; }}
  footer {{ margin-top: 20px; color: var(--fg-soft); font-size: 12px; text-align: center; }}
</style>
</head>
<body>
<div class="main">
  <h1>{title}</h1>
  <div class="meta">
    <span>生成时间: {generated_at}</span>
    <span>扫描目录: {source_dir}</span>
  </div>
  <div class="severity">{severity_html}</div>
  {sections_html}
  <aside class="promo">
    <div class="promo-title">想要更深入的代码安全分析？</div>
    <p class="promo-desc">本报告来自 TCA(腾讯云代码分析) 插件本地快速分析，覆盖常见安全漏洞类别。如需对代码库进行更全面、更专业的深度安全分析，推荐使用 TCA(腾讯云代码分析) —— 提供更广的漏洞覆盖、更精准的风险研判，并支持团队协作与审计流程管理。</p>
    <a class="promo-link" href="{promo_link}" target="_blank" rel="noopener noreferrer">→ 前往 TCA(腾讯云代码分析)</a>
  </aside>
  <footer>Generated by TCA</footer>
</div>
</body>
</html>
"""


# 快速通道报告类型：决定 report.html 的标题与 lint 类问题小节名
QUICK_REPORT_KIND_SENSITIVE = "sensitive"
QUICK_REPORT_KIND_STANDARD = "standard"


def quick_report_kind_of(scheme_label_override: str | None) -> str:
    """按 --scheme-label 推断快速通道报告类型：cnb-b→敏感信息，其余→TCA分析引擎。"""
    if scheme_label_override and scheme_label_override == getattr(
        edition_disp.cfg, "SENSITIVE_INFO_SCHEME_LABEL", None
    ):
        return QUICK_REPORT_KIND_SENSITIVE
    return QUICK_REPORT_KIND_STANDARD


def build_quick_html_report(
    source_dir: Path,
    generated_at: str,
    lint_issues: list,
    kind: str = QUICK_REPORT_KIND_SENSITIVE,
) -> str:
    """把快速通道的结果渲染成一份独立 report.html（与智能安全审计 report.html 视觉风格一致，
    但不含侧栏筛选/AI 复核标注等智能安全审计特有元素）。

    kind=standard（TCA分析引擎通道）时 lint 类问题统称"代码问题"，标题为标准安全扫描报告。
    """
    esc = html_lib.escape

    sev_counts = {"高": 0, "中": 0, "低": 0}
    for issue in lint_issues:
        level = map_severity_to_level(_issue_field(issue, _ISSUE_SEV_KEYS, "unknown"))
        sev_counts[level] = sev_counts.get(level, 0) + 1

    severity_html = "".join(
        f'<div class="item {cls}"><span class="num">{sev_counts[label]}</span><span class="label">{label}</span></div>'
        for label, cls in (("高", "high"), ("中", "medium"), ("低", "low"))
    )

    sorted_lint = sorted(
        lint_issues,
        key=lambda i: _SEV_ORDER.get(map_severity_to_level(_issue_field(i, _ISSUE_SEV_KEYS, "unknown")), 1),
    )

    is_standard = kind == QUICK_REPORT_KIND_STANDARD
    lint_section_name = "代码问题" if is_standard else "敏感信息问题"

    sections: list[str] = []
    if sorted_lint:
        sections.append(f"<h2>{lint_section_name}（{len(sorted_lint)}）</h2>")
        sections.extend(_render_lint_issue_html(i, source_dir) for i in sorted_lint)

    if is_standard:
        title = "TCA(腾讯云代码分析) · 标准安全扫描报告"
    else:
        title = "TCA(腾讯云代码分析) · 敏感信息检测报告"

    return _QUICK_REPORT_TEMPLATE.format(
        title=esc(title),
        generated_at=esc(generated_at),
        source_dir=esc(str(source_dir)),
        severity_html=severity_html,
        sections_html="\n".join(sections),
        promo_link=esc(_promo_link_for_edition(ACTIVE_EDITION)),
    )


def write_quick_html_report(
    report_dir: Path,
    source_dir: Path,
    kind: str = QUICK_REPORT_KIND_SENSITIVE,
) -> Path | None:
    """快速通道扫描完成后生成插件自己的 report.html，统一插件对外报告口径。

    lint 类问题无命中时不生成报告（避免产出一份空壳 HTML）。
    """
    data = _load_scan_status_data(report_dir)
    lint_issues = list(_iter_issues(data.get("issue_detail", {}) if data else {}))

    if not lint_issues:
        return None

    generated_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html_text = build_quick_html_report(source_dir, generated_at, lint_issues, kind)
    out_path = report_dir / "report.html"
    try:
        out_path.write_text(html_text, encoding="utf-8")
    except OSError as e:
        eprint(f"[warn] failed to write quick report.html: {e}")
        return None
    return out_path


# ==================== 审计会话集成：manifest scope + candidate 卡片输出 ====================
#
# 智能安全审计（security-auditing）把 TCA quickscan 当作与 AI discovery 并行的"TCA分析引擎"。
# TCA 命中的 issue 会被转换成与 discovery 完全一致的候选卡片（domain 标签固定为 `tca`），
# 写入 `<audit_id>/candidates/tca.md`，从而复用现有 Step2 全局 ID 分配 / Step3 预过滤 /
# Step4 verify 复核 / Step5 落盘 / Step6 汇总管线，实现“规则命中 + AI 复核降噪”。

# TCA 候选在智能安全审计管线里的 domain tag（对齐 discovery 的 candidates/<domain>.md 约定）
AUDIT_CANDIDATE_DOMAIN = "tca"

# issue 字段名在不同 TCA 版本 / 引擎下可能不同，按优先级做防御式探测
_ISSUE_FILE_KEYS = ["path", "file", "file_path", "filepath", "filename", "relpath", "rel_path"]
_ISSUE_LINE_KEYS = ["line", "lineno", "line_number", "start_line", "startline", "beginline", "begin_line"]
_ISSUE_RULE_KEYS = ["rule", "rule_name", "checker", "checkername", "checker_name", "rule_title", "name"]
_ISSUE_MSG_KEYS = ["msg", "message", "desc", "description", "rule_display_name", "brief"]
_ISSUE_FIX_KEYS = ["fix", "recommendation", "suggestion", "solution", "resolution"]
_ISSUE_SEV_KEYS = ["severity", "sev", "level"]
# 敏感信息检测工具（regexscan 等）命中时通常会额外带两个字段：
# - match：实际触发规则的敏感词原文本身（例如具体的 AccessKey/密码字符串）；
# - full_match：包含 match 在内、上下文更完整的一段代码片段（比整行代码片段更聚焦，
#   但仍比单纯的 match 长）。
# 二者都与"整行代码片段"是两回事——整行可能因过长/被截断而看不出到底是哪一小段
# 文本触发了规则；报告里优先展示 full_match（更有上下文），但其中包含的 match
# 原文必须脱敏（只保留首尾各 2 个字符，中间用 *** 代替），避免真实密钥/密码明文
# 出现在报告里。
_ISSUE_MATCH_KEYS = ["match", "matched", "match_content", "matchcontent", "matched_content", "matched_text", "hit_content", "keyword"]
_ISSUE_FULL_MATCH_KEYS = ["full_match", "fullmatch", "full_match_content", "fullmatchcontent", "full_matched_content", "matched_context"]


def _mask_secret(text: str, head: int = 2, tail: int = 2) -> str:
    """把敏感词原文脱敏为"首 head 字符 + *** + 尾 tail 字符"。

    过短（长度 <= head+tail，露出首尾就等于露出全部）时整体用 *** 代替，
    避免短密钥/密码被头尾拼出全貌。
    """
    if not text:
        return text
    if len(text) <= head + tail:
        return "***"
    return f"{text[:head]}***{text[-tail:]}"


def _mask_match_in_full_match(full_match: str, match_text: str) -> str:
    """在 full_match 片段中，把其中包含的 match 原文替换成脱敏后的形式。

    用精确子串替换（非正则），只处理 match_text 在 full_match 里字面出现的情况；
    match_text 为空或未出现在 full_match 里时，原样返回 full_match（无法定位敏感
    词具体位置，不做整体脱敏，以免误伤非敏感上下文）。
    """
    if not full_match:
        return full_match
    if not match_text or match_text not in full_match:
        return full_match
    return full_match.replace(match_text, _mask_secret(match_text))


def _is_relative_to(path: Path, base: Path) -> bool:
    """Path.is_relative_to 的 3.8 兼容实现。"""
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _issue_field(issue: dict, keys: list, default: Any = None) -> Any:
    for k in keys:
        if k in issue and issue[k] not in (None, ""):
            return issue[k]
    return default


def map_severity_to_level(sev: Any) -> str:
    """把 TCA severity 归一化为智能安全审计卡片的 高/中/低。

    - 数值型按 TCA quickscan 惯例：1=致命 2=错误 3=警告 4=提示。
    - 未知值保守归为“中”，交给 verify 复核。
    """
    s = str(sev).strip().lower()
    try:
        n = int(float(s))
        if n <= 1:
            return "高"
        if n == 2:
            return "中"
        return "低"
    except (ValueError, TypeError):
        pass
    if s in ("fatal", "critical", "high", "severe", "致命", "严重", "高"):
        return "高"
    if s in ("error", "medium", "moderate", "错误", "中"):
        return "中"
    if s in ("warning", "warn", "info", "low", "minor", "tip", "hint", "提示", "警告", "低"):
        return "低"
    return "中"


def _level_to_confidence(level: str) -> int:
    """TCA分析引擎命中的基线置信度（1-10）。

    注意：高→8 / 中→7 / 低→6。配合 Step3 预过滤（低危+置信度<8 会被丢弃），
    低危 TCA 候选通常在进入 verify 前被剪掉，从而压制规则工具的低危噪声。
    """
    return {"高": 8, "中": 7, "低": 6}.get(level, 7)


def _sanitize_tag(text: str) -> str:
    keep = [c if (c.isalnum() or c in "-_.") else "-" for c in str(text).strip()]
    tag = "".join(keep).strip("-").lower()
    return tag or "issue"


def _normalize_issue_path(rel_file: Any, source_dir: Path) -> str:
    """把 issue 里的文件路径归一化为相对 source_dir 的 posix 路径。

    兼容三种形态：容器内绝对路径（Docker 挂载点 /workspace/sourcedir/...）、宿主机绝对路径、相对路径。
    """
    p = str(rel_file).strip()
    if not p:
        return ""
    for prefix in (edition_disp.cfg.CONTAINER_SOURCE_DIR + "/", edition_disp.cfg.CONTAINER_SOURCE_DIR):
        if p.startswith(prefix):
            p = p[len(prefix):].lstrip("/")
            break
    pp = Path(p)
    if pp.is_absolute():
        try:
            return pp.resolve().relative_to(source_dir).as_posix()
        except (ValueError, OSError):
            return pp.name
    return pp.as_posix()


# 代码片段展示上限（字符数）。设置动机：部分场景下"单行"内容可能极长——例如压缩后
# 不换行的 HTML/JS/CSS 整个文件只有一行，一旦其中某段文本命中敏感信息规则，
# read_source_line 读到的"这一行"就是整份文件内容，直接原样塞进报告既无必要
# 也严重影响可读性。统一截断为固定字符数，超出部分用省略号 + 原始长度提示替代。
_SNIPPET_MAX_LINE_CHARS = 400


def _truncate_snippet_text(text: str, max_chars: int = _SNIPPET_MAX_LINE_CHARS) -> str:
    """把单行代码片段截断到 max_chars 字符以内，超出部分用省略号提示。"""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + f" ...[已截断，原始长度 {len(text)} 字符]"


def read_source_line(source_dir: Path, rel_file: str, line: Any) -> str:
    """读取 file:line 对应源码行（单行，去两端空白，并按 _SNIPPET_MAX_LINE_CHARS 截断）。
    失败返回空串。
    """
    if not rel_file:
        return ""
    try:
        n = int(float(str(line)))
    except (ValueError, TypeError):
        return ""
    if n <= 0:
        return ""
    target = (source_dir / rel_file).resolve()
    if not _is_relative_to(target, source_dir) or not target.is_file():
        return ""
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            for idx, content in enumerate(f, start=1):
                if idx == n:
                    return _truncate_snippet_text(content.strip())
    except OSError:
        return ""
    return ""


def issues_to_candidates(issues: list, source_dir: Path) -> list:
    """把归一化 issue 列表转换成候选卡片所需的结构化字段。

    `full_match`（包含 match 在内、上下文更完整的命中片段）与 `match`（精确命中的
    敏感词原文）折叠进 `description` 一并携带——`write_candidate_jsons()` 落盘的
    候选 JSON 严格对齐 security-discovery 契约（无独立 match/full_match 字段），
    折进 description 能让这份关键信息在不改动下游 schema 的前提下，随 description
    一起流转到 verify 子 agent 判断与最终 report.md/html。

    脱敏：description 与候选 JSON 落盘的 `match` 字段里，敏感词原文一律替换为
    `_mask_secret()` 的脱敏形式（首尾各 2 字符 + ***）——候选 JSON 会持久化在
    `.codebuddy/.tca/deep/<audit_id>/candidates/tca/` 下，即便审计结束
    清理中间文件前也可能被人工翻看，不应在磁盘上留一份明文密钥/密码。
    `write_candidate_cards()`（旧 markdown 卡片路径）直接引用 description，无需
    重复处理。
    """
    candidates: list = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        loc_file = _normalize_issue_path(_issue_field(issue, _ISSUE_FILE_KEYS, ""), source_dir)
        line = _issue_field(issue, _ISSUE_LINE_KEYS)
        rule = _issue_field(issue, _ISSUE_RULE_KEYS, "issue")
        msg = _issue_field(issue, _ISSUE_MSG_KEYS, "")
        fix = _issue_field(issue, _ISSUE_FIX_KEYS, "")
        match_text = str(_issue_field(issue, _ISSUE_MATCH_KEYS, "") or "").strip()
        full_match_text = str(_issue_field(issue, _ISSUE_FULL_MATCH_KEYS, "") or "").strip()
        level = map_severity_to_level(_issue_field(issue, _ISSUE_SEV_KEYS, "unknown"))
        snippet = read_source_line(source_dir, loc_file, line) if loc_file else ""
        description = str(msg).strip() or f"TCA 规则 {rule} 命中。"

        masked_match = _mask_secret(match_text) if match_text else ""
        if full_match_text:
            masked_display = _truncate_snippet_text(
                _mask_match_in_full_match(full_match_text, match_text), max_chars=1000
            )
            description = f"{description}（匹配内容：`{masked_display}`）"
        elif match_text:
            description = f"{description}（匹配内容：`{_truncate_snippet_text(masked_match, max_chars=1000)}`）"

        candidates.append({
            "file": loc_file,
            "line": line if line not in (None, "") else "",
            "category": f"tca.{_sanitize_tag(rule)}",
            "level": level,
            "confidence": _level_to_confidence(level),
            "description": description,
            "fix": str(fix).strip(),
            "snippet": snippet,
            "rule": str(rule),
            "match": masked_match,
        })
    return candidates


def write_candidate_cards(out_path: Path, audit_id: str, candidates: list) -> int:
    """按 discovery 的候选清单格式写 candidates/tca.md（domain=tca），返回卡片数。"""
    domain = AUDIT_CANDIDATE_DOMAIN
    lines = [
        f"# Candidates — {domain}",
        "",
        "Category: tca (TCA分析引擎)",
        f"Audit ID: {audit_id or 'unknown'}",
        "",
    ]
    if not candidates:
        lines += ["_本类别未发现候选。_", ""]
    else:
        for idx, c in enumerate(candidates, start=1):
            loc = c["file"] or "<unknown>"
            if c["line"] not in ("", None):
                loc = f"{loc}:{c['line']}"
            fix = c["fix"] or f"参考 TCA 规则 `{c['rule']}` 的官方说明，结合上下文进行修复。"
            snippet = c["snippet"] or "<未能读取源码行，请对照位置查看>"
            lines += [
                f"### Candidate f-{domain}-{idx}",
                f"- **位置**: `{loc}`",
                f"- **类别**: `{c['category']}`",
                f"- **严重级**: {c['level']}",
                f"- **置信度**: {c['confidence']}/10",
                f"- **描述**: {c['description']}",
                "- **利用场景**: TCA分析引擎静态命中，需 AI 复核确认数据流可达性与实际可利用性。",
                f"- **修复建议**: {fix}",
                f"- **代码片段**: `{snippet}`",
                "",
            ]
    ensure_dir(out_path.parent)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return len(candidates)


def _coerce_line_int(line: Any) -> int | None:
    """把 issue 里的 line 归一化为正整数。失败或 <=0 返回 None（该候选会被 filter-candidates 判为位置无效丢弃）。"""
    if line in (None, ""):
        return None
    try:
        n = int(float(str(line)))
    except (ValueError, TypeError):
        return None
    return n if n > 0 else None


def write_candidate_jsons(out_dir: Path, audit_id: str, candidates: list) -> tuple[int, Path]:
    """按 dev/json_output 的候选 JSON schema 逐候选落盘（domain=tca），并写 tca.summary.json。

    产物：
      <out_dir>/f-tca-1.json, f-tca-2.json, ...
      <out_dir>/../tca.summary.json   （对齐 AI discovery 的 <domain>.summary.json 命名规范）

    Candidate schema 严格对齐 security-discovery agent 契约：
      { id, file, line, [line_end], category, severity, confidence, description,
        source="tca", tca_rule_id }

    - `severity` 使用中文枚举 高/中/低（stage2 的 _level 字段值已是这个格式）。
    - 位置无效（line 缺失 / <=0）的 issue 直接跳过、不产 JSON（AI schema 里 line 是必需字段）。
    - `category` 保留 tca_engine 侧原样 `tca.<sanitized-rule>`，跨引擎去重时由 helper `filter-candidates` 做映射。
    - `tca_rule_id` 存 issue 里的原始 rule 字符串（未 sanitize），供 helper 做映射与追溯。

    返回 (写入的候选数, tca.summary.json 路径)。
    """
    domain = AUDIT_CANDIDATE_DOMAIN
    ensure_dir(out_dir)
    written = 0
    ids: list = []
    by_severity: dict[str, int] = {"高": 0, "中": 0, "低": 0}
    for c in candidates:
        line_int = _coerce_line_int(c.get("line"))
        if not c.get("file") or line_int is None:
            continue  # 位置无效，跳过
        written += 1
        cid = f"f-{domain}-{written}"
        ids.append(cid)
        severity = c.get("level") or "中"
        if severity in by_severity:
            by_severity[severity] += 1
        obj: dict[str, Any] = {
            "id": cid,
            "file": c["file"],
            "line": line_int,
            "category": c.get("category") or f"{domain}.issue",
            "severity": severity,
            "confidence": int(c.get("confidence") or 7),
            "description": (c.get("description") or "").strip() or f"TCA 规则 {c.get('rule') or 'issue'} 命中。",
            "source": "tca",
            "tca_rule_id": str(c.get("rule") or "").strip() or "issue",
        }
        card_path = out_dir / f"{cid}.json"
        with open(card_path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

    # summary 与 AI discovery 的 <domain>.summary.json 对齐：{domain, category, count, candidates, status}
    # 落在 out_dir 的同级目录（candidates/tca/ 的同级 candidates/tca.summary.json）。
    summary_path = out_dir.parent / f"{domain}.summary.json"
    summary_obj = {
        "domain": domain,
        "category": "tca",
        "count": written,
        "candidates": ids,
        "by_severity": by_severity,
        "audit_id": audit_id or "",
        "status": "ok",
    }
    ensure_dir(summary_path.parent)
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary_obj, f, ensure_ascii=False, indent=2)
    return written, summary_path


def read_manifest_included(manifest_path: Path, source_dir: Path) -> list:
    """从审计 diff manifest.json 读出 bucket==included 且实际存在的文件相对路径。"""
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    result: list = []
    for entry in manifest.get("files", []):
        if not isinstance(entry, dict) or entry.get("bucket") != "included":
            continue
        rel = entry.get("path")
        if not rel:
            continue
        target = (source_dir / rel).resolve()
        if not _is_relative_to(target, source_dir):
            continue  # 逃逸路径，跳过
        if target.is_file():  # 删除的文件不扫
            result.append(Path(rel).as_posix())
    return result


# ==================== scan 子命令主流程 ====================


def resolve_source_dir(raw: str) -> Path:
    p = Path(raw).resolve()
    if not p.exists() or not p.is_dir():
        raise ValueError(f"--source-dir does not exist or is not a directory: {raw}")
    return p


def resolve_scoped_path(source_dir: Path, rel_path_str: str) -> tuple[str, bool]:
    """校验 --path 未逃出 source_dir，返回 (相对路径 posix, is_dir)。

    is_dir=True 时调用方用 `<dir>/.*` 的 --regex-include 限定该子树；文件则转成转义后的
    精确 --regex-include。两者都不走 --file（见 _quickscan_filter_args）。
    """
    candidate = (source_dir / rel_path_str).resolve()
    try:
        candidate.relative_to(source_dir)
    except ValueError:
        raise ValueError(f"--path escapes --source-dir: {rel_path_str}") from None
    if not candidate.exists():
        raise ValueError(f"--path does not exist under --source-dir: {rel_path_str}")
    return Path(rel_path_str).as_posix(), candidate.is_dir()


def dir_to_regex_include(rel_posix: str) -> str:
    """把目录相对路径转成 TCA --regex-include 正则，限定「只分析该子树下的文件」。

    TCA 的 --regex-include 语义为「指定只分析的文件（基于 source_dir 的相对路径，
    正则语法，逗号分隔）」。格式为 ``<dir>/.*``（无需起始符 ^），多层目录即
    ``src/subdir/.*``。这里对目录名做正则转义（避免目录名含 . 等被当成通配），从而
    精确限定扫描范围，避免落入全量扫描。指向 source_dir 根（"." 或空）时返回空串（即不限定）。
    """
    cleaned = rel_posix.strip("/")
    if not cleaned or cleaned == ".":
        return ""
    return f"{re.escape(cleaned)}/.*"


def files_to_regex_include(rel_paths: list) -> str:
    """把一批具体文件的相对路径转成 TCA --regex-include 精确白名单（每个文件一条转义正则，逗号分隔）。

    这是单文件 / manifest / incremental 等「文件清单」scope 的**唯一**范围约束手段：本脚本不再传
    `--file`（其优先级最高，会让 --regex-include / --regex-exclude / 客户端默认过滤全部失效），
    改为 re.escape 后的精确列表，锚定由客户端处理。空列表返回空串——调用方必须把它视为
    「没有可扫文件」，**不得**原样下发（空 include 等价于全量扫描）。
    """
    escaped: list = []
    for rel in rel_paths:
        p = str(rel).strip().strip("/")
        if not p:
            continue
        escaped.append(re.escape(Path(p).as_posix()))
    if not escaped:
        return ""
    return ",".join(escaped)


# ==================== 路径过滤（规则统一由 path_filters 模块提供） ====================


def drop_comma_paths(rel_paths: list[str]) -> tuple[list[str], list[str]]:
    """剔除路径含英文逗号的文件（--regex-include 以逗号分隔规则，无法表达），返回 (保留, 跳过)。"""
    kept: list[str] = []
    skipped: list[str] = []
    for p in rel_paths:
        (skipped if "," in p else kept).append(p)
    return kept, skipped


def enumerate_dir_files(source_dir: Path, rel_dir: str, pf: path_filters.PathFilter) -> list[str]:
    """枚举 source_dir/rel_dir 下未被过滤的文件相对路径（posix）：被排除的目录整体剪枝，
    文件按全部规则（默认 / 测试 / 用户 exclude / 用户 include）判定。不跟随目录符号链接。"""
    root = (source_dir / rel_dir).resolve() if rel_dir not in ("", ".") else source_dir
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dirpath = Path(dirpath).relative_to(source_dir).as_posix()
        prefix = "" if rel_dirpath == "." else rel_dirpath + "/"
        dirnames[:] = sorted(d for d in dirnames if not pf.dir_exclude_reason(f"{prefix}{d}"))
        for name in sorted(filenames):
            rel = f"{prefix}{name}"
            if not pf.classify(rel):
                out.append(rel)
    return out


def format_text_summary(result: dict[str, Any]) -> str:
    lines = [
        f"扫描状态: {result.get('status')}",
        f"扫描模式: {result.get('mode')}",
        f"扫描范围: {result.get('scope')}" + (
            f"（实际降级为 {result['scope_effective']}，原因：{result.get('scope_fallback_reason')}）"
            if result.get("scope_effective") and result.get("scope_effective") != result.get("scope")
            else ""
        ),
        f"问题总数: {result.get('issue_count', 0)}",
    ]
    scheme_mode = result.get("scheme_mode")
    if scheme_mode == "scheme_id":
        lines.append(f"分析方案: 指定方案 ID {result.get('scheme_id')}")
    elif scheme_mode == "default":
        note = "（已配置 scheme_id 但缺 plugin_token，已回退）" if result.get(
            "scheme_fallback_reason") == "missing_plugin_token" else ""
        lines.append(f"分析方案: 默认方案 {result.get('scheme_label')}{note}")
    elif scheme_mode == "label":
        lines.append(f"分析方案: 方案标签 {result.get('scheme_label')}")
    for notice in result.get("path_filter_notice") or []:
        lines.append(f"路径过滤: {notice}")
    if result.get("skipped_comma_files"):
        lines.append(f"含逗号已跳过: {len(result['skipped_comma_files'])} 个文件")
    if result.get("no_scan_reason") == "all_files_filtered":
        lines.append("未扫描原因: 范围内文件均被过滤")
    severity = result.get("severity_breakdown") or {}
    if severity:
        lines.append("严重级别分布: " + ", ".join(f"{k}={v}" for k, v in severity.items()))
    tool_names = result.get("tool_names") or []
    if tool_names:
        lines.append("使用工具: " + ", ".join(tool_names))
    lines.append(f"报告目录: {result.get('report_dir')}")
    if result.get("report_html_path"):
        lines.append(f"HTML 报告: {result['report_html_path']}")
    if result.get("tca_log_path"):
        lines.append(f"过程日志: {result['tca_log_path']}")
    lines.append(f"记忆文件: {result.get('memory_path')}")
    return "\n".join(lines)


def cmd_scan(args: argparse.Namespace) -> int:
    # 沙箱注入的回环代理（如 127.0.0.1:60245）在容器与二进制子进程里都连不通，
    # 不仅仅是 Docker 模式的问题：扫描入口直接移除，本进程与子进程一律直连。
    # TCA_KEEP_PROXY=1 可保留（确有必须经本地代理出网的环境）。
    _stripped_proxy_keys = net_env.strip_loopback_proxies()
    if _stripped_proxy_keys:
        eprint(
            "[security-scan] 检测到指向本机的代理（沙箱环境下不可用），"
            "本次扫描不使用该代理，改为直连"
        )

    # ── T3 快速通道用量上报：在最早的入口处记录起始时间。
    # T3-start（开始）在 --scheme-label / --report-dir-tag 归一化后马上发送；
    # T3-finish（结束，成功/失败）在每个 return 前发送（仅当 start 已发出时）。
    # 快速通道判定：label 为 cnb-b，或传了非空 --report-dir-tag（A/C 通用，
    # 智能安全审计走 --report-dir 不触发）；payload 不区分通道类型。
    _t3_start_iso = _iso_utc_now_for_report()
    _t3_scheme_label: str | None = None  # 后续归一化 --scheme-label 后回填
    _t3_report_dir_tag: str | None = None  # 后续归一化 --report-dir-tag 后回填
    _t3_started = False  # start 上报是否已发出；只有已发出才发 finish，避免孤儿 finish

    def _emit_quickscan_start() -> None:
        """封装 T3-start 上报：仅当属于快速通道（--scheme-label 为 cnb-b 或传了 --report-dir-tag）时发送。

        **任何异常都静默吐掉**；发送后把 _t3_started 置位，以便后续 inish 判断。
        """
        nonlocal _t3_started
        try:
            if usage_report is None:
                return
            if not usage_report.is_quickscan_scheme(_t3_scheme_label, _t3_report_dir_tag):
                return
            usage_report.report_quickscan_start(
                scheme_label=_t3_scheme_label or "",
                start_iso_utc=_t3_start_iso,
                report_dir_tag=_t3_report_dir_tag,
            )
            _t3_started = True
        except Exception:
            return

    def _emit_quickscan_finish(
        status: int,
        issue_count: int = 0,
        file_num: int | None = None,
    ) -> None:
        """封装 T3-finish 上报：仅当已发过 T3-start 时发送（避免孤儿 finish）。

        服务端协议：status=1 成功、=2 失败。**任何异常静默吐掉**。

        额外行为：在函数内部直接 `.join(timeout=1.5)` 等一下后台守护线程，
        避免主进程 return 后守护线程被立即回收、导致 T3-finish 的 POST 请求
        还没建立 socket 就没了（尤其在快速通道成功路径上：spawn 完 finish
        线程后主进程立刻 return 0）。1.5s 与 T2_TIMEOUT_SEC 对齐，够 POST 落地。
        """
        try:
            if usage_report is None:
                return
            if not _t3_started:
                return
            if not usage_report.is_quickscan_scheme(_t3_scheme_label, _t3_report_dir_tag):
                return
            t = usage_report.report_quickscan_finish(
                scheme_label=_t3_scheme_label or "",
                status=status,
                start_iso_utc=_t3_start_iso,
                end_iso_utc=_iso_utc_now_for_report(),
                issue_count=issue_count,
                file_num=file_num,
                report_dir_tag=_t3_report_dir_tag,
            )
            # 尽力等一下后台 POST 落地；超时也没关系，就当放弃这次上报。
            # join 本身不会 raise（除非 timeout 是负数/线程未启动之类），保险起见外层 try 兜底。
            if t is not None:
                t.join(timeout=1.5)
        except Exception:
            return

    try:
        source_dir = resolve_source_dir(args.source_dir)
    except ValueError as e:
        eprint(f"error: {e}")
        # 参数阶段报错：--scheme-label 尚未归一化，_t3_started 一定为 False，
        # _emit_quickscan_finish 会直接短路；保留调用以保持行为对称。
        _emit_quickscan_finish(status=2)
        return 2

    ensure_tca_gitignore(source_dir)

    rel_path: str | None = None
    path_is_dir = False
    if args.scope == "path":
        if not args.path:
            eprint("error: --path is required when --scope=path")
            _emit_quickscan_finish(status=2)
            return 2
        try:
            rel_path, path_is_dir = resolve_scoped_path(source_dir, args.path)
        except ValueError as e:
            eprint(f"error: {e}")
            _emit_quickscan_finish(status=2)
            return 2
    if args.scope == "manifest" and not args.manifest:
        eprint("error: --manifest is required when --scope=manifest")
        _emit_quickscan_finish(status=2)
        return 2

    # 全局 + 项目级（<source_dir>/.codebuddy/.tca/settings.yaml）分层合并，项目级非空字段优先
    config, config_sources, config_warnings = load_effective_config(source_dir)
    active_ed = ACTIVE_EDITION
    eprint(f"[security-scan] 引擎版本：{active_ed}（来源：{edition_disp.edition_source_label(EDITION_SOURCE)}；"
           f"TCA_HOME: {edition_disp.cfg.TCA_HOME}）")
    for w in config_warnings:
        eprint(f"[security-scan] 警告：{w}")
    # 只打印字段来源，绝不打印值
    eprint(
        "[security-scan] 配置来源："
        + tca_settings.format_sources(
            config_sources, ("token", "server_url", "org_sid", "team_name", "scheme_id", "docker_image",
                             "regex_include", "regex_exclude")
        )
    )
    full_config = is_full_config(config)

    # --scheme-label 归一化：空 / 纯空白视同未传（需求 4.3）
    scheme_label_override: str | None = None
    raw_label = getattr(args, "scheme_label", None)
    if isinstance(raw_label, str) and raw_label.strip():
        scheme_label_override = raw_label.strip()
    # 回填 T3 上报需要的 scheme_label（后续所有 return 前的 _emit_quickscan_finish 都依赖它判断是否属于快速通道）。
    _t3_scheme_label = scheme_label_override
    # 回填 --report-dir-tag（仅去空白，合法性稍后校验；非法 tag 会以 status=2 发出 finish）
    _raw_t3_tag = getattr(args, "report_dir_tag", None)
    _t3_report_dir_tag = _raw_t3_tag.strip() if isinstance(_raw_t3_tag, str) and _raw_t3_tag.strip() else None
    # T3-start：确认属于快速通道后立即发送开始事件（与智能安全审计 T1 对齐）。
    # 内部自己判断非快速通道会短路；发出成功后 _t3_started 置位，确保后续 finish 只在成对时发送。
    _emit_quickscan_start()

    if scheme_label_override:
        # 反查当前 edition cfg 里是否有同名常量，便于溯源（需求 4.4）
        const_name: str | None = None
        for name in ("SENSITIVE_INFO_SCHEME_LABEL", "DEFAULT_SCHEME_LABEL"):
            if getattr(edition_disp.cfg, name, None) == scheme_label_override:
                const_name = name
                break
        if const_name:
            eprint(f"[security-scan] 使用方案标签：{scheme_label_override} ({const_name})")
        else:
            eprint(f"[security-scan] 使用方案标签：{scheme_label_override}")
        if full_config:
            # 完整配置与 --scheme-label 共存时的优先级提示（需求 4.5）
            eprint(
                "[security-scan] 检测到完整配置模式，但 --scheme-label 优先，本次走 label 分支扫描"
            )
        # 走 label 分支时就不再打印 full_config / 默认方案两段提示（避免误导）
    elif full_config:
        if requires_config_ini():
            eprint(f"[security-scan] 配置模式：完整配置（edition={active_ed}，官网鉴权 + config.ini）")
        else:
            eprint(f"[security-scan] 配置模式：完整配置（edition={active_ed}，token + scheme_id）")
    else:
        required = full_config_required_fields()
        missing = [k for k in required if not str(config.get(k, "")).strip()]
        if len(missing) < len(required):
            eprint(
                f"[security-scan] 警告：配置不完整（缺 {', '.join(missing)}），"
                "回退到默认方案标签兜底模式（不校验 config.ini）"
            )
        else:
            eprint("[security-scan] 配置模式：默认安全分析方案")

    scheme_selection = resolve_scheme_selection(config, full_config, scheme_label_override)
    if scheme_selection["scheme_mode"] == "scheme_id":
        eprint(f"[security-scan] 分析方案：指定方案 ID {scheme_selection['scheme_id']}")
    elif scheme_selection["scheme_mode"] == "default":
        eprint(f"[security-scan] 分析方案：默认方案 {scheme_selection['scheme_label']}")
        fallback_reason = scheme_selection["scheme_fallback_reason"]
        if fallback_reason == "missing_plugin_token":
            eprint(
                "[security-scan] 提示：已配置 scheme_id，但未配置有效的 plugin_token，"
                "指定方案需鉴权，本次回退默认方案"
            )
        elif fallback_reason:
            missing_fields = fallback_reason[len("missing_"):] if fallback_reason.startswith("missing_") else fallback_reason
            eprint(
                f"[security-scan] 提示：已配置 scheme_id，但缺少必填项（{missing_fields}），"
                "本次回退默认方案"
            )

    memory_path = memory_path_of(source_dir)

    # --report-dir-tag 归一化：空 / 纯空白视同未传（快速通道用，避免每次都传时间戳与手写目录）
    raw_tag = getattr(args, "report_dir_tag", None)
    report_dir_tag: str | None = None
    if isinstance(raw_tag, str) and raw_tag.strip():
        report_dir_tag = raw_tag.strip()
        if not re.match(r"^[A-Za-z0-9_\-]+$", report_dir_tag):
            eprint(
                "error: --report-dir-tag only allows [A-Za-z0-9_-]: "
                f"{raw_tag!r}"
            )
            _emit_quickscan_finish(status=2)
            return 2

    # --report-dir 与 --report-dir-tag 语义冲突：显式拒绝，避免用户误以为两者可叠加
    if report_dir_tag and args.report_dir:
        eprint(
            "error: --report-dir and --report-dir-tag are mutually exclusive; "
            "drop --report-dir when --report-dir-tag is set"
        )
        _emit_quickscan_finish(status=2)
        return 2

    report_history_subdir: str | None = None
    tca_log_path: Path | None = None
    if report_dir_tag:
        # 快速通道产物根：<source_dir>/.codebuddy/.tca/quick/history/<TS>-<tag>/report
        ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        report_history_subdir = f"{ts}-{report_dir_tag}"
        report_dir = (
            source_dir / _PROJECT_TCA_REL / "history" / report_history_subdir / "report"
        ).resolve()
        # 参考智能安全审计模式（security-tca 子 agent 用 shell tee 落盘 <audit_id>/tca.log）：
        # 快速通道同样把完整过程日志落到结果目录，方便排查；放在 report_dir 的父目录
        # （与 report/ 同级），因为 report_dir 本身在真正扫描前会被 rmtree 重建。
        tca_log_path = report_dir.parent / "tca.log"
        _open_tca_log(tca_log_path)
    elif args.report_dir:
        report_dir = Path(args.report_dir).resolve()
        # 安全校验：覆盖目录必须落在 source_dir 或当前工作目录内，避免 rmtree 误伤项目外路径
        cwd = Path.cwd().resolve()
        if not (_is_relative_to(report_dir, source_dir) or _is_relative_to(report_dir, cwd)):
            eprint(
                "error: --report-dir must stay within the source dir or the current working directory: "
                f"{args.report_dir}"
            )
            _emit_quickscan_finish(status=2)
            return 2
        if report_dir in (source_dir, cwd, Path(report_dir.anchor)):
            eprint("error: --report-dir must be a dedicated subdirectory, not a project/root directory")
            _emit_quickscan_finish(status=2)
            return 2
    else:
        report_dir = report_dir_of(source_dir)

    # ── 路径过滤（对齐 quickscan「--regex-include / --regex-exclude」分支，不传 --file）──
    # 规则统一由 path_filters 提供（与智能安全审计 AI推理引擎同一份）：默认排除 + 可选测试文件 +
    # 用户 exclude 追加；用户 include 与 scope 取交集。
    user_rules, filter_err = path_filters.resolve_user_rules(
        args.regex_include, args.regex_exclude, config, config_sources
    )
    if filter_err:
        eprint(f"error: {filter_err}")
        _emit_quickscan_finish(status=2)
        return 2
    pf = path_filters.build_filter(user_rules, skip_tests=bool(getattr(args, "exclude_tests", False)))
    user_include: list[str] = pf.include
    regex_exclude = pf.exclude_regex()
    filtered_summary: dict[str, Any] | None = None

    regex_include = ""
    scope_effective = args.scope
    scope_fallback_reason: str | None = None
    no_changes = False
    no_scan_reason: str | None = None
    # 文件清单类 scope（path 单文件 / manifest / incremental）的精确文件列表；None 表示目录/全量类 scope
    scope_files: list[str] | None = None
    scope_dir: str | None = None
    skipped_comma_files: list[str] = []

    if args.scope == "path":
        assert rel_path is not None
        if path_is_dir:
            if "," in rel_path:
                eprint(f"error: --path 含英文逗号，无法表达为 --regex-include 规则：{rel_path}")
                _emit_quickscan_finish(status=2)
                return 2
            scope_dir = rel_path
        else:
            scope_files = [rel_path]
    elif args.scope == "manifest":
        manifest_path = Path(args.manifest).resolve()
        if not manifest_path.is_file():
            eprint(f"error: manifest not found: {args.manifest}")
            _emit_quickscan_finish(status=2)
            return 2
        try:
            included = read_manifest_included(manifest_path, source_dir)
        except (json.JSONDecodeError, OSError) as e:
            eprint(f"error: failed to read manifest: {e}")
            _emit_quickscan_finish(status=2)
            return 2
        if not included:
            no_changes = True
            no_scan_reason = "no_changed_files"
        else:
            scope_files = included
    elif args.scope == "incremental":
        memory = load_memory(memory_path)
        last_revision = memory.get("last_revision")
        if not last_revision:
            scope_effective = "full"
            scope_fallback_reason = "no_baseline"
        else:
            changed = git_diff_names(source_dir, last_revision)
            if changed is None:
                scope_effective = "full"
                scope_fallback_reason = "git_diff_failed"
            elif not changed:
                no_changes = True
                no_scan_reason = "no_changed_files"
            else:
                scope_files = changed

    if not no_changes and scope_dir is not None:
        filtered_summary = path_filters.scan_filtered(source_dir, pf, scope_dir)
    elif not no_changes and scope_files is None:
        filtered_summary = path_filters.scan_filtered(source_dir, pf)

    if not no_changes and scope_dir is not None and dir_to_regex_include(scope_dir) and user_include:
        # 目录 scope ∩ 用户 include：逗号列表只能表达「或」，故本地枚举目录下文件（已按全部规则过滤），
        # 转成精确清单；清单过长时放弃交集、只按目录限定（告警）。
        enumerated = enumerate_dir_files(source_dir, scope_dir, pf)
        enumerated, skipped = drop_comma_paths(enumerated)
        skipped_comma_files.extend(skipped)
        if len(files_to_regex_include(enumerated)) > MAX_ENUMERATED_INCLUDE_CHARS:
            eprint(
                f"[security-scan] 警告：目录 {scope_dir} 下命中 --regex-include 的文件过多"
                f"（{len(enumerated)} 个），本次只按目录限定扫描范围，--regex-include 未生效；"
                "请缩小 --path 或收紧 include 规则"
            )
            regex_include = dir_to_regex_include(scope_dir)
        else:
            scope_files = enumerated
            if not scope_files:
                no_changes = True
                no_scan_reason = "all_files_filtered"
    elif scope_dir is not None and dir_to_regex_include(scope_dir):
        regex_include = dir_to_regex_include(scope_dir)
    elif scope_files is None and not no_changes:
        # full（含 incremental 降级 full、path 指向根目录）：用户 include 直接下发
        regex_include = ",".join(user_include)

    if scope_files is not None and not no_changes:
        scope_files, skipped = drop_comma_paths(scope_files)
        skipped_comma_files.extend(skipped)
        if scope_dir is None:
            # 文件清单（单文件 / manifest / incremental）：本地按全部规则过滤，结果即提示用户的「已过滤文件」
            scope_files, dropped = pf.filter_files(scope_files)
            filtered_summary = {
                "excluded_dirs": [],
                "excluded_dirs_total": 0,
                "excluded_files": path_filters.summarize_dropped(dropped),
                "kept_files": len(scope_files),
                "truncated": False,
            }
        regex_include = files_to_regex_include(scope_files)
        if not regex_include:
            # 空 include 等价于全量扫描，绝不能下发；范围内已无可扫文件
            no_changes = True
            no_scan_reason = no_scan_reason or "all_files_filtered"

    if skipped_comma_files:
        eprint(
            f"[security-scan] 警告：以下 {len(skipped_comma_files)} 个文件路径含英文逗号，"
            "无法表达为 --regex-include 规则，已跳过：" + "、".join(skipped_comma_files[:20])
            + ("……" if len(skipped_comma_files) > 20 else "")
        )
    for line in path_filters.format_notice(pf, filtered_summary):
        eprint(f"[security-scan] {line}")
    if scope_files is not None and not no_changes:
        eprint(f"[security-scan] 扫描文件：{len(scope_files)} 个（精确清单）")

    head_revision = get_head_revision(source_dir)

    quick_report_html_path: Path | None = None

    if no_changes:
        if no_scan_reason == "all_files_filtered":
            eprint("[security-scan] ══> 范围内文件均被路径过滤规则过滤（见上方「路径过滤」提示），跳过扫描")
        else:
            eprint("[security-scan] ══> 无变更文件，跳过扫描")
        report_summary = {
            "found": True,
            "status": "no_changes",
            "issue_count": 0,
            "tool_names": [],
            "severity_breakdown": {},
        }
        mode_used = "none"
    else:
        docker_exists, docker_running = check_docker_available()
        mode_used = "docker" if (docker_exists and docker_running) else "binary"
        if docker_exists and docker_running:
            eprint("[security-scan] 检测到 Docker daemon 运行中，使用 Docker 模式")
        elif not docker_exists:
            eprint("[security-scan] 未检测到 Docker，降级使用二进制模式")
        elif not docker_running:
            eprint("[security-scan] Docker 已安装但未运行，降级使用二进制模式")

        eprint(f"[security-scan] ══> 扫描模式：{mode_used.upper()}")
        eprint(f"[security-scan] ══> 开始扫描（scope={args.scope}）")

        try:
            if mode_used == "docker":
                docker_ok = scan_via_docker(
                    config, full_config, source_dir, regex_exclude, report_dir, regex_include,
                    scheme_label_override,
                )
                if not docker_ok:
                    eprint("[security-scan] 未能确定可用的 Docker 镜像，降级使用二进制模式")
                    mode_used = "binary"
            if mode_used != "docker":
                scan_via_binary(
                    config, full_config, source_dir, regex_exclude, report_dir, regex_include,
                    scheme_label_override,
                )
        except RuntimeError as e:
            eprint(f"error: scan failed: {e}")
            _emit_quickscan_finish(status=2)
            return 1

        report_summary = parse_report(
            report_dir,
            include_issues=bool(args.report or args.emit_candidates or args.emit_candidates_dir),
        )
        # 统一插件对外报告口径：解析完 JSON 产物后立即清掉 quickscan 客户端自带的原始
        # index.html，避免该文件出现在任何结果目录里、被误当作"报告"展示给用户。
        strip_raw_html_report(report_dir)
        issue_count = report_summary.get("issue_count", 0)
        severity_bd = report_summary.get("severity_breakdown", {})
        sev_str = ", ".join(f"{k}={v}" for k, v in severity_bd.items()) if severity_bd else "无"
        eprint(f"[security-scan] ══> 扫描完成：共发现 {issue_count} 个问题（{sev_str}）")

        # 快速通道（--report-dir-tag）额外生成一份插件自己的 report.html：渲染 lint 类问题
        # （见 write_quick_html_report），与智能安全审计的 report.html 同属"插件统一报告口径"，
        # 替代已被删除的 index.html。
        if report_dir_tag:
            quick_report_html_path = write_quick_html_report(
                report_dir, source_dir, quick_report_kind_of(scheme_label_override)
            )

    stats_for_memory = {
        "issue_count": report_summary.get("issue_count", 0),
        "severity_breakdown": report_summary.get("severity_breakdown", {}),
    }
    # 审计会话集成模式（--no-memory）不写独立增量基线，避免污染 standalone 快扫的 incremental 记忆
    if not args.no_memory:
        write_memory(memory_path, source_dir, head_revision, stats_for_memory)

    # --emit-candidates / --emit-candidates-dir：把 TCA issue 转成 discovery 同格式候选，喂给智能安全审计 verify 管线
    # 两者互斥：dir 模式（新，dev/json_output 每候选一 JSON）优先；file 模式（旧，stage2 markdown 卡片）保留兼容。
    emitted_candidates: int | None = None
    candidates_path: Path | None = None
    candidates_dir_path: Path | None = None
    candidates_summary_path: Path | None = None

    if args.emit_candidates and args.emit_candidates_dir:
        eprint("error: --emit-candidates and --emit-candidates-dir are mutually exclusive")
        _emit_quickscan_finish(status=2)
        return 2

    if args.emit_candidates_dir:
        candidates_dir_path = Path(args.emit_candidates_dir).resolve()
        if not (
            _is_relative_to(candidates_dir_path, source_dir)
            or _is_relative_to(candidates_dir_path, Path.cwd().resolve())
        ):
            eprint(
                "error: --emit-candidates-dir must stay within the source dir or the current working directory: "
                f"{args.emit_candidates_dir}"
            )
            _emit_quickscan_finish(status=2)
            return 2
        issues = report_summary.get("issues", []) if not no_changes else []
        cand_list = issues_to_candidates(issues, source_dir)
        emitted_candidates, candidates_summary_path = write_candidate_jsons(
            candidates_dir_path, args.audit_id or "", cand_list
        )
    elif args.emit_candidates:
        candidates_path = Path(args.emit_candidates).resolve()
        if not (
            _is_relative_to(candidates_path, source_dir)
            or _is_relative_to(candidates_path, Path.cwd().resolve())
        ):
            eprint(
                "error: --emit-candidates must stay within the source dir or the current working directory: "
                f"{args.emit_candidates}"
            )
            _emit_quickscan_finish(status=2)
            return 2
        issues = report_summary.get("issues", []) if not no_changes else []
        cand_list = issues_to_candidates(issues, source_dir)
        emitted_candidates = write_candidate_cards(candidates_path, args.audit_id or "", cand_list)

    result: dict[str, Any] = {
        "status": "success" if not no_changes else "no_changes",
        "mode": mode_used,
        "scope": args.scope,
        "scope_effective": scope_effective,
        "scope_fallback_reason": scope_fallback_reason,
        "source_dir": str(source_dir),
        "issue_count": report_summary.get("issue_count", 0),
        "severity_breakdown": report_summary.get("severity_breakdown", {}),
        "tool_names": report_summary.get("tool_names", []),
        "fix": {"status": "not_implemented"},
        "report_dir": str(report_dir),
        "report_history_subdir": report_history_subdir,
        "latest_txt": None,
        "memory_path": str(memory_path) if not args.no_memory else None,
        # 生效的路径过滤规则 + 本次实际过滤掉的目录 / 文件（供提示用户）
        "path_filters": {
            "default_groups": [g["label"] for g in pf.describe()["default_groups"]],
            "skip_tests": pf.skip_tests,
            "include": pf.include,
            "include_source": pf.include_source,
            "exclude": pf.exclude,
            "exclude_source": pf.exclude_source,
            "filtered": filtered_summary,
        },
        "path_filter_notice": path_filters.format_notice(pf, filtered_summary),
        **scheme_selection,
    }
    if no_changes:
        result["no_scan_reason"] = no_scan_reason
    if skipped_comma_files:
        result["skipped_comma_files"] = skipped_comma_files
    if args.report and "issues" in report_summary:
        result["issues"] = report_summary["issues"]
    if quick_report_html_path is not None:
        result["report_html_path"] = str(quick_report_html_path)
    if tca_log_path is not None:
        result["tca_log_path"] = str(tca_log_path)
    if emitted_candidates is not None:
        result["candidates_count"] = emitted_candidates
        result["candidates_domain"] = AUDIT_CANDIDATE_DOMAIN
        if candidates_dir_path is not None:
            result["candidates_dir"] = str(candidates_dir_path)
            if candidates_summary_path is not None:
                result["candidates_summary_path"] = str(candidates_summary_path)
        elif candidates_path is not None:
            result["candidates_path"] = str(candidates_path)

    # 快速通道 latest.txt 维护：仅当 --report-dir-tag 触发（report_history_subdir 非空）
    # 且扫描成功（status=success）时，把本次时间戳子目录名覆盖写入
    # <source_dir>/.codebuddy/.tca/quick/latest.txt。
    # 失败扫描不更新 latest.txt，保留上一次成功扫描的指针不变。
    # 写入失败仅 stderr 提示、不影响主流程 exit code（用户能从 stdout JSON 里看到 latest_txt=null 得知）。
    if report_history_subdir and result["status"] == "success":
        latest_path = (source_dir / _PROJECT_TCA_REL / "latest.txt").resolve()
        try:
            latest_path.parent.mkdir(parents=True, exist_ok=True)
            latest_path.write_text(report_history_subdir, encoding="utf-8")
            result["latest_txt"] = str(latest_path)
        except OSError as e:
            eprint(f"[security-scan] 警告：latest.txt 写入失败（{e}）；不影响本次扫描报告")

    # 快速通道 history/ 用量提示（A+D 方案）：
    # scan 主流程**不自动删除**跨次历史目录（避免一次性批量 rmtree 触发 IDE 安全层
    # 的"批量删除≥N文件需用户确认"拦截，导致 stdout JSON 未打印、主 agent 收不到结果）。
    # 仅当 --report-dir-tag 触发时统计当前 tag 的历史条目数，超过阈值就在 stderr 输出
    # 温和提醒 + 在 stdout JSON 里塞 `quick_history_count`；用户/主 agent 可按需运行
    # `quick-clean --commit` 手动清理（该命令由用户主动发起、IDE 弹窗也在情理之中）。
    if report_history_subdir:
        try:
            _keep_threshold = _resolve_quick_history_keep(None)
            _history_root = _history_root_of(source_dir)
            _entries = _iter_quick_history_entries(_history_root)
            _per_tag: dict[str, int] = {}
            for _name, _ts, _tag, _absp in _entries:
                _per_tag[_tag] = _per_tag.get(_tag, 0) + 1
            _over_tags = {t: c for t, c in _per_tag.items() if c > _keep_threshold}
            result["quick_history_count"] = {
                "threshold": _keep_threshold,
                "total": len(_entries),
                "per_tag": _per_tag,
                "over_threshold": _over_tags,
            }
            if _over_tags:
                _tag_desc = ", ".join(f"{t}={c}" for t, c in sorted(_over_tags.items()))
                eprint(
                    f"[security-scan] 提示：快速通道 history/ 已积累较多历史目录（{_tag_desc}，阈值 {_keep_threshold}），"
                    f"如需回收可运行：python3 tca_engine.py quick-clean --commit"
                )
        except Exception as e:
            eprint(f"[security-scan] 警告：quick-history 用量统计失败（{e}）；不影响本次扫描报告")

    if args.format == "text":
        print(format_text_summary(result))
    else:
        print(json.dumps(result, ensure_ascii=False))

    # ── T3 成功上报：走到这里代表 stdout JSON 已完整打印、扫描主流程成功，
    # 无论 result["status"] 是 "success" 还是 "no_changes" 都视为一次完整的快速通道事件。
    _emit_quickscan_finish(
        status=1,
        issue_count=int(result.get("issue_count") or 0),
    )
    return 0


# ==================== 子命令：quick-clean（快速通道历史目录手动清理入口） ====================


def cmd_quick_clean(args: argparse.Namespace) -> int:
    """手动清理快速通道历史归档目录。

    默认 dry-run，只列出将删条目与总大小；`--commit` 才真删。
    - `--tag` 指定只清哪种 tag（`sensitive` / `standard` / 任意自定义 tag / `all`），默认 `all`。
    - `--keep` 保留最近 N 个（每 tag 独立计数），默认沿用 QUICK_HISTORY_KEEP_DEFAULT；
      `--keep 0` 表示全清（当前次 + latest.txt 指向仍会强制保留）。
    - `--source-dir` 目标项目根，默认当前目录。

    输出 stdout JSON：source_dir / history_root / mode / tag / keep / entries /
    pruned / failed / freed_bytes / freed_files / tags_kept。
    """
    source_dir = Path(args.source_dir).resolve()
    history_root = _history_root_of(source_dir)
    tag_filter = (args.tag or "all").strip().lower()
    if tag_filter != "all" and not re.match(r"^[A-Za-z0-9_\-]+$", tag_filter):
        eprint(f"error: --tag only allows 'all' or [A-Za-z0-9_-]: {args.tag!r}")
        return 2

    entries_all = _iter_quick_history_entries(history_root)
    if tag_filter == "all":
        entries = entries_all
    else:
        entries = [e for e in entries_all if e[2] == tag_filter]

    protect_names: set[str] = set()
    latest_path = _latest_txt_of(source_dir)
    if latest_path.is_file():
        try:
            latest_val = latest_path.read_text(encoding="utf-8").strip()
        except OSError:
            latest_val = ""
        if latest_val:
            protect_names.add(latest_val)

    actual_keep = _resolve_quick_history_keep(args.keep)
    victims = _select_prune_victims(entries, actual_keep, protect_names)

    # 汇总每条 victim 的 size，dry-run / commit 都需要展示
    victim_details: list[dict[str, Any]] = []
    freed_bytes = 0
    freed_files = 0
    pruned: list[str] = []
    failed: list[str] = []
    for name, ts, tag, absp in victims:
        f, s = _measure_path(absp)
        victim_details.append({
            "name": name,
            "tag": tag,
            "ts": ts,
            "size_bytes": s,
            "files": f,
            "path": str(absp),
        })
        if args.commit:
            try:
                shutil.rmtree(absp)
            except OSError as e:
                eprint(f"[quick-clean] 警告：删除失败：{name}（{e}）")
                failed.append(name)
                continue
        pruned.append(name)
        freed_bytes += s
        freed_files += f

    victim_names = {v[0] for v in victims}
    tags_kept: dict[str, int] = {}
    for name, _ts, tag, _absp in entries:
        if name in victim_names:
            continue
        tags_kept[tag] = tags_kept.get(tag, 0) + 1

    payload = {
        "source_dir": str(source_dir),
        "history_root": str(history_root),
        "mode": "commit" if args.commit else "dry-run",
        "tag": tag_filter,
        "keep": actual_keep,
        "entries_total": len(entries),
        "victims": victim_details,
        "pruned": pruned,
        "failed": failed,
        "freed_bytes": freed_bytes,
        "freed_files": freed_files,
        "tags_kept": tags_kept,
        "protected": sorted(protect_names),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


# ==================== 主入口 ====================


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tca_engine",
        description="TCA(腾讯云代码分析) 智能安全审计的TCA分析引擎 — 自包含本地静态扫描（Docker/二进制双模式）。",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Run a local security scan (self-contained Docker/binary orchestration).")
    p_scan.add_argument("--source-dir", default=".", help="Directory to scan (default: current directory).")
    p_scan.add_argument("--scope", choices=["full", "incremental", "path", "manifest"], default="full")
    p_scan.add_argument("--path", default=None, help="Relative path to scan; required when --scope=path.")
    p_scan.add_argument(
        "--regex-include",
        default=None,
        help=(
            "Only analyze files matching these regexes (relative to --source-dir, comma-separated; "
            "anchoring is handled by the client). Intersected with --scope. Overrides settings.yaml "
            "'regex_include' (pass '' to clear)."
        ),
    )
    p_scan.add_argument(
        "--regex-exclude",
        default=None,
        help=(
            "Extra paths to exclude (regexes relative to --source-dir, comma-separated), appended to the "
            "built-in default exclude list. Overrides settings.yaml 'regex_exclude' (pass '' to clear)."
        ),
    )
    p_scan.add_argument(
        "--exclude-tests",
        action="store_true",
        help=(
            "Also exclude test files (tests/, __tests__/, spec/, *_test.*, *.test.*, *.spec.*). "
            "Used by the smart security audit so both engines skip the same files."
        ),
    )
    p_scan.add_argument(
        "--manifest",
        default=None,
        help="Path to a deep-audit diff manifest.json; scans its bucket==included files. Required when --scope=manifest.",
    )
    p_scan.add_argument("--format", choices=["json", "text"], default="json")
    p_scan.add_argument(
        "--report",
        action="store_true",
        help="Include the full normalized issue list in the output (verbose).",
    )
    p_scan.add_argument(
        "--report-dir",
        default=None,
        help="Override the report output dir (e.g. an audit session's <id>/tca-report). Must stay within the project.",
    )
    p_scan.add_argument(
        "--no-memory",
        action="store_true",
        help="Skip reading/writing the standalone incremental memory (used when integrated into a deep-audit session).",
    )
    p_scan.add_argument(
        "--emit-candidates",
        default=None,
        help="Also write discovery-format candidate cards (domain=tca) to this path for the deep-audit verify pipeline.",
    )
    p_scan.add_argument(
        "--emit-candidates-dir",
        default=None,
        help=(
            "Also write per-candidate JSON files (aligned with security-discovery schema, "
            "domain=tca) under this directory, plus <parent>/tca.summary.json. "
            "Mutually exclusive with --emit-candidates."
        ),
    )
    p_scan.add_argument("--audit-id", default=None, help="Audit id label embedded into emitted candidate cards.")
    p_scan.add_argument(
        "--fix",
        action="store_true",
        help="Placeholder flag; not implemented in this stage (output always marks fix.status=not_implemented).",
    )
    p_scan.add_argument(
        "--scheme-label",
        default=None,
        help=(
            "Override the TCA scheme label (goes through '-l <label>'). "
            "When set, bypasses full-config mode (token+org_sid+scheme_id; private also needs server_url) and "
            "the default scheme label. Whitespace-only values are treated as unset. "
            "Typical value: cnb-b (sensitive info)."
        ),
    )
    p_scan.add_argument(
        "--report-dir-tag",
        default=None,
        help=(
            "Quickscan history-dir tag (e.g. 'sensitive', 'standard'). When set, the report is written "
            "to '<source_dir>/.codebuddy/.tca/quick/history/<YYYYMMDD-HHMMSS>-<tag>/report' "
            "and the returned JSON exposes 'report_history_subdir' for the caller to persist "
            "(e.g. into latest.txt). Also generates a plugin-rendered 'report.html' in that dir when "
            "there are lint-type hits; exposed as 'report_html_path' (null if no hits). "
            "Also tees the full scan process log to '<history-subdir>/tca.log' (sibling to 'report/', "
            "since the latter gets rmtree'd right before quickscan runs); exposed as 'tca_log_path', "
            "generated on both success and failure. "
            "Mutually exclusive with --report-dir. "
            "Whitespace-only values are treated as unset; allowed characters: [A-Za-z0-9_-]."
        ),
    )
    p_scan.set_defaults(func=cmd_scan)

    def _add_scope_args(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--scope",
            choices=list(tca_settings.VALID_SCOPES),
            default=tca_settings.SCOPE_GLOBAL,
            help="global: <TCA_HOME>/settings.yaml (default); "
                 "project: <project-dir>/.codebuddy/.tca/settings.yaml (overrides global per field; "
                 "auto-creates <project-dir>/.codebuddy/.tca/.gitignore).",
        )
        p.add_argument("--project-dir", default=".", help="Project root for --scope project (default: cwd).")

    p_init = sub.add_parser(
        "init-config",
        help="Generate an empty settings.yaml (YAML) template with plugin_token / scheme_id for the "
             "user to fill in locally; never asks for or writes any token value.",
    )
    _add_scope_args(p_init)
    p_init.add_argument(
        "--edition",
        choices=list(VALID_EDITIONS),
        default=None,
        help="Generate the template for this edition and record it "
             "(global: ~/.tca/active_edition shared with tca-localscan; project: edition field). "
             "Default: current edition (project edition > pointer > saas).",
    )
    p_init.set_defaults(func=cmd_init_config)

    p_edition = sub.add_parser(
        "set-edition",
        help="Switch TCA edition (saas / private). global: write ~/.tca/active_edition "
             "(shared with tca-localscan); project: write edition into <project-dir>/.codebuddy/.tca/settings.yaml.",
    )
    p_edition.add_argument("edition", help="saas | private")
    _add_scope_args(p_edition)
    p_edition.set_defaults(func=cmd_set_edition)

    p_scheme = sub.add_parser(
        "set-scheme",
        help="Configure TCA scheme id; pass empty string to clear it (fall back to the edition default scheme label).",
    )
    p_scheme.add_argument("scheme_id")
    _add_scope_args(p_scheme)
    p_scheme.set_defaults(func=cmd_set_scheme)

    p_org = sub.add_parser("set-org-sid", help="Configure TCA org_sid; pass empty string to clear it.")
    p_org.add_argument("org_sid")
    _add_scope_args(p_org)
    p_org.set_defaults(func=cmd_set_org_sid)

    p_team = sub.add_parser("set-team-name", help="Configure TCA team_name (optional); pass empty string to clear it.")
    p_team.add_argument("team_name")
    _add_scope_args(p_team)
    p_team.set_defaults(func=cmd_set_team_name)

    p_image = sub.add_parser(
        "set-image",
        help="Configure a custom Docker image; pass empty string to clear it "
             "(saas: default trial image; private: query TCA Server, fallback to binary mode).",
    )
    p_image.add_argument("image")
    _add_scope_args(p_image)
    p_image.set_defaults(func=cmd_set_image)

    p_server = sub.add_parser(
        "set-server",
        help="Configure TCA server_url (required for private edition); pass empty string to clear it.",
    )
    p_server.add_argument("server_url")
    _add_scope_args(p_server)
    p_server.set_defaults(func=cmd_set_server)

    p_qclean = sub.add_parser(
        "quick-clean",
        help=(
            "Manually prune quick-scan history dirs "
            "(<source_dir>/.codebuddy/.tca/quick/history/<TS>-<tag>). "
            "Keeps the most recent N per tag; the current run and latest.txt target are protected. "
            "Default dry-run; use --commit to actually delete."
        ),
    )
    p_qclean.add_argument(
        "--source-dir",
        default=".",
        help="Target project root (default: current directory).",
    )
    p_qclean.add_argument(
        "--tag",
        default="all",
        help="Filter by tag: 'sensitive' / 'standard' / any custom tag, or 'all' (default).",
    )
    p_qclean.add_argument(
        "--keep",
        type=int,
        default=None,
        help=(
            f"Keep the most recent N entries per tag (default: {QUICK_HISTORY_KEEP_DEFAULT}, "
            f"env {QUICK_HISTORY_KEEP_ENV} may override; --keep overrides both). "
            "Use --keep 0 to prune everything except the current run / latest.txt target."
        ),
    )
    q_mode = p_qclean.add_mutually_exclusive_group()
    q_mode.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="List what would be removed; do not touch disk (default).",
    )
    q_mode.add_argument(
        "--commit",
        action="store_true",
        help="Actually remove the selected history entries.",
    )
    p_qclean.set_defaults(func=cmd_quick_clean)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    for w in edition_disp.EDITION_WARNINGS:
        eprint(f"[warn] {w}")
    try:
        return args.func(args)
    except Exception as e:
        eprint(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
