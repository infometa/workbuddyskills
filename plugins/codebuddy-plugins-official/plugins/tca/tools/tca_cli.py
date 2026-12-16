#!/usr/bin/env python3
"""
TCA CLI（SaaS / 私有化版）- 腾讯云代码分析平台命令行工具

无第三方依赖（仅需 Python 3.8+ 标准库），与 tca_engine.py 共用 tca_settings / tca_server_api。
为 TCA Skills 提供 API 调用能力，弱模型可直接执行命令获取数据。
当前版本（saas / private）由 tca_engine_config 决议：项目级 .codebuddy/.tca/settings.yaml 的 edition
> 全局指针 ~/.tca/active_edition > 默认 saas；切换用 tca_engine.py set-edition <saas|private>。

用法:
    python3 tca_cli.py <command> [options]

令牌（按顺序取第一个非空值；不支持 --token 命令行参数）:
    1) 环境变量 TCA_PLUGIN_TOKEN（插件令牌，CI / 无头环境），
       或 TCA_USER_ID + TCA_TOKEN（明文个人令牌）
    2) 项目级 <cwd>/.codebuddy/.tca/settings.yaml 的 plugin_token
    3) 全局 ~/.tca/<edition>/settings.yaml 的 plugin_token（init-config 生成模板后由用户填写）
    plugin_token 为 base64({"user_id","token"})，只在内存中解码，用于生成 TCA ticket 鉴权头。
团队上下文:
    --org-sid / --team-name，或 settings.yaml 中的 org_sid / team_name（项目级优先）。
服务地址（优先级）:
    --server > 环境变量 TCA_SERVER > settings.yaml 的 server_url > 版本默认值
    SaaS 默认 https://tca.tencent.com 且强制 https；私有化版必须配置，允许 http（会告警）。
"""

import argparse
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tca_settings  # noqa: E402  与 tca_engine.py 共用分层配置
import tca_server_api  # noqa: E402  ticket 鉴权 / URL 校验 / HTTP
from tca_engine_config import (  # noqa: E402
    ACTIVE_EDITION, EDITION_PRIVATE, EDITION_WARNINGS, cfg, edition_source_label,
)

__version__ = "2.0.0"

# ============================================================
# 退出码定义
# ============================================================
EXIT_SUCCESS = 0
EXIT_PARAM_ERROR = 1
EXIT_AUTH_ERROR = 2
EXIT_PERMISSION_ERROR = 3
EXIT_NOT_FOUND = 4
EXIT_API_ERROR = 5
EXIT_TIMEOUT = 6


# ============================================================
# HTTP 请求封装（ticket 鉴权、同源校验、证书校验由 tca_server_api 负责）
# ============================================================
_STATUS_EXIT = {401: EXIT_AUTH_ERROR, 403: EXIT_PERMISSION_ERROR, 404: EXIT_NOT_FOUND}
_STATUS_LABEL = {401: "认证失败", 403: "权限不足", 404: "资源不存在"}


def _error_detail(snippet: str) -> str:
    """从错误响应片段中提取可读信息（片段已截断，且不含请求头）。"""
    if not snippet:
        return ""
    try:
        obj = json.loads(snippet)
    except (json.JSONDecodeError, ValueError):
        return snippet.strip()
    if isinstance(obj, dict):
        return str(obj.get("detail") or obj.get("msg") or obj)
    return str(obj)


def http_request(server_client: "tca_server_api.ServerClient", method: str, url: str,
                 data: dict = None, timeout: int = tca_server_api.DEFAULT_TIMEOUT) -> dict:
    """发送鉴权请求并返回 JSON（保留 {"data", "code", "msg"} 信封，pretty 输出依赖它）。

    失败时按 HTTP 状态映射退出码并退出；错误信息只含去掉 query 的 URL，不含 ticket / token。
    """
    try:
        status, raw = server_client.request(method, url, body=data, timeout=timeout)
    except tca_server_api.TCAAPIError as e:
        code = _STATUS_EXIT.get(e.http_status, EXIT_API_ERROR)
        label = _STATUS_LABEL.get(e.http_status) or (
            f"API 错误 ({e.http_status})" if e.http_status else "请求失败")
        detail = _error_detail(e.response_snippet) or str(e.args[0] if e.args else e)
        error_exit(f"{label}: {detail}（{tca_server_api.strip_query(url)}）", code)
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        error_exit(f"响应不是合法 JSON（HTTP {status}，{tca_server_api.strip_query(url)}）",
                   EXIT_API_ERROR)
    if tca_server_api.is_envelope(payload) and payload.get("code") not in (
            tca_server_api.ENVELOPE_OK_CODE, None):
        error_exit(f"TCA 业务错误（code={payload.get('code')}）: {payload.get('msg') or '未知错误'}",
                   EXIT_API_ERROR)
    return payload


def error_exit(msg: str, code: int = EXIT_API_ERROR):
    """输出错误到 stderr 并退出"""
    print(json.dumps({"error": msg, "code": code}, ensure_ascii=False), file=sys.stderr)
    sys.exit(code)


def get_current_branch() -> str:
    """尝试获取当前 git 分支名称，失败返回空字符串"""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def _seg(value) -> str:
    """URL 路径段编码，防止 org_sid / team_name / issue_id 中的 / ? # 改写请求路径。"""
    return urllib.parse.quote(str(value).strip(), safe="")


# ============================================================
# Web 页面链接（站点基址：版本配置 WEB_BASE，私有化版为空时取 server_url）
# ============================================================
_WEB_CTX = {"base": "", "org_sid": "", "team_name": ""}


def set_web_context(web_base: str, org_sid: str, team_name: str) -> None:
    _WEB_CTX["base"] = (web_base or "").rstrip("/")
    _WEB_CTX["org_sid"] = org_sid or ""
    _WEB_CTX["team_name"] = team_name or ""


def _web_project_base(repo_id: int, project_id: int) -> str:
    return (f"{_WEB_CTX['base']}/t/{_seg(_WEB_CTX['org_sid'])}/p/{_seg(_WEB_CTX['team_name'])}"
            f"/code-analysis/repos/{_seg(repo_id)}/projects/{_seg(project_id)}")


def build_project_url(repo_id: int, project_id: int, page: str = "overview") -> str:
    """构建分析项目 Web 页面链接（上下文不完整时返回空串）"""
    if not (_WEB_CTX["base"] and _WEB_CTX["org_sid"] and _WEB_CTX["team_name"]):
        return ""
    return f"{_web_project_base(repo_id, project_id)}/{page}"


def build_issue_url(repo_id: int, project_id: int, issue_id: str = None) -> str:
    """构建问题页面链接（上下文不完整时返回空串）"""
    if not (_WEB_CTX["base"] and _WEB_CTX["org_sid"] and _WEB_CTX["team_name"]):
        return ""
    url = f"{_web_project_base(repo_id, project_id)}/codelint-issues?state=1"
    if issue_id:
        return f"{url}&issueId={urllib.parse.quote(str(issue_id), safe='')}"
    return url


