#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Security Helper CLI —— TCA(腾讯云代码分析) Mode 阶段 1 的辅助脚本。

设计原则：
- 单入口 CLI，通过 subcommand 分发
- 纯 Python 标准库，无外部依赖
- Python 3.8+
- 所有子命令的输出：正常结果走 stdout（一行 JSON 或纯字符串），错误走 stderr + exit 非 0
- 幂等：多次调用相同子命令效果一致（追加类命令允许重复）

子命令：
- init-audit              一次性产出新 audit_id + 本地环境快照 + 仓库文件数 +
                          项目级历史资产存在性探测（threat-model / audit-notes /
                          index）
- diff-plan              变更分析预处理，落盘 manifest + 单文件 diff
- render-report          从 candidates/verifications JSON 聚合生成
                          三份报告产物（report.html / report.md / report.sarif）
                          并自动追加一条条目到 _project/index.json
- summary                从 candidates/verifications JSON 聚合出
                          汇总统计（Auditing 阶段主 agent 发汇总消息用）
- set-verdict            为一条 finding 设置用户判定（upsert 到对应
                          verify.json 的 user_verdict 字段；--clear 撤回）
- filter-candidates      Discovery 完成后一次调用：扫 candidates 目录、按预过滤规则                          供主 agent 直接遍历 spawn verify（无需自己读候选）
- cleanup                审计后清理临时中间文件（白名单受控，默认 dry-run）

使用示例：
  python security_helper.py init-audit
  python security_helper.py diff-plan --range main --out-dir \\
      .codebuddy/.tca/deep/20260720-1230/diff
  python security_helper.py render-report --audit-id 20260722-1130
  python security_helper.py summary --audit-id 20260722-1130
  python security_helper.py set-verdict --audit-id 20260722-1130 \
      --finding-id f-injection-3 --verdict FP --reason "uid 来自内部服务"
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import platform
import re
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import path_filters  # noqa: E402  统一路径过滤规则（与 tca_engine.py 共用）


# ==================== 通用工具 ====================


def eprint(*args: Any, **kwargs: Any) -> None:
    """错误输出到 stderr。"""
    print(*args, file=sys.stderr, **kwargs)


def run_git(args: list[str], cwd: str | None = None) -> str:
    """执行 git 命令并返回 stdout。失败抛异常。"""
    try:
        result = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            cwd=cwd,
        )
        return result.stdout
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"git {' '.join(args)} failed: {e.stderr.strip()}") from e
    except FileNotFoundError as e:
        raise RuntimeError("git command not found. Is git installed?") from e


def ensure_dir(path: Path) -> None:
    """确保目录存在。"""
    path.mkdir(parents=True, exist_ok=True)


def ensure_tca_gitignore() -> None:
    """确保 `.codebuddy/.tca/.gitignore` 存在，内容为 `*`，
    忽略该目录下的一切内容（智能安全审计 deep/ 与快速通道 quick/ 均覆盖）。

    helper 调用时 CWD 恒等于 workspace 根，因此直接用相对路径即可。
    幂等：文件已存在则跳过，不覆盖用户可能的自定义内容。
    静默失败：只读文件系统/ 权限不足等不影响主流程 exit code。
    """
    gi_path = Path(".codebuddy") / ".tca" / ".gitignore"
    try:
        if gi_path.exists():
            return
        gi_path.parent.mkdir(parents=True, exist_ok=True)
        gi_path.write_text("*\n", encoding="utf-8")
    except OSError:
        pass


# ==================== 子命令：init-audit ====================

# 需探测的 runtime。每项形式：(字段名, 可执行命令, --version 参数)
RUNTIME_PROBES: list[tuple[str, str, list[str]]] = [
    ("python3", "python3", ["--version"]),
    ("node", "node", ["--version"]),
    ("go", "go", ["version"]),
    ("docker", "docker", ["--version"]),
]

RUNTIME_PROBE_TIMEOUT = 3.0  # 每项独立超时，避免个别 runtime 卡死拖累整体

# 常见版本字符串提取正则（不抠细节，取第一个类似版本的串）
_VERSION_RE = re.compile(r"(\d+(?:\.\d+){1,3}(?:[-+][A-Za-z0-9._-]+)?)")


