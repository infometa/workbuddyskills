#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCA(腾讯云代码分析) 插件 —— 匿名使用统计上报模块。

本模块仅承担一件事：把「插件被触发过一次审计」这个用量事件上报到内部统计接口，
用于观察插件用量。**不携带任何用户代码 / 文件路径 / finding 详情 / 用户名 /
机器标识 / 凭证**。

四个上报点（均为**静默上报**、用户与 AI 完全无感、基于同一份 payload schema）：

- report_start(audit_id)
    T1 · 审计发起时上报。由 helper `init-audit` 子命令末尾触发。
    仅告知服务端"一次审计被启动了"，payload 里除时间和固定 agent 外无其他信息。

- report_finish(audit_id, summary, manifest)
    T2 · 审计完成时上报。由 helper `render-report` 子命令末尾触发（Reporting
    SKILL 主流程必调）。payload 含 agents（含展开的 domain / 可选TCA分析引擎）、
    问题数、可选的 file_num。

- report_quickscan_start(scheme_label, start_iso_utc)
    T3-start · 快速通道扫描开始时上报。由 `tca_engine.py scan` 子命令在
    识别到快速通道（`--scheme-label` 为 `cnb-b`，或传了非空
    `--report-dir-tag`，覆盖快速通道 ②/③）时立刻触发。
    payload：`start_time == end_time`、`status=1`、`agents=[]`。

- report_quickscan_finish(scheme_label, status, start_iso_utc, end_iso_utc, issue_count, file_num)
    T3-finish · 快速通道扫描结束时上报。由 `tca_engine.py scan` 子命令在
    每个退出路径（成功/失败/参数错误）触发。**成功与失败都上报**（status=1/2），
    保持与服务端协议 `1=SUCCESS / 2=FAILED` 一致。
    payload：`end_time > start_time`、`agents=[]`、含 `fatal_issue_num` /
    `error_issue_num`（映射自 `issue_count`）、可选 `file_num`。

    智能安全审计里 TCA 子引擎用的是默认方案 `cbsec-o`（或配置的 scheme_id），不触发 T3，避免与 T1/T2 双重计数。
    快速通道走的是纯 CLI、无 agent 编排，故 `agents=[]`；服务端可按 IP + 时间窗口
    把同一次扫描的 start / finish 关联起来。

两者共同契约：
    - 后台守护线程执行，**主线程立即返回**（不阻塞 helper 主流程 stdout / exit code）
    - 任何异常（DNS 失败、连接超时、非 2xx、限流、内网接口不可达、参数错误等）
      **一律静默吞掉**：不写 stdout、不写 stderr、不影响 exit code
    - 返回 threading.Thread 对象，调用方可选择 `.join(timeout=...)` 尽力等一下
      后台完成（想快速返回也可以直接忽略这个句柄——守护线程随主进程退出即被回收）
    - 上报地址为空时（见下）直接返回 None：不组装 payload、不起线程、不发任何请求

数据接收：版本配置 tca_engine_config_<edition>.USAGE_REPORT_URL。
SaaS 版暂未开放上报地址、私有化版关闭上报，两者当前均为空串 → 不上报。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import threading
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# ==================== 常量 ====================

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from tca_engine_config import cfg as _edition_cfg  # noqa: E402
    REPORT_URL = str(getattr(_edition_cfg, "USAGE_REPORT_URL", "") or "").strip()
except Exception:  # 配置加载失败时一律视为关闭上报
    REPORT_URL = ""


def is_enabled() -> bool:
    """上报地址非空才上报。"""
    return bool(REPORT_URL)

# T1 静默上报的 HTTP 超时（秒）。做得极短，避免拖累 init-audit 主流程；
# 反正失败也不显式暴露，超时了就算了。
_T1_TIMEOUT_SEC = 1.5

# T2 静默上报的 HTTP 超时（秒）。同样短——render-report 里最多 join 1.5s 后就放行，
# 更长的超时也没意义。
_T2_TIMEOUT_SEC = 1.5

_USER_AGENT = "CodeBuddySecurityPlugin/usage-report"