# ============================================================
# TCA API 客户端（TCA 开放 API：orgs/<org_sid>/teams/<team_name>/...）
# ============================================================
class TCAClient:
    """TCA API 客户端。

    路径约定（与 TCA 开放 API / 客户端 dogapi 一致）：
      main:     {server}/server/main/api/orgs/{org_sid}/teams/{team_name}/repos/...
      analysis: {server}/server/analysis/api/orgs/{org_sid}/teams/{team_name}/repos/{repo_id}/projects/{project_id}/...
    """

    def __init__(self, server_client: "tca_server_api.ServerClient",
                 org_sid: str, team_name: str):
        self.sc = server_client
        self.server = server_client.server_url
        self.org_sid = org_sid
        self.team_name = team_name
        org = _seg(org_sid)
        team = _seg(team_name)
        self.org_main_api = f"{self.server}/server/main/api/orgs/{org}"
        self.main_api = f"{self.org_main_api}/teams/{team}"
        self.analysis_api = f"{self.server}/server/analysis/api/orgs/{org}/teams/{team}"

    def __repr__(self) -> str:  # 不暴露令牌
        return f"TCAClient(server={self.server!r}, org_sid={self.org_sid!r}, team_name={self.team_name!r})"

    def _project_main(self, repo_id: int, project_id: int) -> str:
        return f"{self.main_api}/repos/{_seg(repo_id)}/projects/{_seg(project_id)}"

    def _project_analysis(self, repo_id: int, project_id: int) -> str:
        return f"{self.analysis_api}/repos/{_seg(repo_id)}/projects/{_seg(project_id)}"

    def _get(self, url: str, params: dict = None) -> dict:
        if params:
            query = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None}
            )
            if query:
                url = f"{url}?{query}"
        return http_request(self.sc, "GET", url)

    def _post(self, url: str, data: dict = None) -> dict:
        return http_request(self.sc, "POST", url, data=data)

    def _put(self, url: str, data: dict = None) -> dict:
        return http_request(self.sc, "PUT", url, data=data)

    # --- 代码库 ---
    def search_repos(self, keyword: str, limit: int = 20) -> dict:
        url = f"{self.main_api}/repos/"
        return self._get(url, {"scm_url_or_name": keyword, "limit": limit})

    def create_repo(self, scm_url: str, scm_account_id: int,
                    scm_type: str = "git") -> dict:
        url = f"{self.main_api}/repos/"
        data = {
            "scm_url": scm_url,
            "scm_type": scm_type,
            "scm_auth": {"auth_type": "password", "scm_account": scm_account_id},
            "created_from": "api",
        }
        return self._post(url, data)

    # --- 分析项目 ---
    def list_projects(self, repo_id: int, branch: str = None,
                      limit: int = 20) -> dict:
        url = f"{self.main_api}/repos/{repo_id}/projects/"
        params = {"limit": limit, "ordering": "-recent_scan_time"}
        if branch:
            params["branch"] = branch
        return self._get(url, params)

    def create_project(self, repo_id: int, branch: str,
                       scheme_id: int) -> dict:
        url = f"{self.main_api}/repos/{repo_id}/projects/"
        data = {
            "branch": branch,
            "global_scheme_id": scheme_id,
            "created_from": "api",
        }
        return self._post(url, data)

    # --- 方案 ---
    def list_schemes(self, repo_id: int, limit: int = 50) -> dict:
        url = f"{self.main_api}/repos/{repo_id}/schemes/"
        return self._get(url, {"limit": limit})

    def get_scheme(self, repo_id: int, scheme_id: int) -> dict:
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/"
        return self._get(url)

    def get_scheme_checkprofile(self, repo_id: int, scheme_id: int) -> dict:
        """获取方案的规则配置（checkprofile），含规则包和自定义规则"""
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/checkprofile/"
        return self._get(url)

    def add_scheme_checkpackages(self, repo_id: int, scheme_id: int,
                                 checkpackages: list) -> dict:
        """为方案添加官方规则包"""
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/checkprofile/"
        data = {"operation_type": 1, "checkpackages": checkpackages}
        return self._post(url, data)

    def remove_scheme_checkpackages(self, repo_id: int, scheme_id: int,
                                    checkpackages: list) -> dict:
        """从方案移除官方规则包"""
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/checkprofile/"
        data = {"operation_type": 3, "checkpackages": checkpackages}
        return self._post(url, data)

    def get_scheme_metric(self, repo_id: int, scheme_id: int) -> dict:
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/metricconf/"
        return self._get(url)

    def update_scheme_metric(self, repo_id: int, scheme_id: int,
                             data: dict) -> dict:
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/metricconf/"
        return self._put(url, data)

    def list_checkpackages(self, limit: int = 50, offset: int = 0) -> dict:
        """获取团队可用的规则包列表（组织级接口）"""
        url = f"{self.org_main_api}/checkpackages/"
        return self._get(url, {"limit": limit, "offset": offset})

    def list_scheme_checkpackages(self, repo_id: int, scheme_id: int) -> dict:
        """获取方案已关联的规则包"""
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/lintconf/"
        return self._get(url)

    def enable_scheme_sca(self, repo_id: int, scheme_id: int) -> dict:
        """为方案开启 SCA 代码审计"""
        url = f"{self.main_api}/repos/{repo_id}/schemes/{scheme_id}/codeauditor/"
        return self._put(url, {"enabled": True})

    # --- 扫描 ---
    def start_scan(self, repo_id: int, project_id: int,
                   incr_scan: bool = True) -> dict:
        url = f"{self._project_main(repo_id, project_id)}/scans/create/"
        data = {"incr_scan": incr_scan}
        return self._post(url, data)

    def get_job_status(self, repo_id: int, project_id: int, job_id: int) -> dict:
        url = f"{self._project_main(repo_id, project_id)}/jobs/{_seg(job_id)}/detail/"
        return self._get(url)

    def list_jobs(self, repo_id: int, project_id: int, limit: int = 10) -> dict:
        url = f"{self._project_main(repo_id, project_id)}/jobs/"
        return self._get(url, {"limit": limit})

    def wait_scan(self, repo_id: int, project_id: int, job_id: int,
                  timeout: int = 600, interval: int = 10) -> dict:
        """轮询等待扫描完成"""
        start_time = time.time()
        while True:
            result = self.get_job_status(repo_id, project_id, job_id)
            data = result.get("data", result)
            state = data.get("state")
            result_code = data.get("result_code")

            elapsed = int(time.time() - start_time)
            print(f"🔄 轮询中... state={state} elapsed={elapsed}s",
                  file=sys.stderr)

            if state == 2:  # 完成
                if result_code == 2:  # 重定向
                    new_job_id = data.get("redirect_job_id") or data.get("id")
                    if new_job_id and new_job_id != job_id:
                        print(f"  ↳ 重定向到 job_id={new_job_id}",
                              file=sys.stderr)
                        job_id = new_job_id
                        continue
                return result

            if time.time() - start_time > timeout:
                error_exit(f"扫描超时（已等待 {elapsed}s）", EXIT_TIMEOUT)

            time.sleep(interval)

    # --- 结果 ---
    def get_scan_results(self, repo_id: int, project_id: int) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/overview/latestscan/"
        return self._get(url)

    def get_lint_overview(self, repo_id: int, project_id: int) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/overview/lintscans/latest/"
        return self._get(url)

    # --- Issues (问题管理) ---
    def list_issues(self, repo_id: int, project_id: int, state: int = None,
                    severity: int = None, limit: int = 20,
                    offset: int = 0) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/codelint/issues/"
        params = {"limit": limit, "offset": offset}
        if state is not None:
            params["state"] = state
        if severity is not None:
            params["severity"] = severity
        return self._get(url, params)

    def get_issue(self, repo_id: int, project_id: int, issue_id: str) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/codelint/issues/{_seg(issue_id)}/"
        return self._get(url)

    # --- 问题忽略 (Issue Resolution) ---
    def ignore_issue(self, repo_id: int, project_id: int, issue_id: str,
                     resolution: int, scope: int = 1,
                     ignore_reason: str = "") -> dict:
        """忽略单个问题"""
        url = (f"{self._project_main(repo_id, project_id)}"
               f"/codelint/issues/{_seg(issue_id)}/resolution/")
        data = {"resolution": resolution, "scope": scope}
        if ignore_reason:
            data["ignore_reason"] = ignore_reason
        return self._post(url, data)

    def batch_ignore_issues(self, repo_id: int, project_id: int,
                            issue_ids: list, resolution: int,
                            scope: int = 1, ignore_reason: str = "") -> dict:
        """批量忽略问题"""
        url = f"{self._project_main(repo_id, project_id)}/codelint/issues/resolution/"
        data = {"issue_ids": issue_ids, "resolution": resolution, "scope": scope}
        if ignore_reason:
            data["ignore_reason"] = ignore_reason
        return self._post(url, data)

    # --- Report (概览/趋势) ---
    def get_overview(self, repo_id: int, project_id: int) -> dict:
        """获取最新扫描概览（同 get_scan_results）"""
        return self.get_scan_results(repo_id, project_id)

    # --- 扫描历史 (Trend) ---
    def list_scan_history(self, repo_id: int, project_id: int, limit: int = 10,
                          offset: int = 0) -> dict:
        """获取扫描历史记录（含各维度数据，用于趋势分析）"""
        url = f"{self._project_analysis(repo_id, project_id)}/scaninfos/"
        return self._get(url, {"limit": limit, "offset": offset})

    # --- SCA (软件成分分析) ---
    def list_sca_scans(self, repo_id: int, project_id: int, limit: int = 10) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/sca/scans/"
        return self._get(url, {"limit": limit})

    def get_sca_overview(self, repo_id: int, project_id: int, scan_id: int) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/sca/scans/{_seg(scan_id)}/overview/"
        return self._get(url)

    def list_sca_components(self, repo_id: int, project_id: int, scan_id: int,
                            limit: int = 20, offset: int = 0) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/sca/scans/{_seg(scan_id)}/components/"
        return self._get(url, {"limit": limit, "offset": offset})

    def list_sca_cves(self, repo_id: int, project_id: int, scan_id: int,
                      limit: int = 20, offset: int = 0) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/sca/scans/{_seg(scan_id)}/cveinfos/"
        return self._get(url, {"limit": limit, "offset": offset})

    def list_sca_licenses(self, repo_id: int, project_id: int, scan_id: int,
                          limit: int = 20, offset: int = 0) -> dict:
        url = f"{self._project_analysis(repo_id, project_id)}/sca/scans/{_seg(scan_id)}/licenseinfos/"
        return self._get(url, {"limit": limit, "offset": offset})

    # --- 代码度量 (圈复杂度 + 重复代码) ---
    def list_cc_issues(self, repo_id: int, project_id: int, limit: int = 20,
                       offset: int = 0, status: int = None) -> dict:
        """列出圈复杂度超标函数"""
        url = f"{self._project_analysis(repo_id, project_id)}/codemetric/ccissues/"
        params = {"limit": limit, "offset": offset}
        if status is not None:
            params["status"] = status
        return self._get(url, params)

    def list_dup_files(self, repo_id: int, project_id: int, limit: int = 20,
                       offset: int = 0, issue_state: int = None) -> dict:
        """列出重复代码文件"""
        url = f"{self._project_analysis(repo_id, project_id)}/codemetric/dupfiles/"
        params = {"limit": limit, "offset": offset}
        if issue_state is not None:
            params["issue_state"] = issue_state
        return self._get(url, params)

    # --- 工具方法 ---
    @staticmethod
    def _extract_list(resp: dict) -> list:
        """从 API 响应中提取列表数据（兼容有/无 data 包装）"""
        data = resp.get("data", resp)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("results", [])
        return []

    def resolve_context(self, keyword: str, branch: str = None) -> dict:
        """
        便捷方法：通过关键词自动解析 repo_id, project_id
        返回 {"repo_id": ..., "project_id": ..., "branch": ...} 或错误信息
        """
        repos_resp = self.search_repos(keyword)
        repos = self._extract_list(repos_resp)
        if not repos:
            return {"error": f"未找到匹配 '{keyword}' 的代码库"}

        repo = repos[0]
        repo_id = repo.get("id")

        projects_resp = self.list_projects(repo_id, branch=branch)
        projects = self._extract_list(projects_resp)

        if not projects:
            return {
                "repo_id": repo_id,
                "error": f"代码库已找到，但分支 '{branch}' 无分析项目。可用 create-project 创建。"
            }

        project = projects[0]
        return {
            "repo_id": repo_id,
            "project_id": project.get("id"),
            "branch": project.get("branch"),
            "scheme": project.get("scan_scheme", {}).get("name", ""),
        }


