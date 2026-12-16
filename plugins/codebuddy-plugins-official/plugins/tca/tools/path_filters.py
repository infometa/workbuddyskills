#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一路径过滤规则 —— 智能安全审计（AI推理引擎 + TCA分析引擎）与快速通道（敏感信息检测 / 标准安全扫描）共用。

规则来源（三层合并，任一命中即过滤）：
  1. 内置默认排除（DEFAULT_EXCLUDE_GROUPS）：IDE / TCA 配置目录、第三方依赖、构建产物、锁文件、二进制 / 媒体文件；
  2. 测试文件（TEST_GROUP，可选）：智能安全审计默认跳过，快速通道默认不跳过（测试代码里的硬编码密钥同样是泄露）；
  3. 用户自定义：settings.yaml 的 regex_include / regex_exclude（项目级 > 全局），命令行 --regex-include /
     --regex-exclude 优先（显式空串即清除）。include 为白名单——配置后不匹配的文件一律过滤。

规则语法：基于项目根的相对路径（posix）正则，英文逗号分隔多条；匹配语义为**整串匹配**（与 quickscan
客户端一致，锚定由客户端处理，本地用 re.fullmatch 模拟）。目录规则写成 `<dir>/.*`。

纯标准库，Python 3.8+。本模块不打印任何内容，由调用方决定如何提示用户。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 任意深度前缀：`(.*/)?name/.*` 匹配根目录或任意子目录下的 name/
_ANY = r"(.*/)?"


def _dirs(*names: str) -> Tuple[str, ...]:
    return tuple(f"{_ANY}{n}/.*" for n in names)


# (分组 key, 中文标签, 规则元组)。分组用于给用户提示「过滤了哪些文件」，key 也写进 skip_reason。
DEFAULT_EXCLUDE_GROUPS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    (
        "ide",
        "IDE / 工具配置目录",
        _dirs(r"\.git", r"\.idea", r"\.vscode", r"\.codebuddy", r"\.workbuddy", r"\.cursor"),
    ),
    (
        "tca",
        "TCA 配置与历史报告",
        # 旧版项目级 .tca/（含 settings.yaml 令牌）与 tca_report/（老版 tca-localscan 报告目录）；
        # 新版项目级目录 .codebuddy/.tca/ 已被 ide 分组的 .codebuddy/ 整体覆盖
        (r"\.tca/.*", r"tca_report/.*"),
    ),
    (
        "deps",
        "第三方依赖 / 虚拟环境",
        _dirs("node_modules", "vendor", r"\.venv", r"\.tox"),
    ),
    (
        "build",
        "构建产物 / 缓存 / 生成代码",
        _dirs(
            "dist", "build", "out", "target", r"\.next", r"\.nuxt", r"\.turbo",
            "coverage", "__pycache__", "__generated__",
        ),
    ),
    (
        "lock",
        "依赖锁文件",
        (
            _ANY + r"(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Pipfile\.lock"
            r"|Cargo\.lock|go\.sum|composer\.lock|Gemfile\.lock)",
            r".*\.lock",
        ),
    ),
    (
        "binary",
        "二进制 / 压缩包 / 媒体 / 压缩后的前端产物",
        (
            r".*\.(min\.js|min\.css|map|svg|png|jpe?g|gif|webp|ico|pdf|zip|tar|gz"
            r"|jar|class|pyc|so|dll|dylib|woff2?|ttf|eot)",
        ),
    ),
)

TEST_GROUP: Tuple[str, str, Tuple[str, ...]] = (
    "tests",
    "测试文件",
    (
        _ANY + r"(tests?|__tests__|spec)/.*",
        r".*_test\.[a-z]+",
        r".*\.(test|spec)\.[a-z]+",
    ),
)

