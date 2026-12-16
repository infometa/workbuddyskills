#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCA分析引擎配置分发器（edition → 具体配置常量文件）。

本插件同时支持 SaaS 与私有化两个版本，按配置决议当前版本（对齐 tca-localscan）：

  1. 本进程显式指定：命令行 ``--edition <saas|private>``，或 ``set-edition <saas|private>``；
  2. 项目级 ``<项目根>/.codebuddy/.tca/settings.yaml`` 的 ``edition`` 字段
     （兼容读取 tca-localscan 写下的 ``<项目根>/.codebuddy/.tca/settings.json``）；
  3. 全局指针 ``~/.tca/active_edition``（与 tca-localscan 共用）；
  4. 都没有时默认 ``saas``。

oa / woa 不属于本插件（OA 版在独立仓库发布），出现时视为未设置并告警。
项目根取命令行 ``--source-dir`` / ``--project-dir``，否则为当前工作目录。

版本在模块导入时决议一次（ACTIVE_EDITION / EDITION_SOURCE / cfg），其余模块在导入时
读取，因此同一进程内版本固定；切换版本后下次执行生效。

各 edition 配置文件声明的差异项（版本配置契约）：
  物料：
  - TCA_HOME                       通用物料根目录（~/.tca/<edition>）
  - PUPPY_VERSION                  客户端内部版本
  - TCA_CLIENT_URL_TEMPLATES       二进制客户端下载地址模板
  - DOCKER_IMAGE_BASE / DOCKER_IMAGE_TAGS / DEFAULT_DOCKER_IMAGE  Docker 镜像
  - CONTAINER_DATA_DIR / CONTAINER_SOURCE_DIR                     容器内挂载路径
  - DEFAULT_SCHEME_LABEL / SENSITIVE_INFO_SCHEME_LABEL  内置方案标签
  服务端 / 站点：
  - DEFAULT_SERVER_URL / WEB_BASE / TOKEN_PAGE_HINT / REQUIRE_HTTPS / PROMO_LINK
  - USAGE_REPORT_URL               使用上报地址（空串 = 不上报）
  settings.yaml：
  - LAYERED_FIELDS / RUNTIME_FLAG_FIELDS / SENSITIVE_OVERRIDE_FIELDS
  - SETTINGS_TEMPLATE_FIELDS / SETTINGS_TEMPLATE_DEFAULTS / SETTINGS_YAML_HEADER
  - FULL_CONFIG_REQUIRED_FIELDS
"""

import importlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

# 把本文件所在目录加入 sys.path，确保能 import 同目录的配置模块
sys.path.insert(0, str(Path(__file__).resolve().parent))

# ── edition 枚举 ──
EDITION_SAAS = "saas"
EDITION_PRIVATE = "private"
VALID_EDITIONS = (EDITION_SAAS, EDITION_PRIVATE)
REJECTED_EDITIONS = ("oa", "woa")
DEFAULT_EDITION = EDITION_SAAS

# ── 版本来源 ──
SOURCE_CLI = "cli"
SOURCE_PROJECT = "project_settings"
SOURCE_POINTER = "pointer"
SOURCE_DEFAULT = "default"

# 与 tca-localscan 共用的全局版本指针
TCA_ROOT = Path.home() / ".tca"
ACTIVE_EDITION_FILE = TCA_ROOT / "active_edition"

PROJECT_PARENT_DIR_NAME = ".codebuddy"
PROJECT_DIR_NAME = ".tca"
PROJECT_SETTINGS_FILES = ("settings.yaml", "settings.json")

_CONFIG_MODULES = {
    EDITION_SAAS: "tca_engine_config_saas",
    EDITION_PRIVATE: "tca_engine_config_private",
}

_EDITION_LINE_RE = re.compile(r"""^edition\s*:\s*["']?([A-Za-z]+)["']?\s*(?:#.*)?$""")

# 决议过程中产生的告警（由入口脚本按需打印；本模块不直接输出）
EDITION_WARNINGS: List[str] = []


def normalize_edition(raw: Any) -> Optional[str]:
    """归一化 edition；合法返回 saas / private，其余（空、oa、未知）返回 None。"""
    v = str(raw or "").strip().lower()
    return v if v in VALID_EDITIONS else None


def _warn_invalid(raw: str, where: str) -> None:
    v = raw.strip().lower()
    if v in REJECTED_EDITIONS:
        EDITION_WARNINGS.append(
            f"{where} 声明 edition={raw!r}：OA 版不由本插件支持（请使用 OA 版 TCA Agent），已忽略")
    elif v:
        EDITION_WARNINGS.append(f"{where} 声明了未知 edition={raw!r}（合法值：saas / private），已忽略")


def read_active_edition() -> Optional[str]:
    """读取 ~/.tca/active_edition；缺失 / 非法返回 None。"""
    try:
        raw = ACTIVE_EDITION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    ed = normalize_edition(raw)
    if ed is None and raw:
        _warn_invalid(raw, str(ACTIVE_EDITION_FILE))
    return ed


def write_active_edition(edition: str) -> Path:
    """原子写 ~/.tca/active_edition（内容：saas / private + 换行），与 tca-localscan 格式一致。"""
    ed = normalize_edition(edition)
    if ed is None:
        raise ValueError(f"非法 edition：{edition!r}（合法值：saas / private）")
    TCA_ROOT.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(TCA_ROOT), prefix=".active_edition.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(ed + "\n")
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, str(ACTIVE_EDITION_FILE))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return ACTIVE_EDITION_FILE