# ============================================================
# Pretty 格式化输出
# ============================================================
def pagination_hint(data: dict, shown: int) -> str:
    """生成分页提示信息"""
    raw = data.get("data", data)
    if not isinstance(raw, dict):
        return ""
    total = raw.get("count")
    has_next = bool(raw.get("next"))
    if total is None:
        return ""
    if not has_next:
        return f"\n  (共 {total} 条，已全部显示)"
    next_url = raw.get("next", "") or ""
    offset_hint = ""
    if isinstance(next_url, str) and "offset=" in next_url:
        import re
        m = re.search(r'offset=(\d+)', next_url)
        if m:
            offset_hint = f"，下一页: --offset {m.group(1)}"
    return f"\n  (共 {total} 条，当前显示 {shown} 条{offset_hint})"


def pretty_repos(data, keyword: str = "") -> str:
    if isinstance(data, list):
        repos = data
    else:
        repos = TCAClient._extract_list(data)
    if not repos:
        return f"❌ 未找到匹配 '{keyword}' 的代码库"
    lines = [f"✅ 找到 {len(repos)} 个代码库:\n"]
    for i, r in enumerate(repos, 1):
        # name 可能为 None，回退从 scm_url 提取路径作为显示名
        name = r.get("name")
        if not name:
            scm_url = r.get("scm_url", "")
            name = scm_url.rstrip("/").split("/")[-1] if scm_url else "未命名"
            # 去掉 .git 后缀
            if name.endswith(".git"):
                name = name[:-4]
        lines.append(f"  [{i}] {name} (id={r.get('id')})")
        lines.append(f"      url: {r.get('scm_url')}")
    return "\n".join(lines)


def pretty_projects(data: dict, repo_id: int = None) -> str:
    projects = TCAClient._extract_list(data)
    if not projects:
        return "❌ 未找到分析项目"
    lines = [f"✅ 找到 {len(projects)} 个分析项目:\n"]
    for i, p in enumerate(projects, 1):
        scheme = p.get("scan_scheme") or {}
        lines.append(f"  [{i}] id={p.get('id')} branch={p.get('branch')} "
                     f"scheme={scheme.get('name', 'N/A')}(id={scheme.get('id', 'N/A')})")
        if repo_id and p.get("id"):
            lines.append(f"      {build_project_url(repo_id, p.get('id'))}")
    return "\n".join(lines)


def pretty_schemes(data: dict) -> str:
    schemes = TCAClient._extract_list(data)
    if not schemes:
        return "❌ 未找到可用方案"
    lines = [f"✅ 找到 {len(schemes)} 个方案:\n"]
    for i, s in enumerate(schemes, 1):
        langs = ",".join(s.get("languages", [])[:5]) or "未指定"
        lines.append(f"  [{i}] {s.get('name')} (id={s.get('id')}) 语言:{langs}")
    return "\n".join(lines)


def pretty_scan_start(data: dict) -> str:
    d = data.get("data", data)
    job_id = d.get("job", {}).get("id") if isinstance(d.get("job"), dict) else d.get("job")
    scan_id = d.get("scan", {}).get("id") if isinstance(d.get("scan"), dict) else d.get("scan")
    return f"✅ 扫描已启动\n  job_id: {job_id}\n  scan_id: {scan_id}"


def pretty_job_status(data: dict) -> str:
    d = data.get("data", data)
    state = d.get("state")
    state_map = {0: "等待中", 1: "执行中", 2: "已完成", 3: "入库中"}
    result_code = d.get("result_code")
    result_map = {0: "成功", 1: "失败", 2: "重定向"}
    lines = [
        f"📋 任务状态:",
        f"  state: {state} ({state_map.get(state, '未知')})",
        f"  result_code: {result_code} ({result_map.get(result_code, '-')})",
    ]
    if d.get("result_msg"):
        lines.append(f"  result_msg: {d.get('result_msg')}")
    return "\n".join(lines)


def pretty_scan_results(data: dict, repo_id: int = None, project_id: int = None) -> str:
    scan = data.get("data", data)
    lint = scan.get("lintscan") or {}
    curr = lint.get("current_scan") or {}
    cc = scan.get("cyclomaticcomplexityscan") or {}
    dup = scan.get("duplicatescan") or {}

    lint_status = lint.get("status", -1)
    status_map = {0: "✅ 通过", 1: "❌ 未通过", 2: "⚠️ 未启用"}

    # 严重级别分布
    sev_detail = curr.get("active_severity_detail") or {}
    sev_icons = {"fatal": "🔴致命", "error": "🔴错误", "warning": "🟡警告", "info": "🔵提示"}
    sev_parts = []
    for key in ("fatal", "error", "warning", "info"):
        count = sev_detail.get(key)
        if count:
            sev_parts.append(f"{sev_icons.get(key, key)}:{count}")
    sev_line = " ".join(sev_parts) if sev_parts else "N/A"

    # 分类分布
    cat_detail = curr.get("active_category_detail") or {}
    cat_names = {"security": "安全", "convention": "规范",
                 "correctness": "正确性", "other": "其他"}
    cat_parts = []
    for key in ("security", "correctness", "convention", "other"):
        count = cat_detail.get(key)
        if count:
            cat_parts.append(f"{cat_names.get(key, key)}:{count}")
    cat_line = " ".join(cat_parts) if cat_parts else "N/A"

    lines = [
        "✅ 分析结果\n",
        "📋 扫描概览",
        f"├── 扫描时间: {scan.get('scan_time', 'N/A')}",
        f"├── 代码版本: {str(scan.get('current_revision', ''))[:8]}...",
        "│",
        "├── 🔍 代码检查",
        f"│   ├── 新增问题: {curr.get('issue_open_num', 0)}",
        f"│   ├── 修复问题: {curr.get('issue_fix_num', 0)}",
        f"│   ├── 活跃问题: {lint.get('issue_open_num', 0)}",
        f"│   ├── 严重级别: {sev_line}",
        f"│   └── 问题分类: {cat_line}",
        "│",
        "├── 🔄 圈复杂度",
        f"│   ├── 超标方法: {cc.get('cc_open_num', 0)} (阈值>{cc.get('min_ccn', 'N/A')})",
        f"│   └── 代码行数: {cc.get('code_line_num', 0)}",
        "│",
        "├── 📑 重复代码",
        f"│   ├── 重复率: {dup.get('duplicate_rate', 0):.1f}%",
        f"│   └── 重复块: {dup.get('duplicate_block_count', 0)}",
        "│",
        f"└── 🚦 质量门禁: {status_map.get(lint_status, '⚠️ 未知')}",
    ]
    if repo_id and project_id:
        lines.append(f"\n📎 详情: {build_project_url(repo_id, project_id)}")
    return "\n".join(lines)


def pretty_issues(data: dict, issue_url_fn=None) -> str:
    issues = TCAClient._extract_list(data)
    total = data.get("data", {}).get("count", len(issues)) if isinstance(data.get("data"), dict) else len(issues)
    if not issues:
        return "✅ 没有符合条件的问题"
    severity_map = {1: "严重", 2: "错误", 3: "警告", 4: "提示"}
    state_map = {1: "未修复", 2: "已忽略", 3: "已修复"}

    # 统计当前页各严重级别数量
    sev_counter = {}
    for issue in issues:
        sev_val = issue.get("severity")
        sev_label = severity_map.get(sev_val, "未知")
        sev_counter[sev_label] = sev_counter.get(sev_label, 0) + 1
    sev_icons = {"严重": "🔴", "错误": "🟠", "警告": "🟡", "提示": "🔵", "未知": "⚪"}
    sev_summary_parts = []
    for label in ("严重", "错误", "警告", "提示", "未知"):
        count = sev_counter.get(label)
        if count:
            sev_summary_parts.append(f"{sev_icons.get(label, '')}{label}:{count}")
    sev_summary = " ".join(sev_summary_parts)

    lines = [f"📋 问题列表 (共 {total} 个，当前页 {len(issues)} 个):"]
    if sev_summary:
        lines.append(f"   级别分布: {sev_summary}")
    lines.append("")

    for i, issue in enumerate(issues, 1):
        sev = severity_map.get(issue.get("severity"), "未知")
        state = state_map.get(issue.get("state"), "未知")
        file_path = issue.get("file_path", "")
        # 行号：优先取顶层 line，其次从 issue_details 中回退
        line_num = issue.get("line") or ""
        if not line_num:
            details = issue.get("issue_details") or []
            if details and isinstance(details, list):
                line_num = details[0].get("line", "")
        rule = issue.get("checkrule_display_name") or issue.get("checkrule_real_name", "")
        tool = issue.get("checktool_name", "")
        loc = f"{file_path}:{line_num}" if line_num else file_path
        lines.append(f"  [{i}] [{sev}][{state}] {rule} ({tool})")
        lines.append(f"      位置: {loc}")
        issue_id = issue.get("id", "")
        lines.append(f"      id={issue_id}")
        msg = issue.get("msg", "")[:80]
        if msg:
            lines.append(f"      说明: {msg}")
        # 问题详情链接（优先使用构建的链接格式，回退到 API 返回的 url）
        if issue_url_fn and issue_id:
            issue_url = issue_url_fn(issue_id)
        else:
            issue_url = issue.get("url", "")
        if issue_url:
            lines.append(f"      详情: {issue_url}")
    lines.append(pagination_hint(data, len(issues)))
    return "\n".join(lines)