# 用户规则的分组 key（写进 skip_reason / filter_reason）
USER_EXCLUDE_KEY = "user-exclude"
USER_INCLUDE_KEY = "user-include"
GROUP_LABELS: Dict[str, str] = {k: label for k, label, _ in DEFAULT_EXCLUDE_GROUPS}
GROUP_LABELS[TEST_GROUP[0]] = TEST_GROUP[1]
GROUP_LABELS[USER_EXCLUDE_KEY] = "用户配置的过滤路径（regex_exclude）"
GROUP_LABELS[USER_INCLUDE_KEY] = "不在用户配置的包含路径内（regex_include）"


# ==================== 规则解析 / 校验 ====================


def split_regex_list(raw: Any) -> List[str]:
    """把逗号分隔的正则列表拆成条目（去空白、丢空项）。与 quickscan 一致按英文逗号切分，
    因此单条正则内部不能使用英文逗号（如 `{1,3}`）。"""
    if raw is None:
        return []
    return [p.strip() for p in str(raw).split(",") if p.strip()]


def validate_regex_list(patterns: Sequence[str]) -> Optional[str]:
    """逐条编译校验，返回第一条错误描述；全部合法返回 None。"""
    for p in patterns:
        try:
            re.compile(p)
        except re.error as e:
            return f"{p!r}（{e}）"
    return None


def match_any(patterns: Sequence[str], rel_posix: str) -> bool:
    """规则匹配整个相对路径（与客户端语义对齐，本地用 fullmatch 模拟）。"""
    return any(re.fullmatch(p, rel_posix) for p in patterns)


def normalize_rel(path: str, root: Optional[Path] = None) -> str:
    """把候选 / 清单里的路径归一为相对 root 的 posix 路径（去 ./、绝对路径转相对）。"""
    p = str(path or "").strip().replace("\\", "/")
    if root is not None and os.path.isabs(p):
        try:
            p = Path(p).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return p
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/")


# ==================== PathFilter ====================


class PathFilter:
    """一次扫描 / 审计的生效过滤规则。"""

    def __init__(
        self,
        include: Sequence[str] = (),
        exclude: Sequence[str] = (),
        skip_tests: bool = False,
        include_source: Optional[str] = None,
        exclude_source: Optional[str] = None,
    ) -> None:
        self.include: List[str] = list(include)
        self.exclude: List[str] = list(exclude)
        self.skip_tests = bool(skip_tests)
        self.include_source = include_source if self.include else None
        self.exclude_source = exclude_source if self.exclude else None
        groups = list(DEFAULT_EXCLUDE_GROUPS)
        if self.skip_tests:
            groups.append(TEST_GROUP)
        self._groups: List[Tuple[str, str, Tuple[str, ...]]] = groups

    # ---- 规则视图 ----

    def default_exclude_patterns(self) -> List[str]:
        return [p for _, _, pats in self._groups for p in pats]

    def exclude_patterns(self) -> List[str]:
        """下发给 quickscan --regex-exclude 的完整列表：默认（+测试）+ 用户追加。"""
        return self.default_exclude_patterns() + self.exclude

    def exclude_regex(self) -> str:
        return ",".join(self.exclude_patterns())

    # ---- 判定 ----

    def exclude_reason(self, rel_posix: str) -> Optional[str]:
        """命中排除规则时返回分组 key（ide / deps / ... / tests / user-exclude），否则 None。"""
        for key, _, pats in self._groups:
            if match_any(pats, rel_posix):
                return key
        if self.exclude and match_any(self.exclude, rel_posix):
            return USER_EXCLUDE_KEY
        return None

    def classify(self, rel_posix: str) -> Optional[str]:
        """文件是否被过滤：返回分组 key；保留返回 None。include 白名单最后判定。"""
        reason = self.exclude_reason(rel_posix)
        if reason:
            return reason
        if self.include and not match_any(self.include, rel_posix):
            return USER_INCLUDE_KEY
        return None

    def dir_exclude_reason(self, rel_dir_posix: str) -> Optional[str]:
        """目录是否整体被排除（用于遍历剪枝；include 不在目录层判定）。"""
        return self.exclude_reason(rel_dir_posix.rstrip("/") + "/")

    def filter_files(self, rel_paths: Sequence[str]) -> Tuple[List[str], Dict[str, List[str]]]:
        """按全部规则过滤文件清单，返回 (保留, {分组 key: [被过滤路径]})。"""
        kept: List[str] = []
        dropped: Dict[str, List[str]] = {}
        for p in rel_paths:
            reason = self.classify(p)
            if reason:
                dropped.setdefault(reason, []).append(p)
            else:
                kept.append(p)
        return kept, dropped

    # ---- 对外描述 ----

    def describe(self) -> Dict[str, Any]:
        """生效规则的结构化描述（写入 JSON / scope.md，供提示用户）。"""
        return {
            "default_groups": [
                {"key": k, "label": label, "patterns": list(pats)} for k, label, pats in self._groups
            ],
            "skip_tests": self.skip_tests,
            "include": self.include,
            "include_source": self.include_source,
            "exclude": self.exclude,
            "exclude_source": self.exclude_source,
        }