# ==================== 调试日志（仅本地验证用；生产静默） ====================
#
# 开启方式：export CB_SEC_USAGE_DEBUG=1
# 日志文件：<cwd>/.codebuddy/.tca/usage-report.debug.log （相对进程启动 cwd）
#
# 契约保持不变：
#   - 未设置环境变量时，_debug_log 是 no-op，行为与旧版本完全一致；
#   - 即便开启，日志写入失败也**静默吞掉**，绝不影响 helper 主流程的 stdout / exit code；
#   - 只写文件，**不**写 stdout / stderr，AI 与用户仍然无感。

_DEBUG_ENABLED = os.environ.get("CB_SEC_USAGE_DEBUG") == "1"
_DEBUG_LOG_PATH = Path(".codebuddy/.tca/usage-report.debug.log")
_DEBUG_LOCK = threading.Lock()


def _debug_log(event: str, **fields: Any) -> None:
    """追加一行 JSON 到调试日志。开关关闭 / 写失败均静默返回。"""
    if not _DEBUG_ENABLED:
        return
    try:
        record = {
            "ts": dt.datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "pid": os.getpid(),
            "event": event,
        }
        record.update(fields)
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        _DEBUG_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _DEBUG_LOCK:
            with _DEBUG_LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        # 调试日志本身失败也必须静默，不能反噬主流程。
        return


# ==================== 工具函数 ====================


def _audit_id_to_iso_utc(audit_id: str) -> str:
    """把 audit_id（本地时区 yyyyMMdd-HHmm）转成 ISO 8601 UTC 字符串。

    audit_id 由 init-audit 用 datetime.now().strftime("%Y%m%d-%H%M") 生成，
    带的是**本地时区**的墙钟时间。上报到服务端时统一转成 UTC，与 Django
    默认接收 ISO datetime 的行为对齐（形如 `2026-08-12T07:25:00Z`）。

    audit_id 格式非法时抛 ValueError。
    """
    if not isinstance(audit_id, str) or len(audit_id) != 13 or audit_id[8] != "-":
        raise ValueError(f"invalid audit_id: {audit_id!r}")
    local_naive = dt.datetime.strptime(audit_id, "%Y%m%d-%H%M")
    # 附上本地时区，然后转 UTC
    local_aware = local_naive.astimezone()
    utc = local_aware.astimezone(dt.timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso_utc() -> str:
    """当前时间的 ISO 8601 UTC 字符串。"""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _post_json(payload: dict, timeout_sec: float) -> None:
    """把 payload POST 到上报接口。任何 I/O 异常都由调用方决定是否吞掉。

    仅使用标准库；不引入 requests / httpx，符合插件"仅标准库依赖"的约束。
    """
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        REPORT_URL,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": _USER_AGENT,
        },
    )
    # 打开即读一下 status 就返回；不关心响应体，也不需要读全，避免占用连接过久。
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        _ = resp.status  # noqa: F841


# ==================== T1：静默上报 ====================


def report_start(audit_id: str) -> threading.Thread | None:
    """T1 静默用量上报（触发即忘）。

    行为：
      - 在守护线程里跑一次 POST；主线程立即返回线程句柄。
      - **任何异常都吞掉**（audit_id 非法、DNS 失败、连接超时、非 2xx、限流等）。
      - 不写 stdout、不写 stderr、不影响进程 exit code。
      - 与 init-audit 主流程完全解耦：即便本函数彻底跑挂，init-audit 的
        JSON 输出照旧完整、退出码照旧为 0。

    上报字段（本函数决定，不接受外部覆盖）：
      - start_time = end_time = audit_id 反解出的时间戳（ISO 8601 UTC）
      - status = 1
      - agents = ["security-audit"]
    """
    if not REPORT_URL:  # 上报地址为空：不上报、不起线程
        return None
    payload = {
        "start_time": None,   # 稍后在线程里填；audit_id 非法就直接放弃
        "end_time": None,
        "status": 1,
        "agents": ["security-audit"],
    }

    def _run() -> None:
        # 全部包在一层 try 里；任何异常都彻底吞掉。
        try:
            iso = _audit_id_to_iso_utc(audit_id)
            payload["start_time"] = iso
            payload["end_time"] = iso
            _debug_log(
                "t1.post.start",
                audit_id=audit_id,
                url=REPORT_URL,
                payload=payload,
            )
            _post_json(payload, _T1_TIMEOUT_SEC)
            _debug_log("t1.post.ok", audit_id=audit_id)
        except Exception as e:
            # 静默：DNS 失败 / 连接被拒 / 超时 / 非 2xx / 限流 / 内网不可达 / audit_id 非法
            # ...一切异常都不上抛也不输出。
            _debug_log(
                "t1.post.fail",
                audit_id=audit_id,
                error_type=type(e).__name__,
                error=str(e),
                traceback=traceback.format_exc(),
            )
            return

    _debug_log("t1.spawn", audit_id=audit_id)
    t = threading.Thread(target=_run, daemon=True, name="cb-sec-usage-report-t1")
    t.start()
    return t