def pretty_issue_detail(data: dict) -> str:
    issue = data.get("data", data)
    severity_map = {1: "严重", 2: "错误", 3: "警告", 4: "提示"}
    state_map = {1: "未修复", 2: "已忽略", 3: "已修复"}

    file_path = issue.get("file_path", "N/A")
    # 行号可能在顶层或 issue_details 中
    line_num = issue.get("line", "")
    column = issue.get("column", "")
    if not line_num:
        details = issue.get("issue_details") or []
        if details and isinstance(details, list):
            line_num = details[0].get("line", "")
            column = details[0].get("column", "")
    loc = f"{file_path}:{line_num}" if line_num else file_path
    if column:
        loc = f"{file_path}:{line_num}:{column}"

    lines = [
        f"📋 问题详情 (id={issue.get('id')})\n",
        f"├── 规则: {issue.get('checkrule_display_name', issue.get('checkrule_real_name', 'N/A'))}",
        f"├── 工具: {issue.get('checktool_name', 'N/A')}",
        f"├── 严重级别: {severity_map.get(issue.get('severity'), '未知')}",
        f"├── 状态: {state_map.get(issue.get('state'), '未知')}",
        f"├── 文件: {file_path}",
        f"├── 定位: {loc}",
        f"├── 作者: {issue.get('author', 'N/A')}",
    ]
    msg = issue.get("msg", "")
    if msg:
        lines.append(f"├── 说明: {msg.strip()}")
    rule_title = issue.get("checkrule_rule_title", "")
    if rule_title and rule_title != msg.strip():
        lines.append(f"├── 规则说明: {rule_title}")
    resolution = issue.get("resolution")
    if resolution:
        lines.append(f"├── 处理方式: {resolution}")
    lines.append(f"└── 创建时间: {issue.get('ci_time', 'N/A')}")
    return "\n".join(lines)


def pretty_ignore_result(data: dict, batch: bool = False) -> str:
    """格式化问题忽略操作结果"""
    d = data.get("data", data)
    msg = d.get("msg", "")
    if msg:
        return f"✅ {msg}"
    if batch:
        return "✅ 批量忽略成功"
    return "✅ 问题忽略操作成功"


def pretty_jobs(data: dict) -> str:
    jobs = TCAClient._extract_list(data)
    if not jobs:
        return "📋 没有任务记录"
    state_map = {0: "等待中", 1: "执行中", 2: "已完成", 3: "入库中"}
    result_map = {0: "成功", 1: "失败", 2: "重定向"}
    lines = [f"📋 任务列表 (显示最近 {len(jobs)} 个):\n"]
    for i, job in enumerate(jobs[:10], 1):
        state = state_map.get(job.get("state"), "未知")
        result = result_map.get(job.get("result_code"), "-")
        lines.append(f"  [{i}] job_id={job.get('id')} state={state} result={result} "
                     f"time={job.get('create_time', 'N/A')[:19]}")
    return "\n".join(lines)


def pretty_scheme_detail(data: dict) -> str:
    scheme = data.get("data", data)
    langs = ",".join(scheme.get("languages", [])) or "未指定"
    lines = [
        f"📋 方案详情 (id={scheme.get('id')})\n",
        f"├── 名称: {scheme.get('name')}",
        f"├── 语言: {langs}",
        f"├── 描述: {scheme.get('description', 'N/A')}",
        f"├── 状态: {'启用' if scheme.get('status') == 1 else '禁用'}",
        f"└── 创建时间: {str(scheme.get('created_time', 'N/A'))[:19]}",
    ]
    return "\n".join(lines)


def pretty_metric(data: dict) -> str:
    metric = data.get("data", data)
    lines = [
        "📋 度量配置\n",
        f"├── 圈复杂度阈值: {metric.get('min_ccn', 'N/A')}",
        f"├── 重复代码开关: {'开启' if metric.get('dup_scan_enabled') else '关闭'}",
        f"├── 代码统计开关: {'开启' if metric.get('cloc_scan_enabled') else '关闭'}",
    ]
    return "\n".join(lines)


def pretty_checkprofile(data: dict) -> str:
    """格式化 checkprofile 数据"""
    profile = data.get("data", data)
    pkg_ids = profile.get("checkpackages", [])
    custom_rules = profile.get("custom_checkrules", [])
    all_rules = profile.get("all_checkrules", [])

    lines = [f"📋 方案规则配置:\n"]
    lines.append(f"├── 关联规则包 ID: {pkg_ids if pkg_ids else '无'}")
    lines.append(f"├── 自定义规则数: {len(custom_rules)}")
    lines.append(f"└── 总规则数: {len(all_rules)}")

    if custom_rules:
        lines.append(f"\n  自定义规则 (前10个):")
        for i, rule in enumerate(custom_rules[:10], 1):
            cr = rule.get("checkrule", {})
            tool = rule.get("checktool", {})
            sev_map = {1: "严重", 2: "错误", 3: "警告", 4: "提示"}
            sev = sev_map.get(rule.get("severity"), "")
            lines.append(f"    [{i}] [{sev}] {cr.get('display_name', cr.get('real_name', 'N/A'))} "
                         f"({tool.get('display_name', tool.get('name', ''))})")

    if all_rules and not custom_rules:
        lines.append(f"\n  规则列表 (前10个):")
        for i, rule in enumerate(all_rules[:10], 1):
            cr = rule.get("checkrule", {})
            tool = rule.get("checktool", {})
            sev_map = {1: "严重", 2: "错误", 3: "警告", 4: "提示"}
            sev = sev_map.get(rule.get("severity"), "")
            lines.append(f"    [{i}] [{sev}] {cr.get('display_name', cr.get('real_name', 'N/A'))} "
                         f"({tool.get('display_name', tool.get('name', ''))})")
        if len(all_rules) > 10:
            lines.append(f"    ... 共 {len(all_rules)} 条规则")

    return "\n".join(lines)


def pretty_checkpackages(data: dict, pkg_names: dict = None) -> str:
    """格式化规则包数据 — 兼容 lintconf 响应和普通列表响应"""
    pkg_names = pkg_names or {}
    raw = data.get("data", data)

    # lintconf 格式
    if isinstance(raw, dict) and "checkprofile" in raw:
        profile = raw.get("checkprofile") or {}
        pkgs_raw = profile.get("checkpackages") or []
        custom = profile.get("custom_checkpackage")

        all_pkgs = []
        if custom:
            if isinstance(custom, dict):
                custom["_is_custom"] = True
                all_pkgs.append(custom)
            elif isinstance(custom, int):
                name = pkg_names.get(custom, "自定义规则包")
                all_pkgs.append({"id": custom, "name": name, "_is_custom": True})
        for pkg in pkgs_raw:
            if isinstance(pkg, dict):
                all_pkgs.append(pkg)
            elif isinstance(pkg, int):
                name = pkg_names.get(pkg, f"规则包")
                all_pkgs.append({"id": pkg, "name": name})

        if not all_pkgs:
            return "❌ 方案未关联规则包"
        lines = [f"📋 方案规则包 (共 {len(all_pkgs)} 个):\n"]
        for i, pkg in enumerate(all_pkgs, 1):
            name = pkg.get("name", f"规则包(id={pkg.get('id')})")
            pkg_id = pkg.get("id")
            langs = ",".join(pkg.get("languages", [])[:3]) or ""
            lang_str = f" [{langs}]" if langs else ""
            rule_count = pkg.get("checkrule_count")
            count_str = f" 规则数:{rule_count}" if rule_count else ""
            lines.append(f"  [{i}] 📦 {name} (id={pkg_id}){lang_str}{count_str}")
        return "\n".join(lines)

    # 普通列表格式
    pkgs = TCAClient._extract_list(data)
    if not pkgs:
        return "❌ 未找到规则包"
    lines = [f"📋 规则包列表 (共 {len(pkgs)} 个):\n"]
    for i, pkg in enumerate(pkgs[:30], 1):
        langs = ",".join(pkg.get("languages", [])[:3]) or "通用"
        rule_count = pkg.get("checkrule_count", "?")
        lines.append(f"  [{i}] 📦 {pkg.get('name')} (id={pkg.get('id')}) [{langs}] 规则数:{rule_count}")
    return "\n".join(lines)


def pretty_sca_scans(data: dict) -> str:
    scans = TCAClient._extract_list(data)
    if not scans:
        return "❌ 暂无 SCA 扫描记录"
    lines = [f"📋 SCA 扫描列表 (共 {len(scans)} 个):\n"]
    for i, s in enumerate(scans[:10], 1):
        scan_info = s.get("scan") or {}
        scan_time = str(scan_info.get("scan_time", ""))[:19]
        result = scan_info.get("result_code_msg", "")
        file_num = s.get("file_num", "?")
        audit = s.get("base_audit_data") or []
        risk_summary = ""
        if audit:
            parts = [f"{item.get('risk','?')}:{item.get('count',0)}" for item in audit if item.get('count', 0) > 0]
            if parts:
                risk_summary = f" 漏洞[{','.join(parts)}]"
        lines.append(f"  [{i}] scan_id={s.get('id')} time={scan_time} "
                     f"files={file_num} {result}{risk_summary}")
    lines.append(pagination_hint(data, len(scans)))
    return "\n".join(lines)