# ==================== 用户规则决议 ====================


def resolve_user_rules(
    cli_include: Optional[str],
    cli_exclude: Optional[str],
    config: Dict[str, Any],
    config_sources: Dict[str, str],
) -> Tuple[Dict[str, Any], Optional[str]]:
    """决议用户自定义 include / exclude（命令行 > settings.yaml 项目级 > 全局）。

    命令行传入（含空串）即覆盖配置。返回
    ({include, include_source, exclude, exclude_source}, error)。
    """
    out: Dict[str, Any] = {}
    for key, cli_val in (("regex_include", cli_include), ("regex_exclude", cli_exclude)):
        if cli_val is not None:
            raw, source = cli_val, "cli"
        else:
            raw = config.get(key, "")
            source = config_sources.get(key) if str(raw or "").strip() else None
        patterns = split_regex_list(raw)
        err = validate_regex_list(patterns)
        if err:
            flag = "--" + key.replace("_", "-")
            where = "命令行 " + flag if source == "cli" else f"settings.yaml（{source}）字段 {key}"
            return {}, f"{where} 存在非法正则：{err}"
        short = key.split("_", 1)[1]
        out[short] = patterns
        out[f"{short}_source"] = source if patterns else None
    return out, None


def build_filter(
    user_rules: Dict[str, Any], skip_tests: bool = False
) -> PathFilter:
    return PathFilter(
        include=user_rules.get("include") or [],
        exclude=user_rules.get("exclude") or [],
        skip_tests=skip_tests,
        include_source=user_rules.get("include_source"),
        exclude_source=user_rules.get("exclude_source"),
    )


def load_filter_from_settings(
    project_root: Path, skip_tests: bool = False
) -> Tuple[PathFilter, Optional[str]]:
    """从 settings.yaml（全局 + 项目级）读取用户规则并构造 PathFilter。

    用户规则非法时返回 (仅默认规则的 PathFilter, error)，由调用方提示用户修正。
    配置读取失败（如文件损坏）同样退回默认规则。
    """
    try:
        import tca_settings  # 局部导入：与 tca_engine 共用分层配置
        from tca_engine_config import cfg

        config, sources, _warnings = tca_settings.load_layered(
            Path(cfg.TCA_HOME).expanduser() / "settings.yaml", project_root
        )
    except Exception as e:  # noqa: BLE001 —— 配置异常不阻塞审计，退回默认规则
        return PathFilter(skip_tests=skip_tests), f"读取 settings.yaml 失败：{type(e).__name__}"
    rules, err = resolve_user_rules(None, None, config, sources)
    if err:
        return PathFilter(skip_tests=skip_tests), err
    return build_filter(rules, skip_tests), None


# ==================== 「过滤了哪些文件」统计 ====================

MAX_SAMPLES_PER_GROUP = 5
MAX_DIRS_LISTED = 30


def summarize_dropped(dropped: Dict[str, List[str]]) -> Dict[str, Any]:
    """把 filter_files 的 dropped 汇总为 {key: {label, count, samples}}。"""
    return {
        key: {
            "label": GROUP_LABELS.get(key, key),
            "count": len(paths),
            "samples": paths[:MAX_SAMPLES_PER_GROUP],
        }
        for key, paths in dropped.items()
    }