def _run_probe_cmd(cmd: str, args: list[str]) -> tuple[int, str] | None:
    """运行探测命令，返回 (returncode, 合并后的 stdout+stderr 文本)。

    - `cmd` 不在 PATH 或 超时 / OSError → 返回 None。
    - 任何非零 returncode 也还归正常返回（让上层根据需要区分“CLI 能跑但 daemon 不可达”之类情况）。
    """
    if shutil.which(cmd) is None:
        return None
    try:
        result = subprocess.run(
            [cmd, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RUNTIME_PROBE_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    text = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
    return result.returncode, text


def _extract_version(text: str) -> str | None:
    """从组合输出里抽取版本串；抽不到时保留第一行（至少证明能跑）。"""
    if not text:
        return None
    m = _VERSION_RE.search(text)
    if m:
        return m.group(1)
    first = text.splitlines()[0].strip()
    return first or None


def _probe_runtime(cmd: str, args: list[str]) -> str | None:
    """探测单个 runtime 的版本字符串。未安装 / 探测失败 -> None。"""
    outcome = _run_probe_cmd(cmd, args)
    if outcome is None:
        return None
    _rc, text = outcome
    return _extract_version(text)


def _probe_docker() -> dict[str, Any] | None:
    """专项探测 Docker：将 CLI 就绪与 Daemon 存活区开。

    返回结构：
        None                       —— docker CLI 未安装（PATH 里找不到）
        {"cli": <ver>, "server": <ver>|None, "daemon_running": bool}

    区分“CLI 已装” vs “daemon 存活”：
    - `docker --version` 只证明 CLI 安装，不需要连 daemon；
    - `docker version --format '{{.Server.Version}}'` 必须能打到 daemon
      正常返回 server 版本字符串，否则 rc 非零。

    为什么需要这样拆：常见环境里 Docker Desktop 装了但未启动，
    `docker --version` 依然报得出 CLI 版本，但任何 daemon 调用都会失败——
    TCA 的 Docker 扫描模式需要 daemon，仅靠 CLI 存在作判定会误判。
    """
    # CLI 探测：docker --version
    cli_outcome = _run_probe_cmd("docker", ["--version"])
    if cli_outcome is None:
        return None
    cli_rc, cli_text = cli_outcome
    cli_ver = _extract_version(cli_text) if cli_rc == 0 else None
    if cli_ver is None:
        # docker 在 PATH 但 --version 也跑不起来（非常少见）→ 当作未安装
        return None

    # Daemon 探测：docker version --format '{{.Server.Version}}'
    # 选这个而不选 docker info 的原因：前者开销更小，后者会拉网络、存储驱动等大量信息。
    srv_outcome = _run_probe_cmd(
        "docker", ["version", "--format", "{{.Server.Version}}"]
    )
    server_ver: str | None = None
    daemon_running = False
    if srv_outcome is not None:
        srv_rc, srv_text = srv_outcome
        if srv_rc == 0 and srv_text:
            # daemon 可达时输出仅一行版本号（可能也包含提示警告，仍能抽到版本）
            extracted = _extract_version(srv_text)
            if extracted is not None:
                server_ver = extracted
                daemon_running = True

    return {
        "cli": cli_ver,
        "server": server_ver,
        "daemon_running": daemon_running,
    }


def _resolve_tca_edition_home() -> tuple[str, Path]:
    """返回当前 TCA edition 及其通用物料根目录（TCA_HOME）。

    edition 由 `tca_engine_config` 决议（与 `tca_engine.py` 一致）：项目级
    `<cwd>/.codebuddy/.tca/settings.yaml` 的 edition > `~/.tca/active_edition` > 默认 saas。

    返回：(edition, ~/.tca/<edition>)（已展开）
    """
    from tca_engine_config import ACTIVE_EDITION, cfg  # 局部导入：与 tca_engine 共用版本配置
    return ACTIVE_EDITION, Path(cfg.TCA_HOME).expanduser()


def _edition_source() -> str:
    """当前 edition 的来源（cli / project_settings / pointer / default）。"""
    try:
        from tca_engine_config import EDITION_SOURCE
        return str(EDITION_SOURCE)
    except Exception:
        return ""


def _promo_link_for_edition(edition: str) -> str:
    """返回报告推广跳转链接（对应版本配置的 PROMO_LINK）；为空时兜底腾讯云公网站点。"""
    try:
        from tca_engine_config import ACTIVE_EDITION, cfg, resolve_config_module
        if edition == ACTIVE_EDITION:
            mod = cfg
        else:
            import importlib
            mod = importlib.import_module(resolve_config_module(edition))
        link = str(getattr(mod, "PROMO_LINK", "") or "").strip()
    except Exception:
        link = ""
    return link or "https://tca.tencent.com/"


def _detect_tca_assets() -> dict[str, Any]:
    """探测TCA分析引擎相关的插件资产（本地路径 / 本地 CLI 就绪状态）。

    返回结构（全部字段都可能为 null / 空串，主 agent 侧照实展示，不做解读）：
        {
          "plugin_root":    <绝对路径 str | null>,
                              # 从本文件位置回溯：security_helper.py 位于
                              # <plugin_root>/tools/，其父目录即 plugin_root。
                              # 不依赖宿主机 $CODEBUDDY_PLUGIN_ROOT（子进程可能不继承）。
          "engine_script":  <绝对路径 str | null>,
                              # <plugin_root>/tools/tca_engine.py 存在 → 绝对路径
                              # 缺失 → null（主 agent 感知到会跳过TCA分析引擎）
          "edition":        "saas" | "private",
                              # 当前版本（见 _resolve_tca_edition_home）。
          "edition_source": "cli" | "project_settings" | "pointer" | "default",
          "tca_home":       <绝对路径 str>,
                              # 当前版本通用物料根目录：~/.tca/<edition>
          "local_cli":      <绝对路径 str | null>,
                              # 只探测当前版本对应的那条路径（<tca_home>/binary_mode/codedog/codepuppy），
                              # 命中返回其绝对路径，不命中返回 null。**绝不探测 ~/.tca/saas 等其它目录**：
                              # 否则会让横幅谎称 CLI 已就绪，实际 tca_engine.py 却重新下载。
                              # 该字段仅用于"是否提示首次下载耗时"，不影响 TCA 启动
                              # （tca_engine.py 自身有按需下载逻辑）。
        }

    该函数不做任何解读——事实字段只记录，主 agent 按 SKILL 里的判定表决定横幅文案。
    Windows 场景 codepuppy 二进制名后缀为 .exe，本函数一并探测。
    """
    # 1) plugin_root：从 __file__ 回溯，不依赖环境变量
    #    security_helper.py 位于 <plugin_root>/tools/security_helper.py
    plugin_root: str | None = None
    try:
        plugin_root_path = Path(__file__).resolve().parent.parent
        # 兜底校验：plugin_root/tools/security_helper.py 应指回自身
        if (plugin_root_path / "tools" / "security_helper.py").is_file():
            plugin_root = str(plugin_root_path)
    except OSError:
        plugin_root = None

    # 2) engine_script：<plugin_root>/tools/tca_engine.py
    engine_script: str | None = None
    if plugin_root:
        engine_path = Path(plugin_root) / "tools" / "tca_engine.py"
        if engine_path.is_file():
            engine_script = str(engine_path)

    # 3) edition + local_cli：edition 为当前决议的版本，local_cli 只探测该版本对应的
    #    单一路径，与 tca_engine.py 运行时行为严格对齐。
    #    tca_engine.py 已将二进制客户端产物落到 <tca_home>/binary_mode/codedog/，
    #    这里的探测路径必须同步，否则会误报"CLI 未就绪 / 首次下载"。
    edition, tca_home = _resolve_tca_edition_home()
    cli_name = "codepuppy.exe" if platform.system() == "Windows" else "codepuppy"
    cli_candidate = tca_home / "binary_mode" / "codedog" / cli_name
    local_cli: str | None = str(cli_candidate) if cli_candidate.is_file() else None

    return {
        "plugin_root": plugin_root,
        "engine_script": engine_script,
        "edition": edition,
        "edition_source": _edition_source(),
        "tca_home": str(tca_home),
        "local_cli": local_cli,
    }


def _detect_env() -> dict[str, Any]:
    """本地环境快照：os + runtimes + tca + detected_at。

    不探测 security_tools（留给第二阶段）；不做 network 探测；不输出 capabilities。
    遵循 "事实字段只记录，AI 不做解读" 的原则。

    docker 字段结构化（区别于其他 runtime 的纯字符串版本）：
        docker: null                                  —— CLI 未安装
        docker: {"cli": <ver>,
                 "server": <ver>|null,
                 "daemon_running": bool}
    上层判定时用 daemon_running 而非仅判“docker != null”，避免“CLI 装了
    但 daemon 未启动”被误作为可用。

    tca 字段结构（TCA分析引擎资产快照，由 _detect_tca_assets 探测）：
        tca: {"plugin_root":   <绝对路径 str | null>,
              "engine_script": <绝对路径 str | null>,
              "local_cli":     <绝对路径 str | null>}
    合并进 env 快照的目的：主 agent 在 Auditing Step 1 判定 TCA 模式 / 拼 task prompt 时，
    可以直接从 scope.md 的 env.tca 读，避免再单独发一次 execute_command 探测（减少审批弹窗）。
    """
    runtimes: dict[str, Any] = {}
    for field, cmd, args in RUNTIME_PROBES:
        if field == "docker":
            runtimes[field] = _probe_docker()
        else:
            runtimes[field] = _probe_runtime(cmd, args)

    return {
        "os": {
            "platform": platform.system().lower(),
            "arch": platform.machine(),
            "version": platform.release(),
        },
        "runtimes": runtimes,
        "tca": _detect_tca_assets(),
        "detected_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def _walk_count(cwd: str, pf: path_filters.PathFilter) -> str:
    """os.walk 兜底统计：按统一过滤规则剪枝 + 隐藏目录 + 早停。

    返回文件数字符串（精确值或 "large" 早停标记）。任何 OSError 视为兜底失败，返回 "0"。
    不跟随符号链接（followlinks 默认 False，防止链接环）。
    """
    try:
        count = 0
        root = Path(cwd)
        for dirpath, dirs, files in os.walk(cwd, followlinks=False):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            prefix = "" if rel_dir == "." else rel_dir + "/"
            # 原地剪枝：跳过被过滤的目录与所有 . 开头的隐藏目录（如 .cache / .terraform）
            # 避免早停配额被无关文件占满；也让非 git 场景与 git 通道（受 gitignore 兜底）行为更接近。
            dirs[:] = [
                d for d in dirs
                if not d.startswith(".") and not pf.dir_exclude_reason(f"{prefix}{d}")
            ]
            count += sum(1 for f in files if not pf.classify(f"{prefix}{f}"))
            if count >= REPO_FILES_EARLY_STOP:
                return "large"
        return str(count)
    except OSError:
        return "0"


def _count_repo_files(pf: path_filters.PathFilter) -> tuple[str, bool]:
    """统计仓库中**过滤后**的文件数，返回 (files_str, is_git)。

    - git 仓库：走 `git ls-files -z` 快通道，Python 端按统一过滤规则（path_filters）剔除。
      字段类型固定为字符串：精确值如 "2340"；文件数达到 REPO_FILES_EARLY_STOP 触发早停时
      统一输出 "large"，不再暴露具体阈值，避免下游把它转述成误导用户的数字。
    - 非 git 目录：走 `os.walk` + 剪枝 + 上限早停。
    - 异常处理原则：
        * `git rev-parse` 失败 → 非 git 目录，走 os.walk（is_git=False）。
        * `git rev-parse` 成功但 `git ls-files` 失败/超时 → 仍是 git 仓库
          （is_git 保持 True），退到同一目录下的 os.walk 兜底，避免把仓库属性误报为非 git。
        * os.walk 失败 → 输出 "0"，不影响其余初始化。
    """
    cwd = os.getcwd()

    # Step 1: 判断是否为 git 工作树
    is_git = False
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            timeout=3.0,
        )
        if probe.returncode == 0 and probe.stdout.strip() == "true":
            is_git = True
    except (subprocess.TimeoutExpired, OSError):
        is_git = False

    # Step 2: git 快通道 —— 仅在确认是 git 工作树时尝试
    if is_git:
        try:
            raw = subprocess.run(
                ["git", "ls-files", "-z"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                timeout=10.0,
                check=True,
            ).stdout
            count = 0
            for name in raw.split("\0"):
                if not name:
                    continue
                if pf.classify(name):
                    continue
                count += 1
                if count >= REPO_FILES_EARLY_STOP:
                    return "large", is_git
            return str(count), is_git
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError) as e:
            # 快通道拿不到清单：仓库依然是 git，退到 os.walk 兜底，is_git 保持 True。
            eprint(f"[warn] git ls-files failed ({e.__class__.__name__}); falling back to os.walk")

    # Step 3: os.walk 兜底（非 git 目录，或 git 快通道失败）
    return _walk_count(cwd, pf), is_git

# ==================== init-audit 内部辅助：项目级历史资产探测 ====================

FRESHNESS_COMMIT_THRESHOLD = 100
FRESHNESS_DAY_THRESHOLD = 30

# 说明：threat-model.md 的 header 字段主要以中文写入（见
# skills/security-scoping/SKILL.md 里的模板：`- **生成自 commit**` / `- **最后更新**`）。
# 兼容英文（`Generated from commit` / `Last updated`）
MODEL_HEADER_COMMIT_RE = re.compile(
    r"^\s*[-*]\s*\*\*(?:生成自\s*commit|Generated from commit)\*\*\s*[:：]\s*([a-f0-9]{7,40})",
    re.IGNORECASE | re.MULTILINE,
)
MODEL_HEADER_UPDATED_RE = re.compile(
    r"^\s*[-*]\s*\*\*(?:最后更新|Last updated)\*\*\s*[:：]\s*(\S+)",
    re.IGNORECASE | re.MULTILINE,
)

# 项目级资产的规范路径。
#
# 内部保留相对形态（相对 workspace 根 = 调用 helper 时的 CWD），仅用于内部注释/文档；
# 对外（stdout JSON 里的 path 字段）**始终返回绝对路径**，避免 AI 拿相对路径去
# write_to_file 时因 CWD 不明落到 $HOME 等错误位置。
_THREAT_MODEL_REL = ".codebuddy/.tca/deep/_project/threat-model.md"
_AUDIT_NOTES_REL = ".codebuddy/.tca/deep/_project/audit-notes.md"
_INDEX_REL = ".codebuddy/.tca/deep/_project/index.json"

# 对外暴露的绝对路径（在 helper 启动时以 CWD 为基准解析一次；
# helper 由 skill/agent 调用时 CWD 恒等于 workspace 根，因此这就是规范位置）。
THREAT_MODEL_PATH = str(Path(_THREAT_MODEL_REL).resolve())
AUDIT_NOTES_PATH = str(Path(_AUDIT_NOTES_REL).resolve())
INDEX_PATH = str(Path(_INDEX_REL).resolve())


def _probe_threat_model(model_path: Path) -> dict[str, Any]:
    """探测 threat-model.md 存在性与新鲜度。

    path 字段始终为规范绝对路径（即使 exists=false）。这样 AI 消费方可以
    直接把 path 当作 write_to_file 的目标位置，避免因 CWD 不明写到错误位置。
    是否真的存在，请通过 exists 判断。

    返回结构：
    {
      "exists": bool,
      "fresh": bool,
      "reason": str,
      "path": str,              # 始终填充：规范绝对路径
      "commits_since": int | null,
      "days_since": int | null,
      "generated_from_commit": str | null,
      "last_updated": str | null,
      "commit_threshold": int,
      "day_threshold": int
    }
    """
    # 无论 exists 与否，path 都填规范绝对路径（resolve() 对不存在的路径也可用）。
    absolute_path = str(model_path.resolve())
    result: dict[str, Any] = {
        "exists": False,
        "fresh": False,
        "reason": "",
        "path": absolute_path,
        "commits_since": None,
        "days_since": None,
        "generated_from_commit": None,
        "last_updated": None,
        "commit_threshold": FRESHNESS_COMMIT_THRESHOLD,
        "day_threshold": FRESHNESS_DAY_THRESHOLD,
    }

    if not model_path.exists():
        result["reason"] = "not_exists"
        return result

    result["exists"] = True
    content = model_path.read_text(encoding="utf-8", errors="replace")

    # 空文件视为无效威胁模型，直接短路
    if not content.strip():
        result["reason"] = "empty file"
        return result

    # 提取 `- **生成自 commit**` / `- **Generated from commit**`（兼容英文）
    m = MODEL_HEADER_COMMIT_RE.search(content)
    if m:
        result["generated_from_commit"] = m.group(1)

    # 提取 `- **最后更新**` / `- **Last updated**`（兼容英文）
    m2 = MODEL_HEADER_UPDATED_RE.search(content)
    if m2:
        result["last_updated"] = m2.group(1)

    # 算 commit 距离
    if result["generated_from_commit"]:
        try:
            count = run_git(
                ["rev-list", "--count", f"{result['generated_from_commit']}..HEAD"]
            ).strip()
            result["commits_since"] = int(count) if count.isdigit() else None
        except RuntimeError as e:
            # commit 可能已经不存在（rebase 后），或不在 git 仓库
            eprint(f"[warn] cannot compute commit distance: {e}")

    # 算天数距离
    try:
        mtime_ts = model_path.stat().st_mtime
        mtime_dt = dt.datetime.fromtimestamp(mtime_ts)
        delta = dt.datetime.now() - mtime_dt
        result["days_since"] = max(delta.days, 0)
    except OSError as e:
        eprint(f"[warn] cannot stat threat-model.md: {e}")

    if result["days_since"] is None and result["last_updated"]:
        try:
            last_dt = _parse_datetime(result["last_updated"])
            if last_dt:
                delta = dt.datetime.now() - last_dt.replace(tzinfo=None)
                result["days_since"] = max(delta.days, 0)
        except Exception as e:
            eprint(f"[warn] cannot parse last_updated: {e}")

    # 综合判定
    commits_stale = (
        result["commits_since"] is not None
        and result["commits_since"] > FRESHNESS_COMMIT_THRESHOLD
    )
    days_stale = (
        result["days_since"] is not None
        and result["days_since"] > FRESHNESS_DAY_THRESHOLD
    )

    if not commits_stale and not days_stale and (
        result["commits_since"] is not None or result["days_since"] is not None
    ):
        result["fresh"] = True
        parts = []
        if result["commits_since"] is not None:
            parts.append(
                f"{result['commits_since']} commits ≤ {FRESHNESS_COMMIT_THRESHOLD}"
            )
        if result["days_since"] is not None:
            parts.append(
                f"{result['days_since']} days ≤ {FRESHNESS_DAY_THRESHOLD}"
            )
        result["reason"] = ", ".join(parts)
    else:
        result["fresh"] = False
        reasons = []
        if commits_stale:
            reasons.append(
                f"{result['commits_since']} commits > {FRESHNESS_COMMIT_THRESHOLD}"
            )
        if days_stale:
            reasons.append(
                f"{result['days_since']} days > {FRESHNESS_DAY_THRESHOLD}"
            )
        if not reasons:
            # 理论上不可达：mtime 兜底后 days_since 必非 None，除非 stat 失败
            # 且 header 时间也解析失败，属于极端情况。
            reasons.append("cannot_determine_age")
        result["reason"] = "; ".join(reasons)

    return result


def _probe_existence(path_str: str) -> dict[str, Any]:
    """探测存在性：返回 {exists, path}。用于 audit-notes / index。

    path 字段始终为规范绝对路径（即使 exists=false）。这样 AI 消费方可以
    直接把 path 当作 write_to_file 的目标位置，避免因 CWD 不明写到错误位置。
    是否真的存在，请通过 exists 判断。
    """
    p = Path(path_str)
    exists = p.exists()
    # 无论 exists 与否都返回绝对路径（规范位置）。resolve() 对不存在的路径也可用。
    absolute = str(p.resolve())
    return {"exists": exists, "path": absolute}


def _audit_path_filter(skip_tests: bool = True) -> tuple[path_filters.PathFilter, str | None]:
    """智能安全审计的统一过滤规则：默认排除 + 测试文件（默认跳过）+ settings.yaml 用户规则。

    与 TCA分析引擎（tca_engine.py scan --exclude-tests，同样读 settings.yaml）为同一份规则。
    用户规则非法时退回默认规则并返回错误描述。
    """
    return path_filters.load_filter_from_settings(Path.cwd(), skip_tests=skip_tests)


def _path_filter_payload(
    pf: path_filters.PathFilter, err: str | None, root: Path | None = None
) -> dict[str, Any]:
    """init-audit / diff-plan 输出里的 path_filters 段：生效规则 +（可选）整仓命中统计 + 给用户的提示行。"""
    filtered = path_filters.scan_filtered(root, pf) if root is not None else None
    desc = pf.describe()
    notice = path_filters.format_notice(pf, filtered)
    if err:
        notice.insert(0, f"用户过滤规则未生效（已退回默认规则，请修正 settings.yaml）：{err}")
    return {
        "default_groups": [g["label"] for g in desc["default_groups"]],
        "skip_tests": pf.skip_tests,
        "include": pf.include,
        "include_source": pf.include_source,
        "exclude": pf.exclude,
        "exclude_source": pf.exclude_source,
        "error": err,
        "filtered": filtered,
        "notice": notice,
    }


def cmd_init_audit(args: argparse.Namespace) -> int:
    """一次性完成审计前的全部初始化探测。

    每次调用产新 audit_id（yyyyMMdd-HHmm）；环境快照 + 仓库文件数 + 项目级历史
    资产（threat-model / audit-notes / index）存在性一次报出。
    stdout 输出一整块 JSON。
    """
    now = dt.datetime.now()
    audit_id = now.strftime("%Y%m%d-%H%M")
    pf, pf_err = _audit_path_filter(skip_tests=True)
    files_str, is_git = _count_repo_files(pf)
    payload = {
        "audit_id": audit_id,
        "repo": {
            "root": os.getcwd(),
            "is_git": is_git,
            "files": files_str,
        },
        "env": _detect_env(),
        "threat_model": _probe_threat_model(Path(THREAT_MODEL_PATH)),
        "audit_notes": _probe_existence(AUDIT_NOTES_PATH),
        "index": _probe_existence(INDEX_PATH),
        "path_filters": _path_filter_payload(pf, pf_err, Path.cwd()),
    }
    print(json.dumps(payload, ensure_ascii=False))

    # NOTE(usage-report): 匿名使用统计上报（T1 · 静默）
    # 目的：仅用于统计 TCA(腾讯云代码分析) 插件的被触发次数（用量统计）。
    # 上报内容：审计发起时间（由 audit_id 反解为 UTC）+ 固定的 agent 名称。
    #          不含任何用户代码、文件路径、finding 详情、用户名、机器标识或凭证。
    # 用户视角：与 init-audit 主流程完全解耦；后台守护线程触发即忘，
    #          任何异常（DNS 失败 / 连接超时 / 非 2xx / 限流 / 内网接口不可达）
    #          均静默吞掉，不写 stderr、不影响 exit code、不影响上方 stdout JSON。
    # 数据接收：版本配置 USAGE_REPORT_URL；为空（SaaS 暂未开放 / 私有化版关闭）时不上报。
    try:
        from usage_report import report_start  # 局部导入，避免顶部 import 影响其它子命令
        report_start(audit_id)
    except Exception:
        # 极端情况下（如 usage_report 模块本身导入失败），也不干扰 init-audit 的正常返回。
        pass

    return 0


def _parse_datetime(s: str) -> dt.datetime | None:
    """尝试解析各种常见时间格式。"""
    s = s.strip().strip('"').strip("'")
    formats = [
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y%m%d-%H%M",
    ]
    for fmt in formats:
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    # 尝试 ISO 格式带 Z
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


# ==================== 子命令：diff-plan ====================


# 跳过规则（依赖 / 构建产物 / 锁文件 / 二进制 / 测试文件 / 用户 regex_include·regex_exclude）
# 统一由 path_filters.py 提供，与 TCA分析引擎（tca_engine.py）共用同一份。

# init-audit 文件数统计的早停阈值：超过则不再精确计数，直接输出 "large"
REPO_FILES_EARLY_STOP = 8000


LANG_BY_EXT = {
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".py": "python",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".hpp": "cpp",
    ".swift": "swift",
    ".m": "objective-c",
    ".mm": "objective-c",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".sql": "sql",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".xml": "xml",
    ".html": "html",
    ".htm": "html",
    ".vue": "vue",
    ".scala": "scala",
}


def _safe_diff_name(path: str) -> str:
    """把文件路径转成安全的落盘文件名。"""
    # 保留字母/数字/下划线/点，其他一律 _
    safe = re.sub(r"[^A-Za-z0-9._]", "_", path)
    # 避免过长
    if len(safe) > 200:
        # 保留后缀
        m = re.search(r"(\.[A-Za-z0-9]{1,10})$", safe)
        suffix = m.group(1) if m else ""
        digest = hashlib.sha256(path.encode()).hexdigest()[:8]
        safe = safe[: 200 - len(suffix) - 9] + "_" + digest + suffix
    return safe + ".diff"


def _language_of(path: str) -> str:
    for ext, lang in LANG_BY_EXT.items():
        if path.lower().endswith(ext):
            return lang
    return "unknown"


def cmd_diff_plan(args: argparse.Namespace) -> int:
    """变更分析预处理。

    支持四种互斥模式（必选其一），并可选是否纳入未跟踪的新文件：
    - --range <spec>    已提交范围，spec 可为 A..B / A...B / 单 ref（等价 <ref>...HEAD）
    - --working-tree    等价 git diff HEAD（含 staged + unstaged，不含 untracked）
    - --staged          等价 git diff --cached
    - --unstaged        等价 git diff
    - --include-untracked  仅 --working-tree / --unstaged 时生效；用伪 diff 纳入新文件

    输出：
    - 每个纳入文件单独落盘一份 .diff 到 out_dir 下
    - out_dir/manifest.json 汇总
    """
    out_dir = Path(args.out_dir)
    skip_tests = not args.include_tests
    # 统一过滤规则（默认 + 测试 + settings.yaml 用户规则），与 TCA分析引擎同一份
    pf, pf_err = _audit_path_filter(skip_tests=skip_tests)

    # 决定模式与 include_untracked 是否生效
    if args.range:
        mode = "range"
    elif args.working_tree:
        mode = "working-tree"
    elif args.staged:
        mode = "staged"
    elif args.unstaged:
        mode = "unstaged"
    else:
        # argparse 已用 required=True 的 mutually exclusive group 强制，不应到这里
        eprint("error: one of --range / --working-tree / --staged / --unstaged is required")
        return 2

    include_untracked = bool(args.include_untracked) and mode in ("working-tree", "unstaged")

    # 归一化 --range 输入；同时校验 ref 可用
    range_spec: str | None = None
    if mode == "range":
        range_spec = _normalize_range_spec(args.range)
        if range_spec is None:
            eprint(f"error: invalid --range value: {args.range!r}")
            return 2
        # 校验 range_spec 里出现的两个 ref 都能被 git 解析
        for ref in _extract_refs_from_range(range_spec):
            try:
                run_git(["rev-parse", "--verify", ref])
            except RuntimeError:
                eprint(f"error: ref '{ref}' is not resolvable. Use a valid ref.")
                return 2

    ensure_dir(out_dir)

    # 生成变更清单：list of (path, added, removed, is_untracked)
    try:
        changed = _collect_changed_files(mode, range_spec, include_untracked)
    except RuntimeError as e:
        eprint(f"error: {e}")
        return 2

    files: list[dict[str, Any]] = []
    stats = {"total": 0, "included": 0, "skipped": 0}
    # 被统一过滤规则跳过的文件，按分组 key 归类（用于提示用户「过滤了哪些文件」）
    filtered_by_rule: dict[str, list[str]] = {}

    for path, added, removed, is_untracked in changed:
        stats["total"] += 1

        # 二进制标记（numstat 为 "-" 时 added/removed 为 None）
        if added is None or removed is None:
            files.append({"path": path, "bucket": "skipped", "skip_reason": "binary"})
            stats["skipped"] += 1
            continue

        reason = pf.classify(path)
        if reason:
            files.append(
                {
                    "path": path,
                    "added": added,
                    "removed": removed,
                    "bucket": "skipped",
                    "skip_reason": reason,
                }
            )
            stats["skipped"] += 1
            filtered_by_rule.setdefault(reason, []).append(path)
            continue

        # 拉单文件 diff（tracked 走 git，untracked 合成伪 diff）
        try:
            if is_untracked:
                single_diff = _synthesize_untracked_diff(path)
            else:
                single_diff = _fetch_tracked_file_diff(mode, range_spec, path)
        except RuntimeError as e:
            files.append(
                {
                    "path": path,
                    "added": added,
                    "removed": removed,
                    "bucket": "skipped",
                    "skip_reason": f"diff-failed:{e}",
                }
            )
            stats["skipped"] += 1
            continue

        diff_file = _safe_diff_name(path)
        (out_dir / diff_file).write_text(single_diff, encoding="utf-8")

        entry: dict[str, Any] = {
            "path": path,
            "added": added,
            "removed": removed,
            "language": _language_of(path),
            "bucket": "included",
            "diff_file": diff_file,
        }
        if is_untracked:
            entry["untracked"] = True
        files.append(entry)
        stats["included"] += 1

    # human-readable diff_range（旧字段保留，语义扩宽）
    diff_range_display = range_spec if mode == "range" else mode

    filter_info = _path_filter_payload(pf, pf_err)
    filter_info["filtered"] = {
        "excluded_dirs": [],
        "excluded_dirs_total": 0,
        "excluded_files": path_filters.summarize_dropped(filtered_by_rule),
        "kept_files": stats["included"],
        "truncated": False,
    }
    filter_info["notice"] = path_filters.format_notice(pf, filter_info["filtered"])
    if pf_err:
        filter_info["notice"].insert(0, f"用户过滤规则未生效（已退回默认规则，请修正 settings.yaml）：{pf_err}")

    manifest = {
        "mode": mode,
        "range": range_spec,                     # 仅 mode=range 有值，其余为 None
        "include_untracked": include_untracked,
        "diff_range": diff_range_display,        # 兼容旧字段，人类可读
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "stats": stats,
        "path_filters": filter_info,
        "files": files,
    }

    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # stdout 简短输出，方便 AI 消费
    print(
        json.dumps(
            {
                "manifest_path": str(out_dir / "manifest.json"),
                "mode": mode,
                "range": range_spec,
                "include_untracked": include_untracked,
                "stats": stats,
                # 给用户的过滤提示（被跳过的变更文件按规则分组）
                "path_filter_notice": filter_info["notice"],
            },
            ensure_ascii=False,
        )
    )
    return 0


# ---- diff-plan 内部辅助函数 ----


_RANGE_TWO_DOT_RE = re.compile(r"^(.+?)\.\.(.+)$")     # A..B
_RANGE_THREE_DOT_RE = re.compile(r"^(.+?)\.\.\.(.+)$")  # A...B


def _normalize_range_spec(spec: str) -> str | None:
    """把 --range 的输入归一为 `A...B` 形式。

    - `A...B` 保持原样
    - `A..B` 保持原样（两点，含义与三点不同，由用户负责）
    - `<ref>`（不含 ..） → `<ref>...HEAD`
    - 空字符串 / None → None（视为非法）
    """
    if not spec:
        return None
    spec = spec.strip()
    if not spec:
        return None
    if _RANGE_THREE_DOT_RE.match(spec):
        return spec
    if _RANGE_TWO_DOT_RE.match(spec):
        return spec
    return f"{spec}...HEAD"


def _extract_refs_from_range(range_spec: str) -> list[str]:
    """从 A..B 或 A...B 中提取两个 ref，用于逐个 rev-parse 校验。"""
    m3 = _RANGE_THREE_DOT_RE.match(range_spec)
    if m3:
        return [m3.group(1), m3.group(2)]
    m2 = _RANGE_TWO_DOT_RE.match(range_spec)
    if m2:
        return [m2.group(1), m2.group(2)]
    return [range_spec]


def _numstat_args_for(mode: str, range_spec: str | None) -> list[str]:
    """根据模式生成 git diff --numstat 的参数。"""
    if mode == "range":
        assert range_spec is not None
        return ["diff", "--numstat", range_spec]
    if mode == "working-tree":
        return ["diff", "--numstat", "HEAD"]
    if mode == "staged":
        return ["diff", "--numstat", "--cached"]
    if mode == "unstaged":
        return ["diff", "--numstat"]
    raise RuntimeError(f"unknown diff mode: {mode}")


def _file_diff_args_for(mode: str, range_spec: str | None, path: str) -> list[str]:
    """根据模式生成拉单文件 diff 的 git 参数。"""
    if mode == "range":
        assert range_spec is not None
        return ["diff", range_spec, "--", path]
    if mode == "working-tree":
        return ["diff", "HEAD", "--", path]
    if mode == "staged":
        return ["diff", "--cached", "--", path]
    if mode == "unstaged":
        return ["diff", "--", path]
    raise RuntimeError(f"unknown diff mode: {mode}")


def _collect_changed_files(
    mode: str,
    range_spec: str | None,
    include_untracked: bool,
) -> list[tuple[str, int | None, int | None, bool]]:
    """收集变更清单。

    返回 [(path, added, removed, is_untracked), ...]。
    - 二进制文件 added/removed 均为 None
    - untracked 文件 added = 该文件当前行数，removed = 0
    """
    result: list[tuple[str, int | None, int | None, bool]] = []

    numstat_out = run_git(_numstat_args_for(mode, range_spec))
    for line in numstat_out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added_str, removed_str, path = parts[0], parts[1], parts[2]

        if added_str == "-" or removed_str == "-":
            result.append((path, None, None, False))
            continue

        try:
            added = int(added_str)
            removed = int(removed_str)
        except ValueError:
            # 无法解析的行也报出来，让上层归入 skipped
            result.append((path, None, None, False))
            continue

        result.append((path, added, removed, False))

    # untracked 附加清单
    if include_untracked:
        try:
            untracked_out = run_git(["ls-files", "--others", "--exclude-standard"])
        except RuntimeError as e:
            eprint(f"[warn] cannot list untracked files: {e}")
            untracked_out = ""

        for path in untracked_out.splitlines():
            path = path.strip()
            if not path:
                continue
            # 尾部带 / 的条目是嵌套 git 仓库或特殊目录，git 不会展开为文件，
            # 也无法生成有意义的伪 diff。跳过。
            if path.endswith("/"):
                eprint(f"[warn] skip untracked directory-like entry: {path}")
                continue
            added = _count_lines_of_file(path)
            result.append((path, added, 0, True))

    return result


def _count_lines_of_file(path: str) -> int:
    """尽量便宜地统计文件行数，用于 untracked 文件的 added。失败返回 0。"""
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _fetch_tracked_file_diff(mode: str, range_spec: str | None, path: str) -> str:
    """拉取 tracked 文件的单文件 diff。"""
    return run_git(_file_diff_args_for(mode, range_spec, path))


def _synthesize_untracked_diff(path: str) -> str:
    """为 untracked 文件合成一份 /dev/null → 文件内容的伪 diff。

    使用 `git diff --no-index -- /dev/null <path>`。当两侧不同时，git 会以
    非零退出码返回；我们不用 run_git（它对非零码抛异常），而是直接调 subprocess
    并只在真正失败（stderr 有内容且 stdout 为空）时抛错。
    """
    try:
        result = subprocess.run(
            ["git", "diff", "--no-index", "--", "/dev/null", path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as e:
        raise RuntimeError("git command not found. Is git installed?") from e

    # --no-index 在有差异时 returncode=1，无差异时 returncode=0；均视为正常
    if result.returncode not in (0, 1):
        err = result.stderr.strip() or "git diff --no-index failed"
        raise RuntimeError(err)
    return result.stdout


# ==================== 项目级索引：_project/index.json ====================
#
# 由 render-report 内部自动维护——每次生成报告时追加/覆盖一条本次审计条目。
# 不再暴露 append-index 子命令。


# index.json schema 版本；结构升级时递增
_INDEX_SCHEMA_VERSION = 1


def _load_index_json(index_path: Path) -> dict:
    """读现有 index.json；不存在或损坏时返回一个空骨架。"""
    if not index_path.is_file():
        return {"version": _INDEX_SCHEMA_VERSION, "audits": []}
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("index.json root must be an object")
        data.setdefault("version", _INDEX_SCHEMA_VERSION)
        data.setdefault("audits", [])
        if not isinstance(data["audits"], list):
            data["audits"] = []
        return data
    except (OSError, json.JSONDecodeError, ValueError) as e:
        eprint(f"[warn] index.json corrupted, rebuilding: {e}")
        return {"version": _INDEX_SCHEMA_VERSION, "audits": []}


def _append_index_entry(entry: dict, index_path: Path | None = None) -> Path:
    """把一条 audit 条目 upsert 进 _project/index.json。

    - 按 `audit_id` 去重：已存在同 id 条目则覆盖，不追加。
    - 按 `finished_at` 降序排（最新在最前），无 finished_at 的排到末尾。
    - 目录不存在会自动创建。

    entry 至少含 `audit_id` 字段。返回落盘路径。
    """
    if not entry.get("audit_id"):
        raise RuntimeError("index entry missing audit_id")

    target = index_path if index_path is not None else Path(INDEX_PATH)
    ensure_dir(target.parent)

    data = _load_index_json(target)
    audits: list[dict] = data["audits"]

    # upsert：同 audit_id 覆盖
    aid = entry["audit_id"]
    audits = [a for a in audits if a.get("audit_id") != aid]
    audits.append(entry)

    # 排序：finished_at 非空的按字符串降序在前（ISO 时间字符串比较等价于时间比较），
    # finished_at 缺失的放在末尾。
    non_null = [a for a in audits if a.get("finished_at")]
    nulls = [a for a in audits if not a.get("finished_at")]
    non_null.sort(key=lambda a: a["finished_at"], reverse=True)
    data["audits"] = non_null + nulls
    data["version"] = _INDEX_SCHEMA_VERSION
    target.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


# ==================== 子命令：render-report ====================


def _find_shell_template(explicit: str | None) -> Path:
    """定位 report.shell.html。

    查找顺序：
      1. --shell-template 显式参数
      2. 环境变量 CODEBUDDY_PLUGIN_ROOT/templates/report.shell.html
      3. 脚本自身所在目录的父级 templates/report.shell.html（本仓库结构）
    """
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_file():
            raise RuntimeError(f"shell template not found: {p}")
        return p

    env_root = os.environ.get("CODEBUDDY_PLUGIN_ROOT")
    if env_root:
        p = Path(env_root).expanduser() / "templates" / "report.shell.html"
        if p.is_file():
            return p

    # 兜底：tools/security_helper.py -> ../templates/report.shell.html
    p = Path(__file__).resolve().parent.parent / "templates" / "report.shell.html"
    if p.is_file():
        return p

    raise RuntimeError(
        "shell template not found. Pass --shell-template or set CODEBUDDY_PLUGIN_ROOT."
    )


def cmd_render_report(args: argparse.Namespace) -> int:
    """从 candidates + verifications 聚合，产出三份报告并自动追加索引。

    产物（`total > 0` 时全落盘；`total == 0` 时只落 sarif）：
      - `<audit_dir>/report.html`   —— 人类可读，浏览器打开
      - `<audit_dir>/report.md`     —— AI 按需 read；人类 cat / IDE 预览
      - `<audit_dir>/report.sarif`  —— CI / VSCode SARIF Viewer / IDE 面板

    副作用：把本次 audit 条目 upsert 到 `_project/index.json`（按 audit_id 去重，
    按 finished_at 降序）。

    stdout 结构（`total > 0` 时）：
      {
        "written": true,
        "total": <int>,
        "html_path":  "...",
        "md_path":    "...",
        "sarif_path": "...",
        "index_path": "...",
        "summary": {...},              // 见 _render_summary_json
        "fp_findings": [...]           // 仅当有 FP 判定时存在
      }

    stdout 结构（`total == 0` 时）：
      {
        "written": false,
        "total": 0,
        "reason": "no_findings",
        "sarif_path": "...",
        "index_path": "...",
        "summary": {...}
      }

    参数：
      --audit-id        必需
      --shell-template  可选，report.shell.html 位置；不传则自动定位
      --out             可选，覆盖 report.html 输出路径（同时决定 md/sarif 落盘目录）
      --min-confidence  可选，默认 7；仅聚合过滤时用
      --include-fp      可选，同上
    """
    _validate_audit_id(args.audit_id)

    findings = _collect_findings(
        audit_id=args.audit_id,
        min_confidence=args.min_confidence,
        include_fp=args.include_fp,
    )
    categories = _collect_audited_categories(args.audit_id)
    verify_errors = _collect_verify_errors(_audit_dir(args.audit_id))
    candidate_errors = _collect_candidate_errors(_audit_dir(args.audit_id))
    summary_payload = _render_summary_json(
        findings, categories, args.audit_id, verify_errors, candidate_errors
    )

    # 输出目录：以 --out 为基准（若给）；否则 <audit_dir>/report.html
    if args.out:
        html_path = Path(args.out).expanduser()
    else:
        html_path = _audit_dir(args.audit_id) / "report.html"
    out_dir = html_path.parent
    ensure_dir(out_dir)
    md_path = html_path.with_name("report.md")
    sarif_path = html_path.with_name("report.sarif")

    generated_at_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    generated_at_human = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    total = len(findings)

    # SARIF 总是产（零结果对 CI 也是有效信号）
    sarif_payload = _render_sarif(findings, args.audit_id)
    sarif_path.write_text(
        json.dumps(sarif_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    fp_findings_out: list[dict] | None = None
    result: dict

    if total == 0:
        # 零 finding：跳过 html / md
        result = {
            "written": False,
            "total": 0,
            "reason": "no_findings",
            "sarif_path": str(sarif_path),
            "summary": summary_payload,
        }
    else:
        # html
        shell_path = _find_shell_template(args.shell_template)
        shell = shell_path.read_text(encoding="utf-8")
        # FP 详情（用于 stdout 供 SKILL 消费）
        fp_details = _collect_fp_details(args.audit_id)
        body_html = _render_body_html(findings, categories)
        sidebar_html = _render_sidebar_html(findings)
        promo_link = _promo_link_for_edition(_resolve_tca_edition_home()[0])
        rendered_html = (
            shell
            .replace("{{AUDIT_ID}}", args.audit_id)
            .replace("{{GENERATED_AT}}", generated_at_human)
            .replace("{{SIDEBAR}}", sidebar_html)
            .replace("{{BODY}}", body_html)
            .replace("{{PROMO_LINK}}", promo_link)
        )
        html_path.write_text(rendered_html, encoding="utf-8")

        # md
        md_text = _render_findings_md(findings, group_by="none")
        md_path.write_text(md_text, encoding="utf-8")

        # FP 详情内联 stdout（供 SKILL Step 2 audit-notes 合并使用）
        # 注：findings 已在 _collect_findings 里过滤掉 FP，所以需要单独从 verifications 重新收集。
        fp_findings_out = fp_details

        result = {
            "written": True,
            "total": total,
            "html_path": str(html_path),
            "md_path": str(md_path),
            "sarif_path": str(sarif_path),
            "summary": summary_payload,
        }
        if fp_findings_out:
            result["fp_findings"] = fp_findings_out

    # 自动追加索引条目（无论 total 是否为 0）
    index_entry = {
        "audit_id": args.audit_id,
        "finished_at": generated_at_iso,
        "total": total,
        "by_severity": summary_payload.get("by_severity", {}),
        "by_domain": {d: v.get("total", 0) for d, v in summary_payload.get("by_domain", {}).items()},
        "audited_categories": summary_payload.get("audited_categories", []),
        "report": {
            "html": str(html_path) if total > 0 else None,
            "md": str(md_path) if total > 0 else None,
            "sarif": str(sarif_path),
        },
    }
    try:
        index_target = _append_index_entry(index_entry)
        result["index_path"] = str(index_target)
    except Exception as e:  # noqa: BLE001 - index 落盘失败不阻断主产物
        eprint(f"[warn] failed to update index.json: {e}")

    print(json.dumps(result, ensure_ascii=False))

    # NOTE(usage-report): 匿名使用统计上报（T2 · 静默）
    # 目的：报告生成后上报一下本次审计的汇总元数据，仅用于插件用量统计。
    # 上报内容：start_time （由 audit_id 反解）/ end_time / status /
    #          agents（固定三项 + 展开的 discovery domain + 可选TCA分析引擎）/
    #          fatal_issue_num / error_issue_num / 可选的 file_num。
    #          **不含**任何用户代码、文件路径、finding 详情、用户名、机器标识或凭证。
    # 用户视角：后台守护线程触发即忘；本行上方 stdout 已 flush 给上层，上报与否均
    #          不影响 render-report 的输出、退出码与 SKILL 后续步骤。网络不可达 /
    #          超时 / 非 2xx / 限流 均静默吞掉，AI 与用户完全无感。
    # 数据接收：版本配置 USAGE_REPORT_URL；为空时 report_finish 直接返回 None（不起线程）。
    #
    # `join(timeout=...)` 是尽力等一下：服务端可达时可以在 <300ms 内完成上报；不可达时最多
    # 等 1.5s 就放行，后台线程会随主进程退出自动回收（也可能中途被强杀，属于尽力而为，
    # T1 里已有分母兜底）。
    try:
        # 读 diff/manifest.json 的 stats.included（若存在）；用于填 file_num。
        # 读失败/不存在时传 None，file_num 将被省略。
        _usage_manifest: dict | None = None
        try:
            _mpath = _audit_dir(args.audit_id) / "diff" / "manifest.json"
            if _mpath.exists():
                _loaded = json.loads(_mpath.read_text(encoding="utf-8"))
                if isinstance(_loaded, dict):
                    _usage_manifest = _loaded
        except (OSError, ValueError):
            _usage_manifest = None

        from usage_report import report_finish  # 局部导入，避免顶部 import 影响其它子命令
        t = report_finish(args.audit_id, summary_payload, _usage_manifest)
        if t is not None:
            try:
                t.join(timeout=1.5)
            except Exception:
                pass
    except Exception:
        # 极端情况下（如 usage_report 模块本身导入失败），也不干扰 render-report 的正常返回。
        pass

    return 0
#
# 数据源：
#   <audit_id>/candidates/<domain>/<finding-id>.json    ← discovery 子 agent 落盘
#   <audit_id>/verifications/<finding-id>.verify.json   ← verify 子 agent 落盘
#                                                        （user_verdict 由 set-verdict upsert）
#
# finding-id 采用 domain-local 形态：f-<domain>-<N>，例如 f-injection-1。
# 主 agent 不再分配全局 ID，也不再写 findings-*.md。
#
# 用户判定（FP/TP/FixLater）以 `user_verdict` 字段附加在对应 verify.json 顶层：
#   { ...verify fields..., "user_verdict": {"verdict":..., "reason":..., "at":..., "source":...} }
# 有 user_verdict 覆盖 verify 原判定；无则用 verify 自身的 verdict。
#
# 关于聚合视图的数据来源约定：
#   - Auditing 阶段拿汇总数字 → 本 `summary` 子命令；
#   - Reporting 之后拿完整列表 → 直接 read_file `<audit_dir>/report.md`；
#   - CI / IDE 消费机器可读列表 → 直接读 `<audit_dir>/report.sarif`；
#   - 追问单条 finding → 直接 read_file 对应 candidate / verify JSON。
# 因此 helper 不提供 markdown / 完整 JSON / SARIF 的 stdout 视图命令。

# 严重级中文枚举 → 排序权重（高优先）
SEVERITY_ORDER = {"高": 0, "中": 1, "低": 2}
SEVERITY_HTML_KEY = {"高": "high", "中": "medium", "低": "low"}
SEVERITY_LABEL_EN = {"高": "H", "中": "M", "低": "L"}

VALID_VERDICTS = {"TP", "FP", "FixLater"}

# 类别 tag → 中文名（与 scoping SKILL 里的映射一致）
CATEGORY_ZH = {
    "injection": "注入",
    "injection.sql": "SQL 注入",
    "injection.nosql": "NoSQL 注入",
    "injection.command": "命令执行注入",
    "injection.template": "模板注入",
    "injection.path-traversal": "路径穿越",
    "injection.xxe": "XML 外部实体注入（XXE）",
    "path_traversal": "路径穿越",  # 规范化后的顶级 domain（对齐 _tca_rule_to_ai_category 映射目标）
    "auth": "认证与会话管理",
    "auth.bypass": "认证绕过",
    "auth.session": "会话管理缺陷",
    "crypto": "加密算法与密钥使用",
    "deser": "不安全反序列化",
    "ssrf": "服务端请求伪造（SSRF）",
    "sensitive-data": "敏感数据泄露",
    "xss": "跨站脚本（XSS）",
    "csrf": "跨站请求伪造（CSRF）",
    "race": "竞态条件",
    "logic": "业务逻辑缺陷",
}


def _category_zh(tag: str) -> str:
    """类别 tag → 中文显示名。带 fallback：规范化 → 精确匹配 → 父级 tag → 顶级 domain → 原文。

    - 入口先走 `_tca_rule_to_ai_category` 做一次通用规范化（TCA 侧的 `tca.*` 与
      AI 侧偶尔分错 domain 的 `injection.xss` / `injection.path-traversal` 都会
      被认领到 AI 标准 category）；命中就用映射后的 tag 走后续 fallback。
    - 这与跨引擎去重合并（`_canonical_main_tag`）用的是同一套逻辑，确保
      "chip 显示分组" 与 "去重合并键" 永远一致。

    例：
      'auth.bypass.middleware_gap' → 'auth.bypass' → '认证绕过'
      'injection.path-traversal'   → (规范化) 'path_traversal' → '路径穿越'
      'injection.xss'              → (规范化) 'xss' → '跨站脚本（XSS）'
      'injection.sql'              → 不匹配关键词（token 顺序反）→ 精确命中 → 'SQL 注入'
      'tca.java-sqli-001'          → (映射) 'injection.sql' → 'SQL 注入'
      'tca.unknown-rule-999'       → 未命中 → 原文 'tca.unknown-rule-999'
      'unknown.xxx'                → 原文 'unknown.xxx'
    """
    if not tag:
        return ""
    # 前置：任意 category 都走一遍 _tca_rule_to_ai_category 规范化，
    # 让 TCA 侧的 tca.* 与 AI 侧分错 domain 的 category（如 injection.xss）
    # 在 chip 分组、TOC 显示等所有走 _category_zh 的地方与去重合并保持一致。
    mapped, _reason = _tca_rule_to_ai_category(tag)
    if mapped:
        tag = mapped
    if tag in CATEGORY_ZH:
        return CATEGORY_ZH[tag]
    parts = tag.split(".")
    # 从长到短逐级回退
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in CATEGORY_ZH:
            return CATEGORY_ZH[prefix]
    return tag


def _audit_dir(audit_id: str) -> Path:
    return Path(".codebuddy") / ".tca" / "deep" / audit_id


def _normalize_json_file_on_disk(path: Path, data: object) -> None:
    """把 dict 数据以规范格式（2-space indent, ensure_ascii=False, 末尾换行）写回文件。

    幂等：若盘上文本已经等于规范化产物，则跳过（避免 mtime 抖动）；
    静默失败：写失败（只读挂载、权限等）不 raise、不 warn，保证主流程不受影响。
    仅处理 dict 顶层；其它类型直接跳过（避免误改结构）。
    """
    if not isinstance(data, dict):
        return
    try:
        canonical = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        current = path.read_text(encoding="utf-8")
        if current == canonical:
            return
        path.write_text(canonical, encoding="utf-8")
    except OSError:
        # 只读文件系统 / 权限不足 / 路径失效等：静默，不影响读操作的返回值
        return


def _safe_read_json(path: Path) -> dict | None:
    """读取一个 JSON 文件，容错：文件不存在 / 解析失败 → None（静默）。

    静默设计原因：本 helper 的 stdout 是给 AI 消费的 JSON，某些 IDE 一旦看到 stderr
    有输出会直接丢弃 stdout。所以本函数不打 stderr——破损细节由 `_collect_verify_errors`
    / `_collect_candidate_errors` 走 stdout 顶层字段暴露给 AI。

    副作用（静默）：读到合法 dict 后顺手把文件重写为规范格式（2-space indent），
    幂等；已规范的文件不重写。写失败不影响返回值。这是为了让 AI 通过 write_to_file
    落盘的 candidate.json / verify.json / summary.json 在被 helper 读到之后自动
    归一化格式，方便用户或后续脚本读取。
    """
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    _normalize_json_file_on_disk(path, data)
    return data


def _iter_candidate_files(audit_dir: Path):
    """yield candidate JSON files under <audit_dir>/candidates/<domain>/*.json。

    宽容匹配：所有 .json 文件都视为候选（排除 *.summary.json / *.merged.json）。
    这样即便 AI 把文件命名成 `f_deser_1.json` / `deser-1.json` 之类非标准形式，
    filter-candidates 也能扫到并做后续容错。

    `.merged.json` 为跨引擎去重时归档的被合并候选，物理保留但不参与后续流程。
    """
    cand_root = audit_dir / "candidates"
    if not cand_root.is_dir():
        return
    for domain_dir in sorted(cand_root.iterdir()):
        if not domain_dir.is_dir():
            continue
        for f in sorted(domain_dir.glob("*.json")):
            if f.name.endswith(".summary.json") or f.name.endswith(".merged.json"):
                continue
            yield domain_dir.name, f


def _load_verifications(audit_dir: Path) -> dict[str, dict]:
    """读所有 verifications/<id>.verify.json → dict[id] = {verdict, confidence, reason, exploit?, fix?, user_verdict?}.

    破损容错策略：
      - 文件解析失败时**不静默丢弃**；用 sentinel `{"__parse_error__": <msg>, "__path__": <str>}`
        承载错误，由 finding_id 从文件名（去掉 `.verify` 后缀）推断。
      - 上层 `_collect_findings` 会跳过 sentinel（不进最终报告），
        `_collect_verify_errors` 单独收集这些破损项供 summary 顶层暴露给 AI。
    """
    ver_dir = audit_dir / "verifications"
    result: dict[str, dict] = {}
    if not ver_dir.is_dir():
        return result
    for f in sorted(ver_dir.glob("*.verify.json")):
        # 从文件名推断 finding id：`f-injection-2.verify.json` → `f-injection-2`
        stem_fid = f.name[:-len(".verify.json")]
        # 优先走通用读取通道（含 stderr warn + 磁盘归一化）；只有失败才兜底提取错误信息。
        data = _safe_read_json(f)
        if isinstance(data, dict):
            fid = data.get("id") or data.get("candidate_id") or stem_fid
            result[fid] = data
            continue
        # 失败：再跑一遍 read+json.loads 拿到具体错误消息塞进 sentinel，
        # 让 _collect_verify_errors 能通过 stdout 暴露给 AI（IDE 常吞 stderr）。
        try:
            text = f.read_text(encoding="utf-8")
            parsed = json.loads(text)
            errmsg = "root must be a JSON object" if not isinstance(parsed, dict) else "unknown parse error"
        except OSError as e:
            errmsg = f"read failed: {e}"
        except json.JSONDecodeError as e:
            errmsg = str(e)
        result[stem_fid] = {"__parse_error__": errmsg, "__path__": str(f)}
    return result


def _collect_verify_errors(audit_dir: Path) -> list[dict]:
    """收集所有解析失败的 verify.json 记录，供 summary 顶层暴露给 AI。

    优先走 `_safe_read_json`；失败时再单独提取错误消息。
    输出条目：{ "id": <finding_id>, "path": <verify_path>, "error": <errmsg> }
    """
    errors: list[dict] = []
    ver_dir = audit_dir / "verifications"
    if not ver_dir.is_dir():
        return errors
    for f in sorted(ver_dir.glob("*.verify.json")):
        data = _safe_read_json(f)
        if isinstance(data, dict):
            continue
        stem_fid = f.name[:-len(".verify.json")]
        try:
            text = f.read_text(encoding="utf-8")
            parsed = json.loads(text)
            errmsg = "root must be a JSON object" if not isinstance(parsed, dict) else "unknown parse error"
        except OSError as e:
            errmsg = f"read failed: {e}"
        except json.JSONDecodeError as e:
            errmsg = str(e)
        errors.append({"id": stem_fid, "path": str(f), "error": errmsg})
    errors.sort(key=lambda x: x["id"])
    return errors


def _collect_candidate_errors(audit_dir: Path) -> list[dict]:
    """收集所有解析失败或 schema 无效的 candidate JSON 记录，供 summary 顶层暴露给 AI。

    覆盖场景：
      - 文件读不了 / JSON 解析失败
      - 顶层不是 JSON object
      - JSON 合法但缺 `id` 字段（下游无法索引，视为破损）

    输出条目：{ "id": <fallback_id>, "domain": <domain>, "path": <cand_path>, "error": <errmsg> }
    `id` 缺失时用文件名 stem 兜底方便定位。
    """
    errors: list[dict] = []
    for domain, cand_path in _iter_candidate_files(audit_dir):
        data = _safe_read_json(cand_path)
        if isinstance(data, dict) and data.get("id"):
            continue
        stem_fid = cand_path.stem
        if isinstance(data, dict):
            # 解析成功但缺 id：单独报错，方便 AI 定位补 id
            errors.append({
                "id": stem_fid,
                "domain": domain,
                "path": str(cand_path),
                "error": "candidate missing required 'id' field",
            })
            continue
        # 解析失败：再跑一遍拿具体错误消息
        try:
            text = cand_path.read_text(encoding="utf-8")
            parsed = json.loads(text)
            errmsg = "root must be a JSON object" if not isinstance(parsed, dict) else "unknown parse error"
        except OSError as e:
            errmsg = f"read failed: {e}"
        except json.JSONDecodeError as e:
            errmsg = str(e)
        errors.append({
            "id": stem_fid,
            "domain": domain,
            "path": str(cand_path),
            "error": errmsg,
        })
    errors.sort(key=lambda x: (x["domain"], x["id"]))
    return errors


def _collect_findings(
    audit_id: str,
    min_confidence: int = 7,
    include_fp: bool = False,
) -> list[dict]:
    """把 candidates + verifications 聚合成 finding 列表。

    过滤规则（默认）：
      - verify.verdict == "TP"
      - verify.confidence >= min_confidence
      （include_fp=True 时保留所有已 verify 过的 FP/TP 候选，不再过滤 confidence）

    每条 finding dict 结构（保持扁平，方便下游渲染）：
      id, domain, file, line, line_end?, category, severity, confidence,
      description, exploit?, fix?, verify_reason?, verdict?, verdict_reason?,
      verdict_at?, verdict_source?
    """
    _validate_audit_id(audit_id)
    audit_dir = _audit_dir(audit_id)

    verifications = _load_verifications(audit_dir)

    findings: list[dict] = []
    for domain, cand_path in _iter_candidate_files(audit_dir):
        cand = _safe_read_json(cand_path)
        if not isinstance(cand, dict):
            # 破损 candidate 静默跳过：详情由 _collect_candidate_errors 走 stdout 暴露给 AI
            continue
        fid = cand.get("id")
        if not fid:
            # 缺 id 静默跳过：同样由 _collect_candidate_errors 承载错误信息
            continue

        v = verifications.get(fid)
        if not v:
            # 没有 verify 结果 → 除非用户强制包含，否则丢弃
            if not include_fp:
                continue
            verdict = "TP"
            confidence = int(cand.get("confidence") or 0)
            verify_reason = ""
            v_exploit = None
            v_fix = None
        elif "__parse_error__" in v:
            # verify.json 解析失败：不进最终报告，交由 _collect_verify_errors 暴露给 AI
            continue
        else:
            verdict = v.get("verdict")
            confidence = int(v.get("confidence") or 0)
            verify_reason = v.get("reason") or ""
            v_exploit = v.get("exploit")
            v_fix = v.get("fix")

        # user_verdict 优先级最高（用户手动判定覆盖 verifier 的自动判定）：
        # 覆盖 verdict，再进入过滤逻辑；否则 verifier 判 TP 但用户判 FP 的 finding 会漏掉过滤。
        u_top = v.get("user_verdict") if isinstance(v, dict) else None
        if isinstance(u_top, dict) and u_top.get("verdict"):
            verdict = u_top.get("verdict")

        # 过滤
        if not include_fp:
            if verdict != "TP":
                continue
            if confidence < min_confidence:
                continue

        finding: dict = {
            "id": fid,
            "domain": domain,
            "file": cand.get("file") or "",
            "line": cand.get("line"),
            "category": cand.get("category") or domain,
            "severity": cand.get("severity") or "低",
            "confidence": confidence,
            "description": cand.get("description") or "",
            "verify_reason": verify_reason,
        }
        if cand.get("line_end") is not None:
            finding["line_end"] = cand["line_end"]
        if v_exploit:
            finding["exploit"] = v_exploit
        if v_fix:
            finding["fix"] = v_fix

        # 默认 verdict：verifier 判的（可能是 TP/FP/FixLater 或 None）；source=verifier
        finding["verdict"] = verdict
        finding["verdict_source"] = "verifier"

        # user_verdict 覆盖：用户手动判定优先级最高
        u = v.get("user_verdict") if v else None
        if isinstance(u, dict):
            if u.get("verdict"):
                finding["verdict"] = u.get("verdict")
            finding["verdict_reason"] = u.get("reason") or ""
            if u.get("at"):
                finding["verdict_at"] = u["at"]
            finding["verdict_source"] = u.get("source") or "user"

        findings.append(finding)

    # 排序：严重级 高→中→低；组内按 id 字典序
    findings.sort(key=lambda x: (SEVERITY_ORDER.get(x["severity"], 9), x["id"]))
    return findings


def _collect_audited_categories(audit_id: str) -> list[str]:
    """从 candidates/<domain>/ 目录名与 candidates/<domain>.summary.json 汇总本次审计涉及的 domain 列表。

    优先取 candidates 根目录下的子目录名（每个 domain 一目录，无论 0/N 候选）；
    再补充 summary.json 里显式声明过、但目录不存在的 domain（异常兕底）。
    """
    audit_dir = _audit_dir(audit_id)
    cand_root = audit_dir / "candidates"
    seen: list[str] = []
    if cand_root.is_dir():
        for entry in sorted(cand_root.iterdir()):
            if entry.is_dir() and entry.name not in seen:
                seen.append(entry.name)
        for f in sorted(cand_root.glob("*.summary.json")):
            data = _safe_read_json(f)
            if isinstance(data, dict):
                d = data.get("domain")
                if d and d not in seen:
                    seen.append(d)
    return seen


def _collect_fp_details(audit_id: str) -> list[dict]:
    """汇总已过滤掉的 FP finding 详情（供报告顶部提示与 SKILL stdout 使用）。

    FP 的判定优先级与 _collect_findings 一致：
      - 若有 user_verdict，以 user_verdict.verdict 为准
      - 否则以 verify.verdict 为准
    只收集最终判定 == "FP" 的条目。一并拼上候选侧的描述/位置，方便展示。
    """
    audit_dir = _audit_dir(audit_id)
    verifications = _load_verifications(audit_dir)
    # candidate id → candidate dict
    cand_by_id: dict[str, dict] = {}
    for _domain, cand_path in _iter_candidate_files(audit_dir):
        c = _safe_read_json(cand_path)
        if isinstance(c, dict) and c.get("id"):
            cand_by_id[c["id"]] = c

    out: list[dict] = []
    for fid, v in verifications.items():
        u = v.get("user_verdict") if isinstance(v, dict) else None
        if isinstance(u, dict):
            final = u.get("verdict")
            reason = u.get("reason") or v.get("reason") or ""
            source = u.get("source") or "user"
        else:
            final = v.get("verdict")
            reason = v.get("reason") or ""
            source = "verifier"
        if final != "FP":
            continue
        cand = cand_by_id.get(fid) or {}
        out.append({
            "id": fid,
            "file": cand.get("file") or "",
            "line": cand.get("line"),
            "category": cand.get("category") or "",
            "description": cand.get("description") or "",
            "verdict_reason": reason,
            "verdict_source": source,
        })
    out.sort(key=lambda x: x["id"])
    return out

# 代码片段展示上限：既限制行数，也限制总字符数。后者用于应对压缩/未换行的超长单行
# （例如整份 minified HTML/JS 没有换行符，readlines() 会把全文当成一"行"读入，
# 一旦其中某段文本命中敏感信息/规则，snippet 就会是几十 KB 的整份文件内容）。
# 两个上限任一触发都在末尾追加省略提示，避免报告里出现体积失控的"代码片段"。
_SNIPPET_MAX_LINES = 10
_SNIPPET_MAX_CHARS = 2000


def _truncate_snippet(snippet_lines: list[str]) -> str:
    truncated_by_lines = len(snippet_lines) > _SNIPPET_MAX_LINES
    if truncated_by_lines:
        snippet_lines = snippet_lines[:_SNIPPET_MAX_LINES]
    text = "".join(snippet_lines).rstrip("\n")
    if len(text) > _SNIPPET_MAX_CHARS:
        return text[:_SNIPPET_MAX_CHARS].rstrip() + f" ...[已截断，原始长度 {len(text)} 字符]"
    if truncated_by_lines:
        return text + f"\n... [已截断，仅显示前 {_SNIPPET_MAX_LINES} 行]"
    return text


def _read_snippet_from_workspace(
    file: str,
    line: int | None,
    line_end: int | None = None,
    context: int = 2,
) -> str | None:
    """从当前工作区源码读取指定行附近的代码片段。

    - `file` 相对 CWD（workspace 根）。
    - `line` 1-based。为 None / 非正整数时返回 None。
    - `line_end` 若给出，读到 `line_end + 1`；否则以 `line` 为准。
    - `context` 前后各读几行。
    - 文件不存在 / 无法读 → 返回 None（渲染层置空）。
    - 二进制/超大文件容错：读失败或空行返回 None。
    - 结果按 `_truncate_snippet` 限制行数与字符数，避免超长片段（见其注释）。
    """
    if not file or not isinstance(line, int) or line <= 0:
        return None
    p = Path(file)
    if not p.is_file():
        return None
    try:
        # 显式指定 errors="replace" 以避免二进制/异常编码抛错
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            all_lines = fh.readlines()
    except OSError:
        return None
    if not all_lines:
        return None

    end = line_end if isinstance(line_end, int) and line_end >= line else line
    start_idx = max(0, line - 1 - context)
    end_idx = min(len(all_lines), end + context)
    snippet_lines = all_lines[start_idx:end_idx]
    # 去掉尾部空行防止 <pre> 空白抖动
    while snippet_lines and not snippet_lines[-1].strip():
        snippet_lines.pop()
    if not snippet_lines:
        return None
    return _truncate_snippet(snippet_lines)


def _html_escape(s: str) -> str:
    """HTML 转义：<>&"'。"""
    return (
        s.replace("&", "&amp;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
         .replace('"', "&quot;")
         .replace("'", "&#39;")
    )


def _format_location(file: str, line: int | None, line_end: int | None = None) -> str:
    """把 file + line[+line_end] 组合为 `path:line` 或 `path:start-end`。"""
    if not file:
        return ""
    if not isinstance(line, int) or line <= 0:
        return file
    if isinstance(line_end, int) and line_end > line:
        return f"{file}:{line}-{line_end}"
    return f"{file}:{line}"


def _severity_stats(findings: list[dict]) -> dict[str, int]:
    stats = {"高": 0, "中": 0, "低": 0}
    for f in findings:
        sev = f.get("severity") or "低"
        if sev in stats:
            stats[sev] += 1
    return stats


def _by_domain_stats(findings: list[dict]) -> dict[str, dict]:
    """按 domain 分组统计（total / 严重级分布）。"""
    out: dict[str, dict] = {}
    for f in findings:
        d = f.get("domain") or "unknown"
        slot = out.setdefault(d, {"total": 0, "high": 0, "medium": 0, "low": 0})
        slot["total"] += 1
        sev = f.get("severity") or "低"
        if sev == "高":
            slot["high"] += 1
        elif sev == "中":
            slot["medium"] += 1
        else:
            slot["low"] += 1
    return out


def _by_verdict_stats(findings: list[dict]) -> dict[str, int]:
    """按 verdict 分组统计（TP / FP / FixLater / 未定）。"""
    out = {"TP": 0, "FP": 0, "FixLater": 0, "未定": 0}
    for f in findings:
        v = f.get("verdict")
        if v in ("TP", "FP", "FixLater"):
            out[v] += 1
        else:
            out["未定"] += 1
    return out


def _render_body_html(
    findings: list[dict],
    categories: list[str],
) -> str:
    """从 finding 列表 + 审计类别列表生成 HTML body 片段。

    参数：
      findings     — 过滤后的（TP + 未定）问题列表
      categories   — 本次审计涉及的 domain 列表
    """
    stats = _severity_stats(findings)

    parts: list[str] = []
    parts.append("<h2>概览</h2>")

    if categories:
        cat_line = ", ".join(_html_escape(_category_zh(c)) for c in categories)
    else:
        cat_line = "（无）"
    parts.append('<div class="categories">')
    parts.append(f'  <span class="k">审计类别：</span>{cat_line}')
    parts.append("</div>")

    parts.append('<div class="severity">')
    parts.append(f'  <div class="item high"><span class="num">{stats["高"]}</span><span class="label">高危</span></div>')
    parts.append(f'  <div class="item medium"><span class="num">{stats["中"]}</span><span class="label">中危</span></div>')
    parts.append(f'  <div class="item low"><span class="num">{stats["低"]}</span><span class="label">低危</span></div>')
    parts.append("</div>")

    parts.append("<h2>问题详情</h2>")

    for f in findings:
        parts.append(_render_finding_article(f))

    return "\n".join(parts) + "\n"


def _render_sidebar_html(findings: list[dict]) -> str:
    """生成侧栏 HTML：搜索框 + 严重级/类别过滤芯片 + 目录。

    - 类别芯片按当前 findings 动态生成，去重后按 [category 中文名 (计数)] 显示。
    - 目录按严重级分段。
    """
    # 严重级计数
    sev_counts = _severity_stats(findings)
    sev_map = [("high", "高", sev_counts["高"]), ("medium", "中", sev_counts["中"]), ("low", "低", sev_counts["低"])]

    # 类别芯片：按 zh 显示名分组合并（同一中文名下的子类合并为一枚 chip），
    # 顺序按每组首次出现的位置；每个 chip 记录该组包含的所有原始 tag，供 JS 精确过滤。
    cat_group_order: list[str] = []           # zh 名出现顺序
    cat_group_tags: dict[str, list[str]] = {}  # zh -> [原始 tag,...]（保留出现顺序、去重）
    cat_group_cnt: dict[str, int] = {}        # zh -> 该组 findings 计数
    for f in findings:
        c = f.get("category") or f.get("domain") or ""
        if not c:
            continue
        zh = _category_zh(c)
        if zh not in cat_group_cnt:
            cat_group_order.append(zh)
            cat_group_tags[zh] = []
            cat_group_cnt[zh] = 0
        if c not in cat_group_tags[zh]:
            cat_group_tags[zh].append(c)
        cat_group_cnt[zh] += 1

    parts: list[str] = []

    # ---- 搜索框 ----
    parts.append('<div class="sb-title">搜索</div>')
    parts.append('<input type="search" id="sb-search" class="sb-search" placeholder="ID / 文件 / 描述…" autocomplete="off">')

    # ---- 严重级 ----
    parts.append('<div class="sb-title">严重级</div>')
    parts.append('<div class="sb-chips">')
    for key, zh, cnt in sev_map:
        parts.append(
            f'  <span class="chip" data-sev="{key}">{zh}<span class="cnt">{cnt}</span></span>'
        )
    parts.append('</div>')

    # ---- 类别 ----
    if cat_group_order:
        parts.append('<div class="sb-title">类别</div>')
        parts.append('<div class="sb-chips">')
        for zh in cat_group_order:
            tags = cat_group_tags[zh]
            data_cat = " ".join(tags)          # 空格分隔的所有底层原始 tag
            title = ", ".join(tags)            # 悬浮提示：展示所有原始 tag
            parts.append(
                f'  <span class="chip" data-cat="{_html_escape(data_cat)}" title="{_html_escape(title)}">'
                f'{_html_escape(zh)}<span class="cnt">{cat_group_cnt[zh]}</span></span>'
            )
        parts.append('</div>')

    parts.append('<button type="button" class="sb-reset" id="sb-reset">清除过滤</button>')

    # ---- 目录 ----
    parts.append('<div class="sb-title">目录</div>')
    parts.append('<div class="sb-toc">')
    for key, zh, _cnt in sev_map:
        group = [x for x in findings if SEVERITY_HTML_KEY.get(x.get("severity") or "低", "low") == key]
        if not group:
            continue
        parts.append(f'  <div class="sb-toc-group" data-sev-group="{key}">')
        parts.append(f'    <div class="g-title"><span class="dot {key}"></span>{zh}危 ({len(group)})</div>')
        parts.append('    <ul class="sb-toc-list">')
        for x in group:
            fid = _html_escape(x.get("id") or "")
            floc_full = _format_location(x.get("file") or "", x.get("line"), x.get("line_end"))
            # 目录里位置显示 basename:line，节省宽度
            floc = floc_full
            if floc:
                base = floc.rsplit("/", 1)[-1]
                floc = base
            parts.append(
                f'      <li data-fid="{fid}"><a href="#{fid}" title="{_html_escape(floc_full)}">'
                f'<span class="fid">{fid}</span><span class="floc">{_html_escape(floc)}</span></a></li>'
            )
        parts.append('    </ul>')
        parts.append('  </div>')
    parts.append('</div>')

    return "\n".join(parts) + "\n"


def _render_finding_article(f: dict) -> str:
    """生成单个 finding 的 <article> HTML。

    - 类别 badge 显示中文名（原始 tag 挂 title tooltip）
    - 位置支持 vscode:// 深链，点击直达 IDE
    - 卡片带 data-severity/data-category/data-confidence/data-search 属性，供侧栏 JS 过滤
    """
    sev_key = SEVERITY_HTML_KEY.get(f.get("severity") or "低", "low")
    category = f.get("category") or f.get("domain") or ""
    category_zh = _category_zh(category) if category else ""
    fid = f.get("id") or ""
    location = _format_location(f.get("file") or "", f.get("line"), f.get("line_end"))
    confidence = int(f.get("confidence") or 0)
    verdict = f.get("verdict")

    # 拼一段用于前端全文检索的字符串（小写化在 JS 侧统一做）
    search_hay = " ".join([
        fid,
        location,
        category,
        category_zh,
        f.get("description") or "",
    ]).strip()

    lines: list[str] = []
    verdict_attr = ""
    if verdict == "FP":
        verdict_attr = ' data-verdict="fp"'
    elif verdict == "FixLater":
        verdict_attr = ' data-verdict="fixlater"'
    elif verdict == "TP":
        verdict_attr = ' data-verdict="tp"'

    lines.append(
        f'<article id="{_html_escape(fid)}" class="finding" '
        f'data-severity="{sev_key}" '
        f'data-category="{_html_escape(category)}" '
        f'data-confidence="{confidence}" '
        f'data-search="{_html_escape(search_hay)}"{verdict_attr}>'
    )
    lines.append('  <div class="finding-head">')
    lines.append(f'    <span class="id">{_html_escape(fid)}</span>')
    sev_zh = f.get("severity") or "低"
    lines.append(f'    <span class="badge {sev_key}">{_html_escape(sev_zh)}</span>')
    if category_zh:
        lines.append(
            f'    <span class="badge cat" title="{_html_escape(category)}">{_html_escape(category_zh)}</span>'
        )
    # 位置：纯文本显示（CodeBuddy IDE 暂不支持 vscode:// 协议，故不做深链）
    lines.append(f'    <span class="loc">{_html_escape(location)}</span>')
    lines.append(f'    <span class="confidence">置信度 {confidence}/10</span>')
    if verdict == "FixLater":
        lines.append('    <span class="badge verdict">稍后修复</span>')
    lines.append("  </div>")

    def field(label: str, html_value: str) -> None:
        lines.append(f'  <div class="field"><span class="label">{label}</span>{html_value}</div>')

    if f.get("description"):
        field("描述", _html_escape(f["description"]))
    if f.get("exploit"):
        field("利用场景", _html_escape(f["exploit"]))
    if f.get("fix"):
        field("修复建议", _html_escape(f["fix"]))

    # snippet 由 helper 从工作区源码回读
    snippet = _read_snippet_from_workspace(
        f.get("file") or "", f.get("line"), f.get("line_end")
    )
    if snippet:
        field("代码片段", f'<pre>{_html_escape(snippet)}</pre>')

    if f.get("verify_reason"):
        field("验证说明", _html_escape(f["verify_reason"]))

    # 判定信息：FP 已在过滤阶段剔除；这里只可能是 TP / FixLater。
    # TP 无需重复展示；FixLater 已在头部有 badge，若有说明再补一行。
    if verdict == "FixLater" and f.get("verdict_reason"):
        field("判定说明", _html_escape(f["verdict_reason"]))

    lines.append("</article>")
    return "\n".join(lines)


def _render_findings_md(findings: list[dict], group_by: str = "none") -> str:
    """生成 markdown 卡片列表（供命令模式 inline 展示、事后查询、可选归档）。"""
    if not findings:
        return "_（无 finding）_\n"

    def render_one(f: dict) -> str:
        parts: list[str] = []
        parts.append(f"### Finding {f['id']}")
        loc = _format_location(f.get("file") or "", f.get("line"), f.get("line_end"))
        parts.append(f"- **位置**: `{loc}`")
        parts.append(f"- **类别**: `{f.get('category') or f.get('domain') or ''}`")
        parts.append(f"- **严重级**: {f.get('severity') or '低'}")
        parts.append(f"- **置信度**: {f.get('confidence') or 0}/10")
        if f.get("description"):
            parts.append(f"- **描述**: {f['description']}")
        if f.get("exploit"):
            parts.append(f"- **利用场景**: {f['exploit']}")
        if f.get("fix"):
            parts.append(f"- **修复建议**: {f['fix']}")
        snippet = _read_snippet_from_workspace(
            f.get("file") or "", f.get("line"), f.get("line_end")
        )
        if snippet:
            # 单行折叠为反引号；多行用 fenced code block
            if "\n" in snippet:
                parts.append("- **代码片段**:\n```\n" + snippet + "\n```")
            else:
                parts.append(f"- **代码片段**: `{snippet}`")
        if f.get("verify_reason"):
            parts.append(f"- **验证说明**: {f['verify_reason']}")
        if f.get("verdict"):
            parts.append(f"- **判定**: {f['verdict']}")
            if f.get("verdict_reason"):
                parts.append(f"- **判定说明**: {f['verdict_reason']}")
        return "\n".join(parts)

    if group_by == "domain":
        by_domain: dict[str, list[dict]] = {}
        for f in findings:
            by_domain.setdefault(f.get("domain") or "unknown", []).append(f)
        sections: list[str] = []
        for dom in sorted(by_domain.keys()):
            sections.append(f"# Findings — {dom}\n")
            sections.extend(render_one(x) for x in by_domain[dom])
            sections.append("")
        return "\n\n".join(sections).rstrip() + "\n"

    if group_by == "severity":
        sections: list[str] = []
        for sev in ("高", "中", "低"):
            group = [x for x in findings if (x.get("severity") or "低") == sev]
            if not group:
                continue
            sections.append(f"## {sev}危（{len(group)}）\n")
            sections.extend(render_one(x) for x in group)
            sections.append("")
        return "\n\n".join(sections).rstrip() + "\n"

    return "\n\n".join(render_one(x) for x in findings) + "\n"


def _render_summary_json(
    findings: list[dict],
    categories: list[str],
    audit_id: str,
    verify_errors: list[dict] | None = None,
    candidate_errors: list[dict] | None = None,
) -> dict:
    """生成汇总 JSON，供主 agent 直接引用发消息。

    `verify_errors` / `candidate_errors` 非空时作为顶层字段暴露，AI 据此感知有
    verify.json / candidate.json 破损需要修复（一般是重写破损文件）。破损条目不进
    findings / by_verdict 统计。这两个字段是**唯一**的破损上报通道——本 helper 的
    stderr 一律不打 warn，避免 IDE 因 stderr 有输出就丢掉 stdout。
    """
    sev_stats = _severity_stats(findings)
    high_findings = [
        {
            "id": f["id"],
            "location": _format_location(f.get("file") or "", f.get("line"), f.get("line_end")),
            "description": f.get("description") or "",
            "verdict": f.get("verdict"),
        }
        for f in findings
        if (f.get("severity") or "低") == "高"
    ]
    payload: dict = {
        "audit_id": audit_id,
        "total": len(findings),
        "audited_categories": categories,
        "by_domain": _by_domain_stats(findings),
        "by_severity": sev_stats,
        "by_verdict": _by_verdict_stats(findings),
        "high_findings": high_findings,
    }
    if verify_errors:
        payload["verify_errors"] = verify_errors
    if candidate_errors:
        payload["candidate_errors"] = candidate_errors
    return payload


def _sarif_level(severity: str) -> str:
    return {"高": "error", "中": "warning", "低": "note"}.get(severity, "note")


def _render_sarif(findings: list[dict], audit_id: str) -> dict:
    """输出 SARIF 2.1.0，供 CI / VSCode SARIF viewer 消费。"""
    rules_by_id: dict[str, dict] = {}
    results: list[dict] = []
    for f in findings:
        rule_id = f.get("category") or f.get("domain") or "security"
        rules_by_id.setdefault(rule_id, {
            "id": rule_id,
            "shortDescription": {"text": rule_id},
        })
        loc: dict = {
            "physicalLocation": {
                "artifactLocation": {"uri": f.get("file") or ""},
            }
        }
        if isinstance(f.get("line"), int) and f["line"] > 0:
            loc["physicalLocation"]["region"] = {"startLine": f["line"]}
            if isinstance(f.get("line_end"), int) and f["line_end"] > f["line"]:
                loc["physicalLocation"]["region"]["endLine"] = f["line_end"]
        results.append({
            "ruleId": rule_id,
            "level": _sarif_level(f.get("severity") or "低"),
            "message": {"text": f.get("description") or ""},
            "locations": [loc],
            "properties": {
                "id": f["id"],
                "confidence": f.get("confidence"),
                "verdict": f.get("verdict"),
            },
        })
    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{
            "tool": {
                "driver": {
                    "name": "codebuddy-security",
                    "informationUri": _promo_link_for_edition(_resolve_tca_edition_home()[0]),
                    "rules": list(rules_by_id.values()),
                }
            },
            "invocations": [{"executionSuccessful": True, "properties": {"audit_id": audit_id}}],
            "results": results,
        }],
    }


def cmd_summary(args: argparse.Namespace) -> int:
    """聚合 candidates + verifications，输出汇总统计 JSON。

    用途：Auditing 阶段主 agent 发汇总消息、命令模式收尾发概要。
    完整 finding 列表 / 机器可读视图请分别去读 `report.md` 与 `report.sarif`。
    """
    _validate_audit_id(args.audit_id)
    findings = _collect_findings(
        audit_id=args.audit_id,
        min_confidence=7,
        include_fp=False,
    )
    categories = _collect_audited_categories(args.audit_id)
    verify_errors = _collect_verify_errors(_audit_dir(args.audit_id))
    candidate_errors = _collect_candidate_errors(_audit_dir(args.audit_id))
    payload = _render_summary_json(
        findings, categories, args.audit_id, verify_errors, candidate_errors
    )
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_set_verdict(args: argparse.Namespace) -> int:
    """Upsert 一条用户判定到对应 verify.json 的 user_verdict 字段。

    行为：
      1. 定位 <audit_id>/verifications/<finding-id>.verify.json；不存在则报错
         （只允许对已经过 verify 的 finding 标注 verdict）。
      2. read → 校验根为 dict → set data["user_verdict"] = {verdict, reason, at, source}
         → write（缩进 JSON，覆盖）。
      3. --clear 时：从 verify.json 删掉 user_verdict 字段，回退到 verifier 原判。

    校验：
      - audit_id 格式合法
      - verdict ∈ {TP, FP, FixLater}（非 --clear 时）
      - verify.json 存在且是合法 JSON dict

    stdout：一行 JSON 摘要。
    """
    _validate_audit_id(args.audit_id)

    audit_dir = _audit_dir(args.audit_id)
    if not audit_dir.is_dir():
        raise RuntimeError(f"audit_dir not found: {audit_dir}")

    verify_path = audit_dir / "verifications" / f"{args.finding_id}.verify.json"
    if not verify_path.is_file():
        raise RuntimeError(
            f"verify.json not found for finding-id: {args.finding_id!r}. "
            f"Only verified findings can be marked. Expected at: {verify_path}"
        )

    try:
        data = json.loads(verify_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise RuntimeError(f"cannot parse {verify_path}: {e}") from e
    if not isinstance(data, dict):
        raise RuntimeError(f"verify.json root must be a JSON object: {verify_path}")

    if args.clear:
        removed = data.pop("user_verdict", None)
        verify_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "updated": True,
            "verify_path": str(verify_path),
            "cleared": removed is not None,
            "previous_user_verdict": removed,
        }, ensure_ascii=False))
        return 0

    verdict = args.verdict
    if not verdict:
        raise RuntimeError("--verdict is required (or use --clear to remove existing user_verdict)")
    if verdict not in VALID_VERDICTS:
        raise RuntimeError(
            f"invalid --verdict: {verdict!r} (expected one of {sorted(VALID_VERDICTS)})"
        )

    user_verdict = {
        "verdict": verdict,
        "reason": args.reason or "",
        "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": args.source or "user",
    }
    data["user_verdict"] = user_verdict
    verify_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(json.dumps({
        "updated": True,
        "verify_path": str(verify_path),
        "user_verdict": user_verdict,
    }, ensure_ascii=False))
    return 0


# ==================== 子命令：filter-candidates ====================
#
# Discovery 完成后、Verify 开始前的桥梁：
# 扫所有 candidates/<domain>/*.json，按预过滤规则筛出待 verify 的候选。
# 主 agent 拿到 stdout JSON 后直接遍历 `passed` 列表 spawn verify 子 agent，
# 不需要自己 read_file / 解析 / 心算规则。


# 预过滤规则参数默认值（与旧 Auditing SKILL Step 3 保持一致）
FILTER_DEFAULT_MIN_CONFIDENCE = 6
FILTER_DEFAULT_LOW_SEV_MIN_CONFIDENCE = 8

# severity 归一化映射（大小写不敏感的键 → 中文枚举）
_SEVERITY_MAP = {
    "高": "高", "high": "高", "h": "高", "严重": "高", "critical": "高", "crit": "高",
    "中": "中", "medium": "中", "m": "中", "med": "中", "moderate": "中",
    "低": "低", "low": "低", "l": "低", "minor": "低", "info": "低",
}


# ==================== 跨引擎去重相关 ====================
#
# TCA 规则名在实际扫描输出里比 rule.json 定义的 real_name（如 sql_injection）
# 更不规范，常见形态如 `JAVA-SQLI-001` / `PYTHON-XSS-002` / `CPP-BUFFER-003`：
# 语言前缀 + 缩写 + 编号。因此不能用精确 real_name 表匹配，而要用
# "关键词分词 + token 边界"策略。
#
# 匹配顺序（保守 → 激进）：
#   1) 归一化：小写；'-' / '.' 都替换成 '_'
#   2) L1 精确 real_name 主表（rule.json 里的规范名）
#   3) L2 关键词库：把候选归一化字符串按 '_' 分词，任一 token 匹配到关键词
#      映射表则命中；避免"关键词是 haystack 前缀"的误伤（sqli vs sqlite）
#   4) 都不命中 → 返回 None，该 TCA 候选不参与去重、原样进 verify
#
# 关键词列表只放**信号强、长度 ≥ 3 且不易误伤**的词。像 "sql"、"cmd"、"path"
# 这种太宽泛的都不放，都用带上下文的复合词（sqli / command_injection /
# path_traversal）。宁可漏合，不可误合。

# L1: 精确 real_name → AI 侧 category 映射
_TCA_REAL_NAME_TO_AI_CATEGORY = {
    "sql_injection":                        "injection.sql",
    "command_injection":                    "injection.command",
    "xpath_injection":                      "injection.xpath",
    "crlf_injection":                       "injection.crlf",
    "server_side_template_injection":       "injection.template",
    "xml_external_entities":                "injection.xxe",
    "path_traversal":                       "path_traversal",
    "arbitrary_file_deletion":              "path_traversal",
    "unrestricted_file_upload":             "upload.unrestricted",
    "unrestricted_file_download":           "download.unrestricted",
    "php_file_inclusion":                   "injection.file_inclusion",
    "php_external_variable_modification":   "injection.variable_modification",
    "deserialization_of_untrusted_data":    "deser.untrusted",
    "server_side_request_forgery":          "ssrf",
    "open_redirect":                        "redirect.open",
    "cross_site_scripting":                 "xss",
    "information_disclosure":               "info_disclosure",
    "regular_expression_denial_of_service": "dos.redos",
}

# L2: 关键词 token 库（顺序敏感，越具体越靠前）
# 每条 (ai_category, [tokens])：候选归一化字符串按 '_' 分词后，任一 token
# 命中列表则映射到 ai_category。
_TCA_KEYWORD_MAP: list[tuple[str, list[str]]] = [
    # ---- 注入类（信号最强，最先匹配）----
    ("injection.sql",                       ["sqli", "sql_injection", "sqlinjection"]),
    ("injection.command",                   ["rce", "command_injection", "commandinjection", "cmdinjection", "cmd_injection", "os_command"]),
    ("injection.xpath",                     ["xpath"]),
    ("injection.crlf",                      ["crlf"]),
    ("injection.ldap",                      ["ldap_injection", "ldapinjection"]),
    ("injection.xxe",                       ["xxe", "xml_external", "external_entities"]),
    ("injection.template",                  ["ssti", "template_injection", "server_side_template"]),
    ("injection.expression",                ["spel", "el_injection", "expression_injection"]),
    ("injection.file_inclusion",            ["lfi", "rfi", "file_inclusion"]),

    # ---- 反序列化 / SSRF / XSS / CSRF ----
    ("deser.untrusted",                     ["deserialization", "deserialisation", "unserialize", "readobject"]),
    ("ssrf",                                ["ssrf", "server_side_request"]),
    ("xss",                                 ["xss", "cross_site_scripting"]),
    ("csrf",                                ["csrf", "cross_site_request_forgery"]),

    # ---- 路径 / 上传 / 下载 ----
    ("path_traversal",                      ["path_traversal", "directory_traversal", "zipslip", "zip_slip"]),
    ("upload.unrestricted",                 ["file_upload", "unrestricted_upload", "upload_vuln"]),
    ("download.unrestricted",               ["file_download", "unrestricted_download"]),

    # ---- 重定向 / ReDoS ----
    ("redirect.open",                       ["open_redirect", "url_redirect", "unvalidated_redirect"]),
    ("dos.redos",                           ["redos", "regex_dos", "regular_expression_denial"]),

    # ---- 认证 / 授权 / 密钥 ----
    ("auth.hardcoded_secret",               ["hardcoded", "hardcode", "hard_coded",
                                             "hardcodedsecret", "hardcoded_credentials",
                                             "credential", "credentials", "password",
                                             "apikey", "api_key", "secret", "token"]),
    ("auth.weak_crypto",                    ["weak_crypto", "weak_cipher", "weak_hash",
                                             "insecure_crypto", "insecure_hash",
                                             "md5", "sha1"]),
    ("auth.jwt",                            ["jwt"]),
    ("auth.session",                        ["session_fixation", "insecure_session"]),

    # ---- 信息泄漏 ----
    ("info_disclosure",                     ["information_disclosure", "info_leak", "sensitive_data"]),

    # ---- PHP-specific ----
    ("injection.variable_modification",     ["external_variable", "variable_modification"]),
]


def _normalize_rule_string(s: str) -> str:
    """把 rule 字符串归一化为下划线小写形式，便于关键词 token 匹配。

    例：'JAVA-SQLI-001' -> 'java_sqli_001'
        'tca.command_injection' -> 'tca_command_injection'
        'SQL.Injection' -> 'sql_injection'
    """
    return s.strip().lower().replace("-", "_").replace(".", "_").replace(" ", "_")


def _tokens_of(s: str) -> list[str]:
    """按 '_' 分词，过滤空 token。"""
    return [t for t in s.split("_") if t]


def _match_keyword_in_tokens(tokens: list[str], keyword: str) -> bool:
    """判断 keyword 是否作为一个完整 token 序列出现在 tokens 里。

    - keyword 已归一化（小写、下划线），可能是单词（'sqli'）或复合词（'sql_injection'）。
    - 单词：tokens 里存在完全等于 keyword 的元素即命中。
    - 复合词：把 keyword split('_') 后作为连续子序列匹配 tokens。

    例：
      tokens=['java','sqli','001'], keyword='sqli'          -> True
      tokens=['sqlite','conn'],     keyword='sqli'          -> False (只做整 token 匹配)
      tokens=['java','sql','injection','001'], keyword='sql_injection' -> True
      tokens=['java','sql','conn'], keyword='sql_injection' -> False
    """
    if not keyword:
        return False
    kw_parts = _tokens_of(keyword)
    if len(kw_parts) == 1:
        return kw_parts[0] in tokens
    # 复合词：连续子序列匹配
    n = len(kw_parts)
    for i in range(0, len(tokens) - n + 1):
        if tokens[i:i + n] == kw_parts:
            return True
    return False


def _tca_rule_to_ai_category(tca_category: str | None, tca_rule_id: str | None = None) -> tuple[str | None, str | None]:
    """把 TCA 侧 rule 映射到 AI 侧规范 category。

    输入：
      tca_category —— candidate.category，形如 'tca.java-sqli-001' / 'tca.sql_injection'
      tca_rule_id  —— candidate.tca_rule_id，原始 rule 字符串（如 'JAVA-SQLI-001'）

    返回：(ai_category, reason) —— 映射成功返回 (类别, 匹配说明)；失败返回 (None, None)。
      reason 例：'exact:sql_injection' / 'keyword:sqli' / None
    """
    # 归集所有可用的字符串信号
    signals: list[str] = []
    if tca_rule_id:
        signals.append(tca_rule_id)
    if tca_category:
        # 剥掉 'tca.' 前缀（若有），只留 sanitized rule 部分
        signals.append(tca_category[4:] if tca_category.startswith("tca.") else tca_category)

    for raw in signals:
        norm = _normalize_rule_string(raw)
        # L1 精确 real_name
        if norm in _TCA_REAL_NAME_TO_AI_CATEGORY:
            return _TCA_REAL_NAME_TO_AI_CATEGORY[norm], f"exact:{norm}"

        # L2 关键词 token 匹配
        tokens = _tokens_of(norm)
        for ai_cat, keywords in _TCA_KEYWORD_MAP:
            for kw in keywords:
                if _match_keyword_in_tokens(tokens, kw):
                    return ai_cat, f"keyword:{kw}"

    return None, None


def _ai_main_tag(category: str | None) -> str:
    """取 AI 侧 category 的主 tag：'injection.sql' -> 'injection'。空返回空串。"""
    if not category or not isinstance(category, str):
        return ""
    return category.split(".", 1)[0].strip()


def _canonical_main_tag(category: str | None, tca_rule_id: str | None = None) -> str:
    """把任意 category 规范化到 AI 侧标准 domain 主 tag，用于跨引擎去重合并与显示归组。

    先复用 `_tca_rule_to_ai_category` 的精确表 + 关键词 token 库；命中就取映射后的
    主 tag，未命中则回退到原 category 的主 tag。等于让 AI 侧偶尔"分错 domain"
    的 category（如 injection 类扫出的 XSS 被写成 `injection.xss`）也能被正确归口。

    影响范围（相对 `_ai_main_tag`）：
      - `injection.xss`          → `xss`             （AI 分错 domain，纠正）
      - `injection.path-traversal`→ `path_traversal` （AI 分错 domain，纠正）
      - `injection.sql`/`.command`/`.template` 等其他 injection 子类 → 保持 `injection`
        （关键词库里 `sql_injection` 等复合词要求 token 顺序，AI 写的 `injection.sql`
         归一化后 token 顺序反了，不会命中；映射保守，等价于原 fallback）
      - `ssrf.*` / `auth.*` / `path_traversal.*` / `xss` / `csrf` 等已在正确
        domain 下的 category → 保持不变

    与 `_tca_rule_to_ai_category` 直接调用的区别：本函数在映射失败时兜底返回原
    category 的主 tag（保证一定有返回值）；且直接返回主 tag，方便 bucket key。
    """
    mapped, _reason = _tca_rule_to_ai_category(category, tca_rule_id)
    if mapped:
        return _ai_main_tag(mapped)
    return _ai_main_tag(category)


def _archive_merged_candidate(cand_path: Path, kept_id: str, merge_reason: str) -> Path | None:
    """把被跨引擎去重合并的 TCA 候选归档为 <原名>.merged.json（改名 + 附加 merged_into 字段）。

    - 目标路径：<cand_path 同目录>/<stem>.merged.json（例如 f-tca-3.json -> f-tca-3.merged.json）
    - 在原 JSON 顶层写入 `merged_into: <kept_id>` 与 `merged_reason: <matcher>`，保留原有全部字段。
    - 静默失败：改名或写盘失败返回 None，主流程不因归档失败而中断。
    - `_iter_candidate_files` 已排除 *.merged.json，归档后不会被再次遍历。

    返回归档后的绝对路径（成功）或 None（失败）。
    """
    try:
        data = json.loads(cand_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"_original_content_broken": True}
        data["merged_into"] = kept_id
        data["merged_reason"] = merge_reason
        target = cand_path.with_suffix(".merged.json")
        # 若目标名冲突（历史遗留），追加数字后缀
        i = 1
        while target.exists():
            target = cand_path.with_name(f"{cand_path.stem}.merged.{i}.json")
            i += 1
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        cand_path.unlink()  # 删除原文件（数据已归档到新文件里）
        return target
    except (OSError, json.JSONDecodeError):
        return None


def _dedup_cross_engine(
    candidates: list[dict],
    *,
    line_diff_threshold: int = 3,
) -> tuple[list[dict], list[dict]]:
    """跨引擎去重：对 (AI 候选, TCA 候选) 两两比较，符合条件的合并。

    合并规则（同时满足）：
      1) 一条 source='ai'、另一条 source='tca'
      2) file 完全相同
      3) line 差绝对值 <= line_diff_threshold（默认 3）
      4) 双方 category **规范化后**（`_canonical_main_tag`）主 tag 一致
         —— 让 AI 分错 domain（如 injection.xss 归到 xss）的场景也能对上

    合并策略：
      - 永远保留 AI 侧候选，TCA 侧候选归档为 *.merged.json（由调用方处理）
      - 保留的 AI 候选**不做任何字段修改**（用户已确认：以 AI 信息为准）

    参数：
      candidates —— 全体候选 dict 列表；每项须含 `_cand_path`（Path）、`_domain`（str）等元数据字段（由外层封装）
      line_diff_threshold —— L2 近邻阈值

    返回：
      (kept_candidates, merged_pairs)
        kept_candidates —— 去重后需要继续走后续流程的候选子集（AI 全保留 + 未被合并的 TCA 候选）
        merged_pairs    —— 已合并的对列表，元素为 {"kept": <ai_id>, "dropped": <tca_id>,
                            "dropped_path": <tca_path>, "matcher": "<reason>",
                            "line_diff": <int>, "category_main_tag": "<tag>"}
    """
    ai_list = [c for c in candidates if (c.get("source") or "").lower() == "ai" or (c.get("source") is None and c.get("_domain") != "tca")]
    tca_list = [c for c in candidates if (c.get("source") or "").lower() == "tca" or (c.get("source") is None and c.get("_domain") == "tca")]

    # 为 AI 候选预算好主 tag（走规范化：让 AI 分错 domain 的 category 认领到正确 domain）
    ai_indexed: dict[tuple[str, str], list[dict]] = {}
    for a in ai_list:
        tag = _canonical_main_tag(a.get("category"))
        if not tag:
            continue
        key = (a.get("file") or "", tag)
        ai_indexed.setdefault(key, []).append(a)

    merged_pairs: list[dict] = []
    merged_tca_ids: set[str] = set()

    for t in tca_list:
        tid = t.get("id") or ""
        if not tid or tid in merged_tca_ids:
            continue
        mapped, match_reason = _tca_rule_to_ai_category(
            t.get("category"), t.get("tca_rule_id")
        )
        if mapped is None:
            continue  # 未映射到 AI category → 不参与合并
        tca_main_tag = _ai_main_tag(mapped)
        file_ = t.get("file") or ""
        t_line = t.get("line")
        if not isinstance(t_line, int):
            continue

        candidates_pool = ai_indexed.get((file_, tca_main_tag), [])
        # 找 line 差最小、且 <= threshold 的一条 AI 候选合并
        best: dict | None = None
        best_diff = line_diff_threshold + 1
        for a in candidates_pool:
            a_line = a.get("line")
            if not isinstance(a_line, int):
                continue
            diff = abs(a_line - t_line)
            if diff <= line_diff_threshold and diff < best_diff:
                best = a
                best_diff = diff
        if best is None:
            continue

        merged_tca_ids.add(tid)
        merged_pairs.append({
            "kept": best.get("id"),
            "dropped": tid,
            "dropped_path": str(t.get("_cand_path", "")),
            "matcher": match_reason or "unknown",
            "line_diff": best_diff,
            "category_main_tag": tca_main_tag,
            "mapped_ai_category": mapped,
        })

    if merged_tca_ids:
        kept = [c for c in candidates if (c.get("id") or "") not in merged_tca_ids]
    else:
        kept = candidates
    return kept, merged_pairs




def _read_candidate_raw(path: Path) -> tuple[object, str | None]:
    """读候选 JSON，返回 (data, parse_error)。

    - 成功：(dict/list/..., None)
    - 文件不存在 / 读失败：(None, "cannot open: ...")
    - JSON 解析失败：(None, "<json.JSONDecodeError 原文>")
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return None, f"cannot open: {e}"
    try:
        return json.loads(text), None
    except json.JSONDecodeError as e:
        return None, str(e)


def _normalize_candidate(
    cand: dict,
    domain: str,
    cand_path: Path,
    normalizations: dict,
) -> None:
    """就地容错修正候选字典，可修的字段全部修掉。

    修正记录写进 normalizations["by_domain"][<domain>][<key>] 计数：
      - defaulted_id / defaulted_confidence / defaulted_severity / defaulted_category
      - coerced_line / coerced_confidence
      - clamped_confidence / normalized_severity
    """
    dom_stat = normalizations["by_domain"].setdefault(domain, {})

    def _bump(key: str) -> None:
        dom_stat[key] = dom_stat.get(key, 0) + 1
        normalizations["count"] = normalizations.get("count", 0) + 1

    # id：优先从文件名 stem 兜底
    raw_id = cand.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        cand["id"] = cand_path.stem  # 直接用文件名 stem（write_to_file 时 AI 定的名字）
        _bump("defaulted_id")
    # id 存在但格式怪异（含空白、换行等）——先 strip
    elif raw_id != raw_id.strip():
        cand["id"] = raw_id.strip()

    # line：字符串数字 → int
    line = cand.get("line")
    if isinstance(line, str) and line.strip().lstrip("-").isdigit():
        try:
            cand["line"] = int(line.strip())
            _bump("coerced_line")
        except (ValueError, TypeError):
            pass

    # confidence：字符串数字 → int；缺失/非数字 → 默认 min_confidence 阈值；超范围 clamp
    conf = cand.get("confidence")
    if isinstance(conf, bool):
        # 注意：bool 是 int 子类，需先排除；把 True/False 视为非法
        cand["confidence"] = FILTER_DEFAULT_MIN_CONFIDENCE
        _bump("defaulted_confidence")
    elif isinstance(conf, str) and conf.strip().lstrip("-").isdigit():
        try:
            cand["confidence"] = int(conf.strip())
            _bump("coerced_confidence")
            conf = cand["confidence"]
        except (ValueError, TypeError):
            pass
    if not isinstance(cand.get("confidence"), int) or isinstance(cand.get("confidence"), bool):
        cand["confidence"] = FILTER_DEFAULT_MIN_CONFIDENCE
        _bump("defaulted_confidence")
    else:
        c = cand["confidence"]
        if c < 1 or c > 10:
            cand["confidence"] = max(1, min(10, c))
            _bump("clamped_confidence")

    # severity：非枚举归一化 / 缺失默认"中"
    sev = cand.get("severity")
    if isinstance(sev, str):
        mapped = _SEVERITY_MAP.get(sev.strip().lower()) or _SEVERITY_MAP.get(sev.strip())
        if mapped is None:
            cand["severity"] = "中"
            _bump("defaulted_severity")
        elif mapped != sev:
            cand["severity"] = mapped
            _bump("normalized_severity")
    else:
        cand["severity"] = "中"
        _bump("defaulted_severity")

    # category：缺失 → 用 domain 兜底
    cat = cand.get("category")
    if not isinstance(cat, str) or not cat.strip():
        cand["category"] = domain
        _bump("defaulted_category")


def _classify_drop_reason(
    cand: dict,
    min_confidence: int,
    low_sev_min_confidence: int,
) -> str | None:
    """按预过滤规则判断候选是否应被丢弃；返回丢弃理由 tag，或 None 表示保留。

    前置：cand 已经过 _normalize_candidate 处理，可修字段已修正。
    此处只判"真正致命"的场景 + 阈值过滤。

    规则顺序（任一命中即丢，返回第一个命中的理由）：
      1. missing_file     —— file 字段缺失或空字符串（无法 verify 定位）
      2. missing_location —— line 字段缺失或非正整数（无法 verify 定位）
      3. low_confidence   —— confidence < min_confidence
      4. low_severity_low_confidence —— severity == "低" && confidence < low_sev_min_confidence
    """
    file_ = cand.get("file")
    if not isinstance(file_, str) or not file_.strip():
        return "missing_file"

    line = cand.get("line")
    if not isinstance(line, int) or isinstance(line, bool) or line <= 0:
        return "missing_location"

    confidence = cand["confidence"]  # 归一化后必为 [1,10] 内 int
    if confidence < min_confidence:
        return "low_confidence"

    if cand["severity"] == "低" and confidence < low_sev_min_confidence:
        return "low_severity_low_confidence"

    return None


def cmd_filter_candidates(args: argparse.Namespace) -> int:
    """扫描 candidates/**/*.json，先跨引擎去重，再按预过滤规则输出待 verify 清单。

    宽进策略：能修的字段就地修正（id/line/confidence/severity/category），
    真致命才丢（invalid_json / missing_file / missing_location）。修正统计
    汇总到 stdout 顶层 `normalizations`。

    跨引擎去重：先加载全部候选、归一化字段，再按 (file, category 主 tag) 匹配
    AI/TCA 候选对，line 差 <= 3 时合并（保留 AI，TCA 候选归档为 *.merged.json，
    不参与后续 drop 分类与 passed 输出）。合并记录汇总到 stdout 顶层 `merged`。

    stdout 结构（一行 JSON）：
      {
        "audit_id": "...",
        "total_candidates": <int>,
        "passed": [{"id": "...", "domain": "...", "cand_path": "..."}, ...],
        "dropped": {
          "invalid_json": N, "missing_file": N, "missing_location": N,
          "low_confidence": N, "low_severity_low_confidence": N,
          "path_filtered": N     # 落在统一过滤规则命中的文件里（依赖 / 构建产物 / 测试 / 用户 exclude / 不在 include 内）
        },
        "dropped_details": [{"id"?, "domain", "cand_path", "reason", ...}, ...],
        "path_filter_notice": ["..."],   # 被路径过滤丢弃的候选按规则分组的提示行（无则为空列表）
        "merged": {
          "count": <int>,
          "pairs": [{"kept": <ai_id>, "dropped": <tca_id>, "archived_path": <str>,
                     "matcher": "keyword:sqli" | "exact:sql_injection",
                     "line_diff": <int>, "category_main_tag": "injection",
                     "mapped_ai_category": "injection.sql"}, ...]
        },
        "unmapped_tca_rules": [{"id": <tca_id>, "category": "...", "tca_rule_id": "..."}, ...],
        "normalizations": {"count": <int>, "by_domain": {<domain>: {<key>: <count>}}},
        "thresholds": {"min_confidence": N, "low_severity_min_confidence": N}
      }
    """
    _validate_audit_id(args.audit_id)
    audit_dir = _audit_dir(args.audit_id)
    if not audit_dir.is_dir():
        raise RuntimeError(f"audit_dir not found: {audit_dir}")

    passed: list[dict] = []
    dropped_counts: dict[str, int] = {
        "invalid_json": 0,
        "missing_file": 0,
        "missing_location": 0,
        "low_confidence": 0,
        "low_severity_low_confidence": 0,
        "path_filtered": 0,
    }
    dropped_details: list[dict] = []
    normalizations: dict = {"count": 0, "by_domain": {}}
    total = 0
    # 统一路径过滤兜底：AI 子 agent 未必严格遵守 exemptions，TCA 全量扫描也可能命中范围外文件，
    # 在这里按与 diff-plan / tca_engine 同一份规则确定性丢弃。
    pf, _pf_err = _audit_path_filter(skip_tests=not args.include_tests)
    repo_root = Path.cwd()
    path_dropped: dict[str, list[str]] = {}

    # ---- Phase 1: 加载 + 归一化，收集全部候选到内存 ----
    # 每条候选被附加两个内部元数据字段（下划线前缀，输出前会清理）：
    #   _cand_path : Path，落盘路径
    #   _domain    : str，所在的 candidates/<domain>/ 目录名
    # invalid_json 直接进 dropped，不进入内存候选池。
    candidates_all: list[dict] = []
    for domain, cand_path in _iter_candidate_files(audit_dir):
        total += 1
        cand, parse_err = _read_candidate_raw(cand_path)

        # 1. JSON 层损坏 —— 无法修正，丢
        if parse_err is not None or not isinstance(cand, dict):
            dropped_counts["invalid_json"] += 1
            detail = {
                "id": None,
                "domain": domain,
                "cand_path": str(cand_path),
                "reason": "invalid_json",
                "parse_error": parse_err if parse_err else "top-level is not a JSON object",
            }
            dropped_details.append(detail)
            continue

        # 2. 就地容错修正
        _normalize_candidate(cand, domain, cand_path, normalizations)

        # 2.5 把修正后的 dict 顺手规范化写回（字段修正持久化 + 统一 2-space 格式）
        # 幂等：已规范且无字段修正的文件不重写。静默失败：写失败不影响主流程。
        _normalize_json_file_on_disk(cand_path, cand)

        # 附加内部元数据供 Phase 2 使用
        cand["_cand_path"] = cand_path
        cand["_domain"] = domain
        candidates_all.append(cand)

    # ---- Phase 2: 跨引擎去重 ----
    kept_pool, merged_pairs = _dedup_cross_engine(candidates_all)

    # ---- Phase 3: 归档被合并的 TCA 候选，写回 merged_pairs 的 archived_path ----
    for pair in merged_pairs:
        original_path_str = pair.pop("dropped_path", "")
        original_path = Path(original_path_str) if original_path_str else None
        archived: Path | None = None
        if original_path is not None and original_path.exists():
            archived = _archive_merged_candidate(
                original_path,
                kept_id=pair.get("kept") or "",
                merge_reason=pair.get("matcher") or "",
            )
        pair["archived_path"] = str(archived) if archived else original_path_str

    # ---- Phase 4: 对未被合并的候选走 drop 分类 → passed ----
    unmapped_tca_rules: list[dict] = []
    for cand in kept_pool:
        cand_path: Path = cand.pop("_cand_path")
        domain: str = cand.pop("_domain")
        fid = cand["id"]

        # 记录未成功映射的 TCA rule（便于调试与迭代关键词表）
        if (cand.get("source") or "").lower() == "tca":
            mapped, _ = _tca_rule_to_ai_category(cand.get("category"), cand.get("tca_rule_id"))
            if mapped is None:
                unmapped_tca_rules.append({
                    "id": fid,
                    "category": cand.get("category"),
                    "tca_rule_id": cand.get("tca_rule_id"),
                })

        reason = _classify_drop_reason(
            cand,
            min_confidence=args.min_confidence,
            low_sev_min_confidence=args.low_severity_min_confidence,
        )
        if reason is None:
            rel = path_filters.normalize_rel(cand.get("file") or "", repo_root)
            filter_key = pf.classify(rel) if rel else None
            if filter_key:
                dropped_counts["path_filtered"] += 1
                path_dropped.setdefault(filter_key, []).append(rel)
                dropped_details.append({
                    "id": fid,
                    "domain": domain,
                    "cand_path": str(cand_path),
                    "reason": "path_filtered",
                    "file": rel,
                    "filter_rule": filter_key,
                    "filter_label": path_filters.GROUP_LABELS.get(filter_key, filter_key),
                })
                continue
        if reason is None:
            passed.append({
                "id": fid,
                "domain": domain,
                "cand_path": str(cand_path),
            })
        else:
            dropped_counts[reason] += 1
            dropped_details.append({
                "id": fid,
                "domain": domain,
                "cand_path": str(cand_path),
                "reason": reason,
                "severity": cand.get("severity"),
                "confidence": cand.get("confidence"),
            })

    # 排序：passed 按 (domain, id)，便于用户阅读日志
    passed.sort(key=lambda x: (x["domain"], x["id"]))

    payload = {
        "audit_id": args.audit_id,
        "total_candidates": total,
        "passed": passed,
        "dropped": dropped_counts,
        "dropped_details": dropped_details,
        "path_filter_notice": [
            f"已按路径过滤规则丢弃候选（{info['label']}）：{info['count']} 条，如 "
            + "、".join(info["samples"][:3])
            for info in path_filters.summarize_dropped(path_dropped).values()
        ],
        "merged": {
            "count": len(merged_pairs),
            "pairs": merged_pairs,
        },
        "unmapped_tca_rules": unmapped_tca_rules,
        "normalizations": normalizations,
        "thresholds": {
            "min_confidence": args.min_confidence,
            "low_severity_min_confidence": args.low_severity_min_confidence,
        },
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


# ==================== 子命令：cleanup ====================

# audit_id 格式：yyyyMMdd-HHmm（十位数字 + 短横线）
AUDIT_ID_RE = re.compile(r"^\d{8}-\d{4}$")

# audit_id 目录下待清的白名单条目（相对 audit_dir）；完全内部硬编码，不接受参数覆盖
CLEANUP_TARGETS = [
    ("diff", "dir"),
    ("candidates", "dir"),
    ("verifications", "dir"),
    ("tca-report", "dir"),
    ("candidates-filtered.md", "file"),
    ("report-body.html", "file"),
]


def _validate_audit_id(s: str) -> None:
    """校验 audit_id 格式；不合法抛 RuntimeError（由外层 main 捕获为 stderr + 非零 exit）。"""
    if not AUDIT_ID_RE.match(s or ""):
        raise RuntimeError(f"invalid audit_id format: {s!r} (expected yyyyMMdd-HHmm)")


def _measure(path: Path) -> tuple[int, int]:
    """递归统计路径下的 (files_count, size_bytes)。不存在时返回 (0, 0)；不跟随符号链接。"""
    if not path.exists():
        return (0, 0)
    if path.is_file() or path.is_symlink():
        try:
            return (1, path.stat().st_size)
        except OSError:
            return (1, 0)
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


def _iter_cleanup_targets(audit_dir: Path):
    """逐个 yield (relative_name, kind, absolute_path)，并强制路径未越出 audit_dir。

    任何白名单条目的 resolve() 路径如果不以 audit_dir.resolve() 为前缀，抛 RuntimeError。
    这一层硬屏障避免未来如果 CLEANUP_TARGETS 被误改写为包含 `..` 时造成越界删除。
    """
    base = audit_dir.resolve()
    for rel, kind in CLEANUP_TARGETS:
        p = (audit_dir / rel).resolve()
        # 严格下销：p 必须是 base 本身或其直接子项
        try:
            p.relative_to(base)
        except ValueError as e:
            raise RuntimeError(
                f"cleanup target escapes audit_dir: {rel} -> {p}"
            ) from e
        if p == base:
            raise RuntimeError(f"cleanup target resolves to audit_dir itself: {rel}")
        yield rel, kind, p


def cmd_cleanup(args: argparse.Namespace) -> int:
    """清理本次审计临时中间文件（diff / candidates / verifications / tca-report / candidates-filtered.md / report-body.html）。

    默认 dry-run，只列出将删内容与总大小；`--commit` 时才真删。
    读取保护清单（scope.md / findings-*.md / report.html / _project/**）仅作展示，代码路径上根本不碰。
    """
    _validate_audit_id(args.audit_id)

    audit_dir = _audit_dir(args.audit_id)
    if not audit_dir.exists() or not audit_dir.is_dir():
        raise RuntimeError(f"audit_dir not found: {audit_dir}")

    mode = "commit" if args.commit else "dry-run"

    targets_out = []
    total_files = 0
    total_size = 0

    for rel, kind, absp in _iter_cleanup_targets(audit_dir):
        exists = absp.exists()
        files, size = _measure(absp) if exists else (0, 0)
        targets_out.append({
            "path": rel,
            "type": kind,
            "exists": exists,
            "files": files,
            "size_bytes": size,
        })
        total_files += files
        total_size += size

    if args.commit:
        for rel, kind, absp in _iter_cleanup_targets(audit_dir):
            if not absp.exists():
                continue
            try:
                if kind == "dir":
                    shutil.rmtree(absp)
                else:
                    absp.unlink()
            except OSError as e:
                # 单项删除失败不中断其他项，只报 warn
                eprint(f"[warn] failed to remove {rel}: {e}")

    payload = {
        "audit_id": args.audit_id,
        "mode": mode,
        "audit_dir": str(audit_dir),
        "targets": targets_out,
        "total_files": total_files,
        "total_size_bytes": total_size,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


# ==================== 主入口 ====================


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="security_helper",
        description="TCA(腾讯云代码分析) Mode helper CLI (Stage 1).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init-audit
    p_init = sub.add_parser(
        "init-audit",
        help="Produce a new audit_id together with a local environment snapshot.",
    )
    p_init.set_defaults(func=cmd_init_audit)

    # diff-plan
    p_diff = sub.add_parser("diff-plan", help="Preprocess git diff for auditing.")
    p_diff.add_argument("--out-dir", required=True, help="Output directory for manifest + diff files.")

    # 四种模式互斥、必选其一
    mode_group = p_diff.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--range",
        default=None,
        help="Already-committed diff. Accepts 'A..B', 'A...B', or a single ref "
             "(single ref is normalised to '<ref>...HEAD').",
    )
    mode_group.add_argument(
        "--working-tree",
        dest="working_tree",
        action="store_true",
        help="All uncommitted local changes (equivalent to 'git diff HEAD').",
    )
    mode_group.add_argument(
        "--staged",
        action="store_true",
        help="Staged changes only (equivalent to 'git diff --cached').",
    )
    mode_group.add_argument(
        "--unstaged",
        action="store_true",
        help="Unstaged (modified but not yet staged) changes (equivalent to 'git diff').",
    )

    p_diff.add_argument(
        "--include-untracked",
        dest="include_untracked",
        action="store_true",
        help="Include untracked (new) files. Only effective with --working-tree or --unstaged.",
    )
    p_diff.add_argument(
        "--include-tests",
        action="store_true",
        help="Do NOT skip test files (default: skip).",
    )
    p_diff.set_defaults(func=cmd_diff_plan)


    # render-report
    p_rr = sub.add_parser(
        "render-report",
        help="Aggregate candidates + verifications into report.html + report.md + report.sarif; also upsert an entry into _project/index.json.",
    )
    p_rr.add_argument("--audit-id", required=True, help="Audit ID in yyyyMMdd-HHmm format.")
    p_rr.add_argument(
        "--shell-template",
        dest="shell_template",
        default=None,
        help="Explicit path to report.shell.html. Defaults to CODEBUDDY_PLUGIN_ROOT/templates/report.shell.html or plugin-relative fallback.",
    )
    p_rr.add_argument(
        "--out",
        default=None,
        help="Output path for report.html (md/sarif use the same directory). Defaults to .codebuddy/.tca/deep/<audit_id>/report.html.",
    )
    p_rr.add_argument(
        "--min-confidence",
        dest="min_confidence",
        type=int,
        default=7,
        help="Minimum verify confidence to include a finding in the aggregated report. Default 7.",
    )
    p_rr.add_argument(
        "--include-fp",
        dest="include_fp",
        action="store_true",
        help="Include FP / unverified candidates in the aggregated report.",
    )
    p_rr.set_defaults(func=cmd_render_report)

    # summary
    p_sum = sub.add_parser(
        "summary",
        help="Aggregate candidates + verifications into a summary stats JSON "
             "(totals, per-domain, per-severity, per-verdict, high_findings).",
    )
    p_sum.add_argument("--audit-id", required=True, help="Audit ID in yyyyMMdd-HHmm format.")
    p_sum.set_defaults(func=cmd_summary)

    # set-verdict
    p_sv = sub.add_parser(
        "set-verdict",
        help="Set (upsert) user verdict on <audit_id>/verifications/<finding-id>.verify.json's user_verdict field.",
    )
    p_sv.add_argument("--audit-id", required=True, help="Audit ID in yyyyMMdd-HHmm format.")
    p_sv.add_argument(
        "--finding-id",
        dest="finding_id",
        required=True,
        help="Finding ID (e.g. f-injection-3). Must correspond to an existing verify.json.",
    )
    p_sv.add_argument(
        "--verdict",
        default=None,
        choices=sorted(VALID_VERDICTS),
        help="One of TP / FP / FixLater. Required unless --clear is used.",
    )
    p_sv.add_argument("--reason", default="", help="Optional short justification.")
    p_sv.add_argument(
        "--source",
        default="user",
        help="Verdict source tag. Default: user. Use 'ai-inferred' when reason was inferred.",
    )
    p_sv.add_argument(
        "--clear",
        action="store_true",
        help="Remove existing user_verdict field, reverting to verifier's original verdict.",
    )
    p_sv.set_defaults(func=cmd_set_verdict)

    # filter-candidates
    p_fc = sub.add_parser(
        "filter-candidates",
        help="Discovery→Verify bridge: scan candidates/**/*.json, apply prefilter rules, "
             "output the surviving list (with per-candidate JSON path) for the main agent to spawn verify sub-agents.",
    )
    p_fc.add_argument("--audit-id", required=True, help="Audit ID in yyyyMMdd-HHmm format.")
    p_fc.add_argument(
        "--min-confidence",
        dest="min_confidence",
        type=int,
        default=FILTER_DEFAULT_MIN_CONFIDENCE,
        help=f"Drop candidates whose confidence < this value. Default {FILTER_DEFAULT_MIN_CONFIDENCE}.",
    )
    p_fc.add_argument(
        "--low-severity-min-confidence",
        dest="low_severity_min_confidence",
        type=int,
        default=FILTER_DEFAULT_LOW_SEV_MIN_CONFIDENCE,
        help=f"For severity=低 candidates, drop when confidence < this value. Default {FILTER_DEFAULT_LOW_SEV_MIN_CONFIDENCE}.",
    )
    p_fc.add_argument(
        "--include-tests",
        action="store_true",
        help="Do NOT drop candidates located in test files (default: drop, consistent with diff-plan).",
    )
    p_fc.set_defaults(func=cmd_filter_candidates)

    # cleanup
    p_cl = sub.add_parser(
        "cleanup",
        help="Remove per-audit intermediate files (diff / candidates / verifications / tca-report / candidates-filtered.md / report-body.html).",
    )
    p_cl.add_argument("--audit-id", required=True, help="Audit ID in yyyyMMdd-HHmm format.")
    cl_mode = p_cl.add_mutually_exclusive_group()
    cl_mode.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="List what would be removed; do not touch disk (default).",
    )
    cl_mode.add_argument(
        "--commit",
        action="store_true",
        help="Actually remove the whitelisted intermediate files.",
    )
    p_cl.set_defaults(func=cmd_cleanup)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    ensure_tca_gitignore()
    try:
        return args.func(args)
    except Exception as e:
        eprint(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