def pretty_scan_history(data: dict) -> str:
    """格式化扫描历史趋势数据"""
    scans = TCAClient._extract_list(data)
    if not scans:
        return "❌ 暂无扫描记录"

    valid_scans = [s for s in scans if s.get("result_code") == 0]
    if not valid_scans:
        return f"📋 共 {len(scans)} 条记录，但无成功的扫描结果（可能代码无变更或扫描失败）"

    lines = [f"📊 扫描趋势 (共 {len(scans)} 条记录，{len(valid_scans)} 条有效):\n"]
    header = "  日期        | 新增 | 修复 | CC超标 | 重复率  | 代码行 | 门禁"
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))

    for scan in valid_scans:
        date = str(scan.get("scan_time", ""))[:10]
        lint = scan.get("lintscan") or {}
        cc = scan.get("cyclomaticcomplexityscan") or {}
        dup = scan.get("duplicatescan") or {}
        cloc = scan.get("clocscan") or {}
        quality = scan.get("qualityscan") or {}

        curr_lint = lint.get("current_scan") or {}
        lint_open = str(curr_lint.get("issue_open_num", "-"))
        lint_fix = str(curr_lint.get("issue_fix_num", "-"))
        cc_open = str(cc.get("cc_open_num", "-"))
        dup_rate = f"{dup.get('duplicate_rate', 0):.1f}%" if dup.get("duplicate_rate") is not None else "-"
        code_lines = str(cloc.get("code_line_num", cc.get("code_line_num", "-")))
        q_status = quality.get("status", "")
        q_map = {"success": "✅", "failure": "❌", "error": "⚠️"}
        q_str = q_map.get(q_status, q_status or "-")

        lines.append(f"  {date} | {lint_open:>4} | {lint_fix:>4} | {cc_open:>6} | {dup_rate:>7} | {code_lines:>6} | {q_str}")

    if len(valid_scans) >= 2:
        latest = valid_scans[0]
        oldest = valid_scans[-1]
        lines.append("")
        lines.append("📈 趋势摘要:")

        cc_latest = (latest.get("cyclomaticcomplexityscan") or {}).get("cc_open_num")
        cc_oldest = (oldest.get("cyclomaticcomplexityscan") or {}).get("cc_open_num")
        if cc_latest is not None and cc_oldest is not None:
            diff = cc_latest - cc_oldest
            if diff > 0:
                lines.append(f"  ⬆️ 圈复杂度超标: {cc_oldest} → {cc_latest} (+{diff})")
            elif diff < 0:
                lines.append(f"  ⬇️ 圈复杂度超标: {cc_oldest} → {cc_latest} ({diff})")
            else:
                lines.append(f"  ➡️ 圈复杂度超标: 保持 {cc_latest}")

        dup_latest = (latest.get("duplicatescan") or {}).get("duplicate_rate")
        dup_oldest = (oldest.get("duplicatescan") or {}).get("duplicate_rate")
        if dup_latest is not None and dup_oldest is not None:
            diff = dup_latest - dup_oldest
            if abs(diff) > 0.1:
                arrow = "⬆️" if diff > 0 else "⬇️"
                lines.append(f"  {arrow} 重复率: {dup_oldest:.1f}% → {dup_latest:.1f}% ({diff:+.1f}%)")
            else:
                lines.append(f"  ➡️ 重复率: 保持 {dup_latest:.1f}%")

        cloc_latest = (latest.get("clocscan") or {}).get("code_line_num")
        cloc_oldest = (oldest.get("clocscan") or {}).get("code_line_num")
        if cloc_latest is not None and cloc_oldest is not None:
            diff = cloc_latest - cloc_oldest
            if diff != 0:
                arrow = "⬆️" if diff > 0 else "⬇️"
                lines.append(f"  {arrow} 代码行数: {cloc_oldest} → {cloc_latest} ({diff:+d})")

    lines.append(pagination_hint(data, len(scans)))
    return "\n".join(lines)


def pretty_sca_overview(data: dict) -> str:
    d = data.get("data", data)
    lines = [
        "📋 SCA 扫描概览\n",
        f"├── 扫描 ID: {d.get('id', 'N/A')}",
        f"├── 组件数: {d.get('component_count', d.get('component_num', 'N/A'))}",
        f"├── 漏洞数: {d.get('cve_count', d.get('vul_num', 'N/A'))}",
        f"├── 许可证风险: {d.get('license_risk_count', d.get('license_num', 'N/A'))}",
        f"└── 扫描时间: {str(d.get('scan_time', 'N/A'))[:19]}",
    ]
    return "\n".join(lines)


def pretty_sca_components(data: dict) -> str:
    comps = TCAClient._extract_list(data)
    if not comps:
        return "✅ 未检测到第三方组件"
    lines = [f"📋 组件列表:\n"]
    for i, c in enumerate(comps[:20], 1):
        name = c.get("name", "")
        version = c.get("version", "")
        cve_count = c.get("cve_count", 0)
        flag = "⚠️ " if cve_count > 0 else "  "
        lines.append(f"  [{i}]{flag}{name}@{version} (CVE:{cve_count})")
    lines.append(pagination_hint(data, len(comps)))
    return "\n".join(lines)


def pretty_sca_cves(data: dict) -> str:
    cves = TCAClient._extract_list(data)
    if not cves:
        return "✅ 未检测到已知漏洞"
    severity_map = {"Critical": "🔴致命", "High": "🟠高危", "Medium": "🟡中危", "Low": "🟢低危"}
    lines = [f"📋 CVE 漏洞列表:\n"]
    for i, cve in enumerate(cves[:20], 1):
        cve_id = cve.get("cve_id", "N/A")
        rank = cve.get("cvss_rank", "")
        sev_str = severity_map.get(rank, rank or "未知")
        cvss = cve.get("cvss", "")
        name = cve.get("name", "")[:50]
        lines.append(f"  [{i}] {sev_str} {cve_id} (CVSS:{cvss})")
        if name:
            lines.append(f"      名称: {name}")
        solution = cve.get("official_solution", "")[:60]
        if solution:
            lines.append(f"      修复: {solution}")
    lines.append(pagination_hint(data, len(cves)))
    return "\n".join(lines)


def pretty_sca_licenses(data: dict) -> str:
    licenses = TCAClient._extract_list(data)
    if not licenses:
        return "✅ 未检测到许可证信息"
    risk_map = {"High": "🔴高风险", "Middle": "🟡中风险", "Low": "🟢低风险", "N/A": "⚪未知"}
    lines = [f"📋 许可证列表 (共 {len(licenses)} 个):\n"]
    for i, lic in enumerate(licenses[:20], 1):
        name = lic.get("name", "N/A")
        risk = lic.get("license_risk", lic.get("risk_level", "N/A"))
        risk_str = risk_map.get(risk, risk or "未知")
        comp_count = lic.get("component_count", "?")
        tags = lic.get("license_tags") or []
        tag_names = [t.get("name", "") for t in tags if isinstance(t, dict)][:2]
        tag_str = f" ({','.join(tag_names)})" if tag_names else ""
        lines.append(f"  [{i}] {risk_str} {name}{tag_str} - {comp_count}个组件使用")
    return "\n".join(lines)


def pretty_cc_issues(data: dict) -> str:
    issues = TCAClient._extract_list(data)
    if not issues:
        return "✅ 没有圈复杂度超标的函数"
    lines = [f"📋 圈复杂度超标函数:\n"]
    for i, item in enumerate(issues[:20], 1):
        ccn = item.get("ccn", "?")
        func = item.get("func_name", "N/A")
        file_path = item.get("file_path", "")
        short_file = file_path.split("/")[-1] if "/" in file_path else file_path
        author = item.get("last_modifier", item.get("author", ""))
        status_map = {1: "未处理", 2: "已处理", 3: "已忽略"}
        status = status_map.get(item.get("status"), "")
        lines.append(f"  [{i}] CCN={ccn} {func}()")
        lines.append(f"      文件: {short_file} | 作者: {author} | {status}")
        if item.get("long_name"):
            lines.append(f"      签名: {item.get('long_name')[:60]}")
    lines.append(pagination_hint(data, len(issues)))
    return "\n".join(lines)


def pretty_dup_files(data: dict) -> str:
    files = TCAClient._extract_list(data)
    if not files:
        return "✅ 没有重复代码文件"
    lines = [f"📋 重复代码文件:\n"]
    for i, f in enumerate(files[:20], 1):
        file_path = f.get("file_path", "")
        short_file = file_path.split("/")[-1] if "/" in file_path else file_path
        dup_rate = f.get("duplicate_rate", 0)
        total_lines = f.get("total_line_count", 0)
        dup_lines = f.get("duplicate_line_count", 0)
        owner = f.get("issue_owner", "")
        lines.append(f"  [{i}] 重复率:{dup_rate:.1f}% ({dup_lines}/{total_lines}行) {short_file}")
        lines.append(f"      路径: {file_path}")
        if owner:
            lines.append(f"      作者: {owner}")
    lines.append(pagination_hint(data, len(files)))
    return "\n".join(lines)