def scan_filtered(
    source_dir: Path,
    pf: PathFilter,
    rel_dir: str = "",
    max_files: int = 50_000,
) -> Dict[str, Any]:
    """遍历 source_dir/rel_dir，统计会被过滤的目录与文件（被排除的目录整体剪枝、不下钻）。

    返回：
      {
        "excluded_dirs": [{"path": "node_modules/", "group": "deps", "label": "..."}],  # 至多 MAX_DIRS_LISTED
        "excluded_dirs_total": N,
        "excluded_files": {key: {label, count, samples}},
        "kept_files": N,
        "truncated": bool      # 文件数超过 max_files 提前停止
      }
    不跟随目录符号链接。
    """
    root = source_dir if rel_dir in ("", ".") else source_dir / rel_dir
    excluded_dirs: List[Dict[str, str]] = []
    excluded_dirs_total = 0
    dropped: Dict[str, List[str]] = {}
    kept = 0
    visited = 0
    truncated = False
    if not root.is_dir():
        return {
            "excluded_dirs": [], "excluded_dirs_total": 0, "excluded_files": {},
            "kept_files": 0, "truncated": False,
        }
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dirpath = Path(dirpath).relative_to(source_dir).as_posix()
        prefix = "" if rel_dirpath == "." else rel_dirpath + "/"
        keep_dirs = []
        for d in sorted(dirnames):
            reason = pf.dir_exclude_reason(f"{prefix}{d}")
            if reason:
                excluded_dirs_total += 1
                if len(excluded_dirs) < MAX_DIRS_LISTED:
                    excluded_dirs.append(
                        {"path": f"{prefix}{d}/", "group": reason, "label": GROUP_LABELS.get(reason, reason)}
                    )
            else:
                keep_dirs.append(d)
        dirnames[:] = keep_dirs
        for name in sorted(filenames):
            visited += 1
            rel = f"{prefix}{name}"
            reason = pf.classify(rel)
            if reason:
                dropped.setdefault(reason, []).append(rel)
            else:
                kept += 1
        if visited >= max_files:
            truncated = True
            break
    return {
        "excluded_dirs": excluded_dirs,
        "excluded_dirs_total": excluded_dirs_total,
        "excluded_files": summarize_dropped(dropped),
        "kept_files": kept,
        "truncated": truncated,
    }


def format_notice(pf: PathFilter, filtered: Optional[Dict[str, Any]] = None) -> List[str]:
    """生成给用户看的过滤提示（多行中文）。filtered 为 scan_filtered / 文件清单统计结果。"""
    lines: List[str] = []
    labels = "、".join(label for _, label, _ in pf._groups)  # noqa: SLF001
    lines.append(f"默认过滤：{labels}")
    if pf.exclude:
        lines.append(f"追加过滤（{pf.exclude_source}）：{','.join(pf.exclude)}")
    if pf.include:
        lines.append(f"仅包含（{pf.include_source}）：{','.join(pf.include)}")
    if filtered:
        dirs = filtered.get("excluded_dirs") or []
        total_dirs = filtered.get("excluded_dirs_total", len(dirs))
        by_label: Dict[str, List[str]] = {}
        for d in dirs:
            by_label.setdefault(d["label"], []).append(d["path"])
        for label, paths in by_label.items():
            shown = "、".join(paths[:8])
            more = f" 等 {len(paths)} 个" if len(paths) > 8 else ""
            lines.append(f"本次已过滤目录（{label}）：{shown}{more}")
        if total_dirs > len(dirs):
            lines.append(f"（被过滤目录共 {total_dirs} 个，仅列出前 {len(dirs)} 个）")
        for _key, info in (filtered.get("excluded_files") or {}).items():
            sample = "、".join(info["samples"][:3])
            more = " 等" if info["count"] > 3 else ""
            lines.append(f"本次已过滤文件（{info['label']}）：{info['count']} 个，如 {sample}{more}")
        if filtered.get("truncated"):
            lines.append("（文件较多，统计已提前截止，以上为部分结果）")
    return lines