def _read_project_edition_raw(path: Path) -> Optional[str]:
    """从项目级 settings.yaml / settings.json 读取 edition 原始值（不存在返回 None）。"""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if path.suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            return None
        val = data.get("edition") if isinstance(data, dict) else None
        return str(val) if val not in (None, "") else None
    for line in text.splitlines():
        m = _EDITION_LINE_RE.match(line.strip())
        if m:
            return m.group(1)
    return None


def read_project_edition(project_root: Path) -> Tuple[Optional[str], Optional[Path]]:
    """读取项目级 edition：settings.yaml 优先，其次 tca-localscan 的 settings.json。"""
    d = Path(project_root) / PROJECT_PARENT_DIR_NAME / PROJECT_DIR_NAME
    for name in PROJECT_SETTINGS_FILES:
        p = d / name
        raw = _read_project_edition_raw(p)
        if raw is None:
            continue
        ed = normalize_edition(raw)
        if ed is not None:
            return ed, p
        _warn_invalid(raw, str(p))
    return None, None


def _argv_value(argv: Sequence[str], flag: str) -> Optional[str]:
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(flag + "="):
            return a[len(flag) + 1:]
    return None


def detect_project_root(argv: Sequence[str]) -> Path:
    """从命令行推断项目根：--source-dir > --project-dir > 当前目录。"""
    for flag in ("--source-dir", "--project-dir"):
        v = _argv_value(argv, flag)
        if v:
            return Path(v).expanduser()
    return Path.cwd()


def detect_cli_edition(argv: Sequence[str]) -> Optional[str]:
    """命令行显式指定的 edition：--edition X 或 set-edition X。"""
    v = _argv_value(argv, "--edition")
    if v is None and "set-edition" in argv:
        i = list(argv).index("set-edition")
        if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            v = argv[i + 1]
    return normalize_edition(v) if v else None


def resolve_edition(project_root: Optional[Path] = None,
                    argv: Optional[Sequence[str]] = None) -> Tuple[str, str]:
    """决议当前 edition，返回 (edition, source)。"""
    argv = list(sys.argv[1:] if argv is None else argv)
    ed = detect_cli_edition(argv)
    if ed:
        return ed, SOURCE_CLI
    root = project_root if project_root is not None else detect_project_root(argv)
    ed, _ = read_project_edition(root)
    if ed:
        return ed, SOURCE_PROJECT
    ed = read_active_edition()
    if ed:
        return ed, SOURCE_POINTER
    return DEFAULT_EDITION, SOURCE_DEFAULT


def resolve_config_module(edition: str) -> str:
    """把 edition 映射为配置模块名（未知 / 空回退默认版本）。"""
    return _CONFIG_MODULES.get(normalize_edition(edition) or DEFAULT_EDITION)


try:
    ACTIVE_EDITION, EDITION_SOURCE = resolve_edition()
except Exception as _e:  # 决议失败不阻断：回退默认版本
    EDITION_WARNINGS.append(f"版本决议失败（{type(_e).__name__}），按默认 {DEFAULT_EDITION} 处理")
    ACTIVE_EDITION, EDITION_SOURCE = DEFAULT_EDITION, SOURCE_DEFAULT

_cfg_module = importlib.import_module(resolve_config_module(ACTIVE_EDITION))
cfg: Any = _cfg_module


def reload_for_edition(edition: str) -> Any:
    """按参数 edition 加载对应的配置模块，返回 cfg（不改变 ACTIVE_EDITION）。"""
    global _cfg_module, cfg
    mod_name = resolve_config_module(edition)
    if _cfg_module.__name__ != mod_name:
        _cfg_module = importlib.import_module(mod_name)
    cfg = _cfg_module
    return cfg


def edition_source_label(source: str = "") -> str:
    """版本来源的中文说明（用于输出）。"""
    return {
        SOURCE_CLI: "命令行指定",
        SOURCE_PROJECT: "项目级 .codebuddy/.tca/settings.yaml",
        SOURCE_POINTER: "~/.tca/active_edition",
        SOURCE_DEFAULT: "默认",
    }.get(source or EDITION_SOURCE, source or EDITION_SOURCE)


def is_private() -> bool:
    return ACTIVE_EDITION == EDITION_PRIVATE


def is_saas() -> bool:
    return ACTIVE_EDITION == EDITION_SAAS