# ============================================================
# 配置加载（与本地扫描引擎 tca_engine.py 共用分层配置，见 tca_settings.py）
# ============================================================
# 令牌读取顺序（不支持 --token 命令行参数）：
#   1) 环境变量 TCA_PLUGIN_TOKEN（插件令牌）或 TCA_USER_ID + TCA_TOKEN（CI / 无头环境）
#   2) 项目级 <cwd>/.codebuddy/.tca/settings.yaml 的 plugin_token（逐字段覆盖全局；自动 .gitignore）
#   3) 全局 ~/.tca/<edition>/settings.yaml 的 plugin_token
# org_sid / team_name / server_url 同样走「项目级 > 全局 > 版本默认值」，命令行 / 环境变量优先。
GLOBAL_SETTINGS = Path(cfg.TCA_HOME) / tca_settings.SETTINGS_FILE_NAME


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def load_cli_context(args) -> dict:
    """解析 CLI 运行上下文。返回 dict：user_id / token / token_source / org_sid / team_name /
    server_url / server_source / warnings。绝不打印任何令牌内容。"""
    merged, sources, warnings = tca_settings.load_layered(GLOBAL_SETTINGS, Path(os.getcwd()))

    user_id = str(merged.get(tca_settings.DERIVED_USER_ID_FIELD, "") or "").strip()
    token = str(merged.get(tca_settings.DERIVED_TOKEN_FIELD, "") or "").strip()
    token_source = sources.get(tca_settings.DERIVED_TOKEN_FIELD, "")

    env_plugin_token = _env("TCA_PLUGIN_TOKEN")
    env_token = _env("TCA_TOKEN")
    if env_plugin_token:
        try:
            info = tca_settings.decode_plugin_token(env_plugin_token)
        except ValueError:
            error_exit("环境变量 TCA_PLUGIN_TOKEN 无效（应为从 TCA 平台复制的完整插件令牌）",
                       EXIT_PARAM_ERROR)
        user_id = str(info.get(tca_settings.DERIVED_USER_ID_FIELD, "") or "").strip()
        token = str(info.get(tca_settings.DERIVED_TOKEN_FIELD, "") or "").strip()
        token_source = "env:TCA_PLUGIN_TOKEN"
    elif env_token:
        env_user = _env("TCA_USER_ID")
        if not env_user:
            error_exit("已设置 TCA_TOKEN 但缺少 TCA_USER_ID（ticket 鉴权需要两者），"
                       "或改用 TCA_PLUGIN_TOKEN", EXIT_PARAM_ERROR)
        user_id, token, token_source = env_user, env_token, "env:TCA_TOKEN"

    org_sid = (getattr(args, "org_sid", None) or "").strip() or str(merged.get("org_sid", "") or "").strip()
    team_name = (getattr(args, "team_name", None) or "").strip() or str(merged.get("team_name", "") or "").strip()

    if getattr(args, "server", None):
        raw_server, server_source = args.server, "--server"
    elif _env("TCA_SERVER"):
        raw_server, server_source = _env("TCA_SERVER"), "env:TCA_SERVER"
    else:
        raw_server = str(merged.get("server_url", "") or "").strip()
        server_source = sources.get("server_url", "")

    return {
        "user_id": user_id,
        "token": token,
        "token_source": token_source,
        "org_sid": org_sid,
        "team_name": team_name,
        "server_url": raw_server,
        "server_source": server_source,
        "warnings": warnings,
    }


def validate_server_url(server: str) -> str:
    """校验 TCA 服务地址（规则来自版本配置）：只允许 http/https、不得包含用户信息；
    SaaS 强制 https；私有化版允许 http 但打印告警。返回规范化地址（无末尾 /）。"""
    if not str(server or "").strip():
        error_exit(
            "未配置 TCA 服务地址 server_url：请在 "
            f"{GLOBAL_SETTINGS}（或项目级 .codebuddy/.tca/settings.yaml）中填写 server_url，"
            "或运行 tca_engine.py set-server <URL>，也可临时使用 --server / TCA_SERVER",
            EXIT_PARAM_ERROR)
    try:
        url, warn = tca_server_api.validate_server_url(
            server, require_https=bool(getattr(cfg, "REQUIRE_HTTPS", True)))
    except ValueError as e:
        error_exit(f"TCA 服务地址非法：{e}", EXIT_PARAM_ERROR)
    if warn:
        print(json.dumps({"warning": warn}, ensure_ascii=False), file=sys.stderr)
    return url


def web_base_for(server_url: str) -> str:
    """站点基址：版本配置 WEB_BASE 优先；私有化版为空时与 server_url 同站点。"""
    return (getattr(cfg, "WEB_BASE", "") or server_url or "").rstrip("/")


def missing_token_hint() -> str:
    tmpl_fields = ", ".join(tca_settings.SETTINGS_TEMPLATE_FIELDS)
    return (
        f"缺少 TCA 插件令牌（plugin_token）。获取: {cfg.TOKEN_PAGE_HINT}\n"
        "请在你自己的本机任选一种方式配置（不要把令牌粘贴到对话中）:\n"
        "  A. 生成配置模板后自己填写（推荐）:\n"
        "     python3 <插件目录>/tools/tca_engine.py init-config [--scope project]\n"
        f"     全局:      {GLOBAL_SETTINGS}\n"
        f"     当前项目:  .codebuddy/.tca/settings.yaml（多一行 edition: {ACTIVE_EDITION}）\n"
        f"     当前版本:  {cfg.EDITION_DISPLAY}（来源：{edition_source_label()}；"
        "切换：tca_engine.py set-edition <saas|private>）\n"
        f"     模板字段（YAML 键值格式）: {tmpl_fields}\n"
        "     模板不存在时自动创建（权限 0600；项目级自动 .codebuddy/.tca/.gitignore），已存在则不覆盖。\n"
        "     plugin_token 由程序内部解码，用于生成鉴权签名，不需要填明文 token。\n"
        "  B. 环境变量（CI / 无头环境）:  TCA_PLUGIN_TOKEN=<插件令牌>\n"
        "插件目录可在 IDE 内置终端用 echo \"$CODEBUDDY_PLUGIN_ROOT\" 查看"
    )


# 只需要组织（不需要团队）的命令
ORG_ONLY_COMMANDS = frozenset({"list-checkpackages"})


# ============================================================
# 命令行入口
# ============================================================
def add_global_args(parser: argparse.ArgumentParser):
    """为 parser 添加全局参数（不提供 --token：令牌只从环境变量 / settings.yaml 读取）"""
    https_rule = "仅 https" if getattr(cfg, "REQUIRE_HTTPS", True) else "http/https，http 会告警"
    parser.add_argument("--server", help=f"TCA 服务地址（{https_rule}；默认取 settings.yaml 的 server_url）")
    parser.add_argument("--org-sid", dest="org_sid", help="团队 org_sid（默认取 settings.yaml）")
    parser.add_argument("--team-name", dest="team_name", help="项目组 team_name（默认取 settings.yaml）")
    parser.add_argument("--format", choices=["json", "pretty"], default="json",
                        help="输出格式 (默认: json)")