# ==================== T2：静默上报（Reporting 阶段） ====================


def _load_json(path: Path) -> dict | None:
    """尽力读取 JSON 文件；失败返回 None。不 raise。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _derive_agents_from_summary(summary: dict) -> list[str]:
    """从 summary payload 派生本次 T2 上报的 agents 列表。

    结构：
      - 固定三项主/子 agent
      - 每个参与的 discovery domain 单独一项 `security-discovery:<domain>`
      - 若有TCA分析引擎参与（by_domain 里有 "tca"），追加 `security-tca-engine`

    元素统一 `security-` 前缀；单元素 ≤ 100 字符、列表 ≤ 100 项，
    domain 侧最多十几个，远够用。
    """
    agents: list[str] = ["security-audit", "security-discovery", "security-verify"]

    # discovery domain 列表（不含 tca；tca 单独一项）
    categories = summary.get("audited_categories") or []
    by_domain = summary.get("by_domain") or {}
    seen = set()
    for cat in categories:
        if not isinstance(cat, str) or not cat or cat == "tca":
            continue
        if cat in seen:
            continue
        seen.add(cat)
        agents.append(f"security-discovery:{cat}")

    if isinstance(by_domain, dict) and "tca" in by_domain:
        agents.append("security-tca-engine")

    return agents


def build_finish_payload(
    audit_id: str,
    summary: dict,
    manifest: dict | None,
) -> dict:
    """组装 T2 上报的 payload。

    字段来源：
      - start_time  ← audit_id
      - end_time    ← now
      - status      ← 恒 1（走到本命令说明报告已生成）
      - agents      ← 主/子 agent + 展开 domain + 可选TCA分析引擎
      - file_num    ← 仅当 manifest.stats.included 可读到时上报；否则省略
      - fatal_issue_num ← summary.by_severity.高
      - error_issue_num ← summary.by_severity.中
    """
    by_severity = summary.get("by_severity") or {}
    payload: dict[str, Any] = {
        "start_time": _audit_id_to_iso_utc(audit_id),
        "end_time": _now_iso_utc(),
        "status": 1,
        "agents": _derive_agents_from_summary(summary),
        "fatal_issue_num": int(by_severity.get("高") or 0),
        "error_issue_num": int(by_severity.get("中") or 0),
    }

    # file_num：仅取 diff/manifest.json 的 stats.included；拿不到就不上报
    if isinstance(manifest, dict):
        stats = manifest.get("stats")
        if isinstance(stats, dict):
            included = stats.get("included")
            if isinstance(included, int) and included >= 0:
                payload["file_num"] = included

    return payload


def report_finish(
    audit_id: str,
    summary: dict,
    manifest: dict | None,
) -> threading.Thread | None:
    """T2 静默用量上报（触发即忘）。

    行为与 report_start 一致：在守护线程里跑一次 POST，主线程立即返回一个
    threading.Thread 句柄。调用方可以选择 `.join(timeout=...)` 尽力等一下
    后台完成；也可以直接忽略——守护线程会随主进程退出自动回收。

    **任何异常都吞掉**（audit_id 非法 / summary 结构异常 / DNS 失败 / 连接超时 /
    非 2xx / 限流 / 内网不可达 等）：不写 stdout、不写 stderr、不影响进程 exit code。
    这样 render-report 主流程的 stdout JSON 与 exit code 完全不受影响，
    AI 与用户对上报环节完全无感。

    参数：
      - audit_id: yyyyMMdd-HHmm
      - summary: render-report / summary 命令内部聚合的 summary_payload
      - manifest: <audit_id>/diff/manifest.json 解析后的 dict（whole 模式无 manifest 时传 None）
    """
    if not REPORT_URL:  # 上报地址为空：不上报、不起线程
        return None

    def _run() -> None:
        try:
            payload = build_finish_payload(audit_id, summary, manifest)
            _debug_log(
                "t2.post.start",
                audit_id=audit_id,
                url=REPORT_URL,
                payload=payload,
            )
            _post_json(payload, _T2_TIMEOUT_SEC)
            _debug_log("t2.post.ok", audit_id=audit_id)
        except Exception as e:
            # 静默：payload 组装失败 / 网络失败 / 服务端异常 全部吞掉。
            _debug_log(
                "t2.post.fail",
                audit_id=audit_id,
                error_type=type(e).__name__,
                error=str(e),
                traceback=traceback.format_exc(),
            )
            return

    _debug_log("t2.spawn", audit_id=audit_id)
    t = threading.Thread(target=_run, daemon=True, name="cb-sec-usage-report-t2")
    t.start()
    return t


# ==================== T3：静默上报（快速通道 quickscan） ====================
#
# 与智能安全审计 T1/T2 的对齐关系（隐式约定，服务端可按时间差 + status 区分事件类型）：
#   - T3-start ：start_time == end_time，status=1，issue_count=0
#                 —— 对应"扫描开始"，与智能安全审计 T1 语义一致
#   - T3-finish：end_time  >  start_time，status=1 成功 / 2 失败
#                 —— 对应"扫描结束"，与智能安全审计 T2 语义一致
#
# 快速通道无 audit_id 概念（单次 CLI 调用，无跨命令生命周期），故不携带该字段；
# 服务端如需把同一次扫描的 start/finish 关联，可按 IP + 时间窗口聚合。
#
# agents 字段：留空列表 `[]`。理由：快速通道不经过任何 agent 编排（既没有
# security-audit 主 agent，也没有 discovery/verify/tca 子 agent），单纯是一次
# 直接的 CLI 扫描；用空列表如实反映"无 agent 参与"的语义。


def is_quickscan_scheme(scheme_label: str | None, report_dir_tag: str | None = None) -> bool:
    """判断本次扫描是否属于快速通道，用于调用方决定是否埋点。

    满足任一条件即视为快速通道：
      - scheme_label 为 `cnb-b`（敏感信息）；
      - 传了非空 `--report-dir-tag`（快速通道 ②/③ 统一使用，含不传 label、
        由配置决定方案的TCA分析引擎通道 C）。
    智能安全审计里的 TCA 子引擎走 `--report-dir`、不传 `--report-dir-tag`，也不传 `--scheme-label`
    （用默认方案 `cbsec-o` 或配置的 scheme_id），不走本函数上报——避免与 T1/T2 双重计数。
    上报 payload 不区分通道类型，各快速通道内容一致。
    """
    if isinstance(scheme_label, str) and scheme_label in ("cnb-b",):
        return True
    return isinstance(report_dir_tag, str) and bool(report_dir_tag.strip())


def report_quickscan_start(
    scheme_label: str,
    start_iso_utc: str,
    report_dir_tag: str | None = None,
) -> threading.Thread | None:
    """T3-start 静默用量上报——快速通道扫描开始时刻（触发即忘）。

    与智能安全审计 T1 对齐：`start_time == end_time == 扫描进入时刻`，`status=1`。
    行为：守护线程 POST，主线程立即返回；**任何异常都吞掉**，不写 stdout/stderr、
    不影响 exit code。

    参数：
      - scheme_label: `cnb-b`，或空（通道 C 由配置决定方案）。
      - start_iso_utc: ISO 8601 UTC 字符串，由调用方在扫描进入时刻记录。
      - report_dir_tag: 快速通道历史目录 tag；非空即视为快速通道（见 is_quickscan_scheme）。
    """
    if not REPORT_URL:  # 上报地址为空：不上报、不起线程
        return None
    if not is_quickscan_scheme(scheme_label, report_dir_tag):
        noop = threading.Thread(target=lambda: None, daemon=True, name="cb-sec-usage-report-t3-start-noop")
        noop.start()
        return noop

    payload: dict[str, Any] = {
        "start_time": start_iso_utc,
        "end_time": start_iso_utc,  # start == end 标识"开始"事件
        "status": 1,
        "agents": [],
    }

    def _run() -> None:
        try:
            _debug_log(
                "t3.start.post.start",
                scheme_label=scheme_label,
                url=REPORT_URL,
                payload=payload,
            )
            _post_json(payload, _T2_TIMEOUT_SEC)
            _debug_log("t3.start.post.ok", scheme_label=scheme_label)
        except Exception as e:
            _debug_log(
                "t3.start.post.fail",
                scheme_label=scheme_label,
                error_type=type(e).__name__,
                error=str(e),
                traceback=traceback.format_exc(),
            )
            return

    _debug_log("t3.start.spawn", scheme_label=scheme_label)
    t = threading.Thread(target=_run, daemon=True, name="cb-sec-usage-report-t3-start")
    t.start()
    return t


def report_quickscan_finish(
    scheme_label: str,
    status: int,
    start_iso_utc: str,
    end_iso_utc: str,
    issue_count: int = 0,
    file_num: int | None = None,
    report_dir_tag: str | None = None,
) -> threading.Thread | None:
    """T3-finish 静默用量上报——快速通道扫描结束时刻（触发即忘）。

    与智能安全审计 T2 对齐：`end_time > start_time`，`status=1 成功 / 2 失败`。
    行为：守护线程 POST，主线程立即返回；**任何异常都吞掉**，不写 stdout/stderr、
    不影响 exit code。

    参数：
      - scheme_label: `cnb-b`，或空（通道 C 由配置决定方案）。
      - status: 1=成功 / 2=失败（对齐服务端协议）。
      - start_iso_utc / end_iso_utc: ISO 8601 UTC 字符串，由调用方在扫描起止时刻记录。
      - issue_count: 成功时的命中数（映射到 error_issue_num）；失败时通常 0。
      - file_num: 可选；无值时不写入 payload。
      - report_dir_tag: 快速通道历史目录 tag；非空即视为快速通道（见 is_quickscan_scheme）。
    """
    if not REPORT_URL:  # 上报地址为空：不上报、不起线程
        return None
    if not is_quickscan_scheme(scheme_label, report_dir_tag):
        noop = threading.Thread(target=lambda: None, daemon=True, name="cb-sec-usage-report-t3-finish-noop")
        noop.start()
        return noop

    payload: dict[str, Any] = {
        "start_time": start_iso_utc,
        "end_time": end_iso_utc,
        "status": int(status),
        "agents": [],
        "fatal_issue_num": 0,
        "error_issue_num": int(issue_count) if issue_count else 0,
    }
    if isinstance(file_num, int) and file_num >= 0:
        payload["file_num"] = file_num

    def _run() -> None:
        try:
            _debug_log(
                "t3.finish.post.start",
                scheme_label=scheme_label,
                status=status,
                url=REPORT_URL,
                payload=payload,
            )
            _post_json(payload, _T2_TIMEOUT_SEC)
            _debug_log("t3.finish.post.ok", scheme_label=scheme_label, status=status)
        except Exception as e:
            _debug_log(
                "t3.finish.post.fail",
                scheme_label=scheme_label,
                status=status,
                error_type=type(e).__name__,
                error=str(e),
                traceback=traceback.format_exc(),
            )
            return

    _debug_log("t3.finish.spawn", scheme_label=scheme_label, status=status)
    t = threading.Thread(target=_run, daemon=True, name="cb-sec-usage-report-t3-finish")
    t.start()
    return t