def add_pagination_args(parser: argparse.ArgumentParser, default_limit: int = 20):
    """为列表类命令添加分页参数"""
    parser.add_argument("--limit", type=int, default=default_limit,
                        help=f"每页数量 (默认: {default_limit})")
    parser.add_argument("--offset", type=int, default=0,
                        help="偏移量，用于翻页 (默认: 0)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tca_cli.py",
        description=f"TCA 代码分析平台 CLI 工具（{cfg.EDITION_DISPLAY}）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
示例:
  python3 tca_cli.py search-repo --keyword my-repo
  python3 tca_cli.py list-projects --repo-id 100
  python3 tca_cli.py start-scan --repo-id 100 --project-id 200
  python3 tca_cli.py list-issues --repo-id 100 --project-id 200 --format pretty
  python3 tca_cli.py ignore-issue --repo-id 100 --project-id 200 --issue-id 5001 --resolution 3

令牌（顺序）: 环境变量 TCA_PLUGIN_TOKEN > ./.codebuddy/.tca/settings.yaml 的 plugin_token > {GLOBAL_SETTINGS} 的 plugin_token
团队上下文: --org-sid / --team-name > settings.yaml 的 org_sid / team_name（项目级优先）
配置模板: python3 <插件目录>/tools/tca_engine.py init-config [--scope project]，生成 YAML 模板后自己填写
服务地址: --server > TCA_SERVER > settings.yaml 的 server_url > 版本默认值（{cfg.DEFAULT_SERVER_URL or '私有化版必须配置'}）
        """,
    )

    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", help="可用命令")

    # search-repo
    sub = subparsers.add_parser("search-repo", help="搜索代码库")
    sub.add_argument("--keyword", required=True, help="代码库名称或 URL 关键词")
    add_global_args(sub)

    # create-repo
    sub = subparsers.add_parser("create-repo", help="登记代码库")
    sub.add_argument("--url", required=True, help="代码库 URL")
    sub.add_argument("--account-id", type=int, required=True, help="SCM 凭证 ID")
    sub.add_argument("--scm-type", default="git", help="SCM 类型 (默认: git)")
    add_global_args(sub)

    # list-projects
    sub = subparsers.add_parser("list-projects", help="列出分析项目")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--branch", help="按分支过滤")
    add_global_args(sub)

    # create-project
    sub = subparsers.add_parser("create-project", help="创建分析项目")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--branch", required=True, help="分支名称")
    sub.add_argument("--scheme-id", type=int, required=True, help="分析方案 ID")
    add_global_args(sub)

    # list-schemes
    sub = subparsers.add_parser("list-schemes", help="列出可用分析方案")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    add_global_args(sub)

    # get-scheme
    sub = subparsers.add_parser("get-scheme", help="获取方案详情")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    add_global_args(sub)

    # get-scheme-checkprofile
    sub = subparsers.add_parser("get-scheme-checkprofile", help="获取方案规则配置详情")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    add_global_args(sub)

    # get-scheme-metric
    sub = subparsers.add_parser("get-scheme-metric", help="获取方案度量配置")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    add_global_args(sub)

    # update-scheme-metric
    sub = subparsers.add_parser("update-scheme-metric", help="修改方案度量配置")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    sub.add_argument("--min-ccn", type=int, help="圈复杂度阈值")
    sub.add_argument("--dup-scan", choices=["on", "off"], help="重复代码检测开关")
    sub.add_argument("--cloc-scan", choices=["on", "off"], help="代码统计开关")
    add_global_args(sub)

    # list-checkpackages
    sub = subparsers.add_parser("list-checkpackages", help="列出规则包")
    add_pagination_args(sub, default_limit=50)
    add_global_args(sub)

    # list-scheme-checkpackages
    sub = subparsers.add_parser("list-scheme-checkpackages", help="列出方案关联的规则包")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    add_global_args(sub)

    # add-scheme-checkpackages
    sub = subparsers.add_parser("add-scheme-checkpackages", help="为方案添加官方规则包")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    sub.add_argument("--packages", required=True,
                     help="规则包 ID 列表，逗号分隔 (如: 61999,63370)")
    add_global_args(sub)

    # remove-scheme-checkpackages
    sub = subparsers.add_parser("remove-scheme-checkpackages", help="从方案移除官方规则包")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    sub.add_argument("--packages", required=True,
                     help="规则包 ID 列表，逗号分隔 (如: 61999,63370)")
    add_global_args(sub)

    # enable-scheme-sca
    sub = subparsers.add_parser("enable-scheme-sca", help="为方案开启 SCA 代码审计")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--scheme-id", type=int, required=True, help="方案 ID")
    add_global_args(sub)

    # start-scan
    sub = subparsers.add_parser("start-scan", help="启动分析扫描")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--full", action="store_true", help="全量分析（默认增量）")
    add_global_args(sub)

    # get-job-status
    sub = subparsers.add_parser("get-job-status", help="查询任务状态")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--job-id", type=int, required=True, help="任务 ID")
    add_global_args(sub)

    # wait-scan
    sub = subparsers.add_parser("wait-scan", help="等待扫描完成（含轮询）")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--job-id", type=int, required=True, help="任务 ID")
    sub.add_argument("--timeout", type=int, default=600, help="最大等待时间/秒 (默认: 600)")
    sub.add_argument("--interval", type=int, default=10, help="轮询间隔/秒 (默认: 10)")
    add_global_args(sub)

    # get-scan-results
    sub = subparsers.add_parser("get-scan-results", help="获取最新分析结果")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    add_global_args(sub)

    # list-jobs
    sub = subparsers.add_parser("list-jobs", help="列出分析任务记录")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--limit", type=int, default=10, help="返回数量 (默认: 10)")
    add_global_args(sub)

    # ===== Issue 相关命令 =====

    # list-issues
    sub = subparsers.add_parser("list-issues", help="列出代码问题")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--state", type=int, choices=[1, 2, 3], help="状态: 1=未修复 2=已忽略 3=已修复")
    sub.add_argument("--severity", type=int, choices=[1, 2, 3, 4], help="严重级别: 1=严重 2=错误 3=警告 4=提示")
    add_pagination_args(sub)
    add_global_args(sub)

    # get-issue
    sub = subparsers.add_parser("get-issue", help="获取问题详情")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--issue-id", required=True, help="问题 ID")
    add_global_args(sub)

    # ignore-issue
    sub = subparsers.add_parser("ignore-issue", help="忽略单个问题")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--issue-id", required=True, help="问题 ID")
    sub.add_argument("--resolution", type=int, required=True,
                     choices=[0, 2, 3, 4, 9],
                     help="处理方式: 0=重新打开 2=无需修复 3=工具误报 4=重复问题 9=无效代码")
    sub.add_argument("--scope", type=int, default=1, choices=[1, 2],
                     help="生效范围: 1=仅当前项目 2=代码库级别 (默认: 1)")
    sub.add_argument("--reason", default="", help="忽略理由")
    add_global_args(sub)

    # batch-ignore-issues
    sub = subparsers.add_parser("batch-ignore-issues", help="批量忽略问题")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--issue-ids", required=True,
                     help="问题 ID 列表，逗号分隔 (如: 1001,1002,1003)")
    sub.add_argument("--resolution", type=int, required=True,
                     choices=[0, 2, 3, 4, 9],
                     help="处理方式: 0=重新打开 2=无需修复 3=工具误报 4=重复问题 9=无效代码")
    sub.add_argument("--scope", type=int, default=1, choices=[1, 2],
                     help="生效范围: 1=仅当前项目 2=代码库级别 (默认: 1)")
    sub.add_argument("--reason", default="", help="忽略理由")
    add_global_args(sub)

    # ===== 扫描历史/趋势 =====

    # list-scan-history
    sub = subparsers.add_parser("list-scan-history",
                                help="获取扫描历史趋势（代码问题/CC/重复率/代码行/门禁）")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    add_pagination_args(sub, default_limit=10)
    add_global_args(sub)

    # ===== SCA 相关命令 =====

    # list-sca-scans
    sub = subparsers.add_parser("list-sca-scans", help="列出 SCA 扫描记录")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    add_global_args(sub)

    # get-sca-overview
    sub = subparsers.add_parser("get-sca-overview", help="获取 SCA 扫描概览")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--scan-id", type=int, required=True, help="扫描任务 ID")
    add_global_args(sub)

    # list-sca-components
    sub = subparsers.add_parser("list-sca-components", help="列出 SCA 检测到的组件")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--scan-id", type=int, required=True, help="扫描任务 ID")
    add_pagination_args(sub)
    add_global_args(sub)

    # list-sca-cves
    sub = subparsers.add_parser("list-sca-cves", help="列出 SCA 检测到的 CVE 漏洞")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--scan-id", type=int, required=True, help="扫描任务 ID")
    add_pagination_args(sub)
    add_global_args(sub)

    # list-sca-licenses
    sub = subparsers.add_parser("list-sca-licenses", help="列出 SCA 检测到的许可证信息")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--scan-id", type=int, required=True, help="扫描任务 ID")
    add_pagination_args(sub)
    add_global_args(sub)

    # ===== 代码度量相关命令 =====

    # list-cc-issues
    sub = subparsers.add_parser("list-cc-issues", help="列出圈复杂度超标函数")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--status", type=int, choices=[1, 2, 3], help="状态: 1=未处理 2=已处理 3=已忽略")
    add_pagination_args(sub)
    add_global_args(sub)

    # list-dup-files
    sub = subparsers.add_parser("list-dup-files", help="列出重复代码文件")
    sub.add_argument("--repo-id", type=int, required=True, help="代码库 ID")
    sub.add_argument("--project-id", type=int, required=True, help="分析项目 ID")
    sub.add_argument("--state", type=int, choices=[1, 2, 3], help="状态: 1=未处理 2=已处理 3=已忽略")
    add_pagination_args(sub)
    add_global_args(sub)

    # ===== 便捷命令 =====

    # resolve-context
    sub = subparsers.add_parser("resolve-context",
                                help="自动解析代码库上下文（repo_id/project_id）")
    sub.add_argument("--keyword", required=True, help="代码库名称关键词")
    sub.add_argument("--branch", help="分支名（可选，用于精确匹配分析项目）")
    add_global_args(sub)

    # quick-overview
    sub = subparsers.add_parser("quick-overview",
                                help="一键获取概览（自动解析上下文 + 获取分析结果）")
    sub.add_argument("--keyword", required=True, help="代码库名称关键词")
    sub.add_argument("--branch", help="分支名（可选）")
    add_global_args(sub)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(EXIT_PARAM_ERROR)

    # 加载配置（项目级 > 全局 > 版本默认值；命令行 / 环境变量优先）
    ctx_cfg = load_cli_context(args)
    for w in list(EDITION_WARNINGS) + list(ctx_cfg["warnings"]):
        print(json.dumps({"warning": w}, ensure_ascii=False), file=sys.stderr)
    server = validate_server_url(ctx_cfg["server_url"])
    if ctx_cfg["server_source"] == tca_settings.SCOPE_PROJECT:
        print(json.dumps({"warning": f"本次使用项目级 .codebuddy/.tca/settings.yaml 中的 server_url（{server}），"
                                     "令牌签名将发往该地址，请确认项目可信"}, ensure_ascii=False),
              file=sys.stderr)
    if not ctx_cfg["token"] or not ctx_cfg["user_id"]:
        print(missing_token_hint(), file=sys.stderr)
        error_exit("缺少有效的 TCA 插件令牌（需包含 user_id 与 token）", EXIT_PARAM_ERROR)

    org_sid, team_name = ctx_cfg["org_sid"], ctx_cfg["team_name"]
    missing = []
    if not org_sid:
        missing.append("org_sid")
    if not team_name and args.command not in ORG_ONLY_COMMANDS:
        missing.append("team_name")
    if missing:
        error_exit(
            f"缺少 {' / '.join(missing)}：请在 {GLOBAL_SETTINGS}（或项目级 .codebuddy/.tca/settings.yaml）中填写，"
            "或通过 --org-sid / --team-name 传入（在 TCA 站点的团队/项目组页面 URL 中可以看到：/t/<org_sid>/p/<team_name>/）",
            EXIT_PARAM_ERROR)

    # 初始化客户端
    server_client = tca_server_api.ServerClient(
        server, ctx_cfg["user_id"], ctx_cfg["token"],
        verify_ssl=tca_server_api.verify_ssl_enabled(allow_disable=ACTIVE_EDITION == EDITION_PRIVATE))
    client = TCAClient(server_client, org_sid, team_name)
    set_web_context(web_base_for(server), org_sid, team_name)
    output_format = args.format

    # 执行命令
    result = None
    pretty_fn = None

    if args.command == "search-repo":
        result = client.search_repos(args.keyword)
        pretty_fn = lambda d: pretty_repos(d, args.keyword)

    elif args.command == "create-repo":
        result = client.create_repo(args.url, args.account_id, args.scm_type)
        pretty_fn = lambda d: f"✅ 代码库登记成功\n  id: {d.get('data', d).get('id')}\n  name: {d.get('data', d).get('name')}"

    elif args.command == "list-projects":
        branch = args.branch or get_current_branch()
        result = client.list_projects(args.repo_id, branch)
        pretty_fn = lambda d: pretty_projects(d, repo_id=args.repo_id)

    elif args.command == "create-project":
        result = client.create_project(args.repo_id, args.branch, args.scheme_id)
        pretty_fn = lambda d: f"✅ 分析项目创建成功\n  project_id: {d.get('data', d).get('id')}\n  branch: {d.get('data', d).get('branch')}"

    elif args.command == "list-schemes":
        result = client.list_schemes(args.repo_id)
        pretty_fn = pretty_schemes

    elif args.command == "get-scheme":
        result = client.get_scheme(args.repo_id, args.scheme_id)
        pretty_fn = pretty_scheme_detail

    elif args.command == "get-scheme-checkprofile":
        result = client.get_scheme_checkprofile(args.repo_id, args.scheme_id)
        pretty_fn = pretty_checkprofile

    elif args.command == "get-scheme-metric":
        result = client.get_scheme_metric(args.repo_id, args.scheme_id)
        pretty_fn = pretty_metric

    elif args.command == "update-scheme-metric":
        update_data = {}
        if args.min_ccn is not None:
            update_data["min_ccn"] = args.min_ccn
        if args.dup_scan is not None:
            update_data["dup_scan_enabled"] = (args.dup_scan == "on")
        if args.cloc_scan is not None:
            update_data["cloc_scan_enabled"] = (args.cloc_scan == "on")
        if not update_data:
            error_exit("请至少指定一个修改项: --min-ccn, --dup-scan, --cloc-scan",
                       EXIT_PARAM_ERROR)
        result = client.update_scheme_metric(args.repo_id, args.scheme_id, update_data)
        pretty_fn = lambda d: f"✅ 度量配置已更新"

    elif args.command == "list-checkpackages":
        result = client.list_checkpackages(limit=args.limit)
        pretty_fn = pretty_checkpackages

    elif args.command == "list-scheme-checkpackages":
        result = client.list_scheme_checkpackages(args.repo_id, args.scheme_id)
        # 获取规则包名称映射
        pkg_names = {}
        try:
            all_pkgs_resp = client.list_checkpackages(limit=100)
            for pkg in TCAClient._extract_list(all_pkgs_resp):
                pkg_names[pkg.get("id")] = pkg.get("name", "")
        except Exception:
            pass
        pretty_fn = lambda d: pretty_checkpackages(d, pkg_names=pkg_names)

    elif args.command == "add-scheme-checkpackages":
        packages = [int(s.strip()) for s in args.packages.split(",") if s.strip()]
        result = client.add_scheme_checkpackages(args.repo_id, args.scheme_id, packages)
        pretty_fn = lambda d: f"✅ 已添加 {len(packages)} 个规则包到方案"

    elif args.command == "remove-scheme-checkpackages":
        packages = [int(s.strip()) for s in args.packages.split(",") if s.strip()]
        result = client.remove_scheme_checkpackages(args.repo_id, args.scheme_id, packages)
        pretty_fn = lambda d: f"✅ 已从方案移除 {len(packages)} 个规则包"

    elif args.command == "enable-scheme-sca":
        result = client.enable_scheme_sca(args.repo_id, args.scheme_id)
        pretty_fn = lambda d: "✅ 方案 SCA 代码审计已开启"

    elif args.command == "start-scan":
        incr = not args.full
        result = client.start_scan(args.repo_id, args.project_id, incr_scan=incr)
        pretty_fn = pretty_scan_start

    elif args.command == "get-job-status":
        result = client.get_job_status(args.repo_id, args.project_id, args.job_id)
        pretty_fn = pretty_job_status

    elif args.command == "wait-scan":
        result = client.wait_scan(args.repo_id, args.project_id, args.job_id,
                                  timeout=args.timeout, interval=args.interval)
        pretty_fn = pretty_job_status

    elif args.command == "get-scan-results":
        result = client.get_scan_results(args.repo_id, args.project_id)
        pretty_fn = lambda d: pretty_scan_results(d, repo_id=args.repo_id, project_id=args.project_id)

    elif args.command == "list-jobs":
        result = client.list_jobs(args.repo_id, args.project_id, limit=args.limit)
        pretty_fn = pretty_jobs

    # ===== Issue 命令 =====
    elif args.command == "list-issues":
        result = client.list_issues(args.repo_id, args.project_id, state=args.state,
                                    severity=args.severity, limit=args.limit,
                                    offset=args.offset)
        issue_url_fn = lambda iid: build_issue_url(args.repo_id, args.project_id, iid)
        pretty_fn = lambda d: pretty_issues(d, issue_url_fn=issue_url_fn)

    elif args.command == "get-issue":
        result = client.get_issue(args.repo_id, args.project_id, args.issue_id)
        pretty_fn = pretty_issue_detail

    elif args.command == "ignore-issue":
        result = client.ignore_issue(args.repo_id, args.project_id, args.issue_id,
                                     args.resolution, scope=args.scope,
                                     ignore_reason=args.reason)
        pretty_fn = lambda d: pretty_ignore_result(d, batch=False)

    elif args.command == "batch-ignore-issues":
        issue_ids = [s.strip() for s in args.issue_ids.split(",") if s.strip()]
        result = client.batch_ignore_issues(args.repo_id, args.project_id, issue_ids,
                                            args.resolution, scope=args.scope,
                                            ignore_reason=args.reason)
        pretty_fn = lambda d: pretty_ignore_result(d, batch=True)

    # ===== 扫描历史/趋势 =====
    elif args.command == "list-scan-history":
        result = client.list_scan_history(args.repo_id, args.project_id, limit=args.limit,
                                          offset=args.offset)
        pretty_fn = pretty_scan_history

    # ===== SCA 命令 =====
    elif args.command == "list-sca-scans":
        result = client.list_sca_scans(args.repo_id, args.project_id)
        pretty_fn = pretty_sca_scans

    elif args.command == "get-sca-overview":
        result = client.get_sca_overview(args.repo_id, args.project_id, args.scan_id)
        pretty_fn = pretty_sca_overview

    elif args.command == "list-sca-components":
        result = client.list_sca_components(args.repo_id, args.project_id, args.scan_id,
                                            limit=args.limit, offset=args.offset)
        pretty_fn = pretty_sca_components

    elif args.command == "list-sca-cves":
        result = client.list_sca_cves(args.repo_id, args.project_id, args.scan_id,
                                      limit=args.limit, offset=args.offset)
        pretty_fn = pretty_sca_cves

    elif args.command == "list-sca-licenses":
        result = client.list_sca_licenses(args.repo_id, args.project_id, args.scan_id,
                                          limit=args.limit, offset=args.offset)
        pretty_fn = pretty_sca_licenses

    # ===== 代码度量命令 =====
    elif args.command == "list-cc-issues":
        result = client.list_cc_issues(args.repo_id, args.project_id, limit=args.limit,
                                       offset=args.offset, status=args.status)
        pretty_fn = pretty_cc_issues

    elif args.command == "list-dup-files":
        result = client.list_dup_files(args.repo_id, args.project_id, limit=args.limit,
                                       offset=args.offset, issue_state=args.state)
        pretty_fn = pretty_dup_files

    # ===== 便捷命令 =====
    elif args.command == "resolve-context":
        ctx = client.resolve_context(args.keyword, branch=args.branch)
        result = ctx
        if output_format == "pretty":
            if "error" in ctx and "repo_id" not in ctx:
                print(f"❌ {ctx['error']}")
            elif "error" in ctx:
                print(f"⚠️ {ctx['error']}")
                print(f"  repo_id={ctx.get('repo_id')}")
            else:
                print(f"✅ 上下文解析成功:")
                print(f"  repo_id={ctx['repo_id']} project_id={ctx['project_id']} "
                      f"branch={ctx['branch']} scheme={ctx.get('scheme', '')}")
                print(f"  📎 {build_project_url(ctx['repo_id'], ctx['project_id'])}")
            result = None  # 已输出

    elif args.command == "quick-overview":
        ctx = client.resolve_context(args.keyword, branch=args.branch)
        if "error" in ctx and "project_id" not in ctx:
            error_exit(ctx["error"], EXIT_NOT_FOUND)
        result = client.get_scan_results(ctx["repo_id"], ctx["project_id"])
        if output_format == "pretty":
            print(f"📍 {args.keyword} / {ctx.get('branch','')} "
                  f"(repo={ctx['repo_id']} project={ctx['project_id']})\n")
        pretty_fn = lambda d: pretty_scan_results(d, repo_id=ctx["repo_id"], project_id=ctx["project_id"])

    # 输出结果
    if result is not None:
        if output_format == "pretty" and pretty_fn:
            print(pretty_fn(result))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
