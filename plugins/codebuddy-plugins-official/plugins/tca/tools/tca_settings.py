#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCA 分层配置（全局 + 项目级）—— tca_engine.py 与 tca_cli.py 共用。

对齐 tca-localscan 的分层方案（字段集合由版本配置 tca_engine_config_<edition>.py 声明）：
- 全局：<TCA_HOME>/settings.yaml（~/.tca/saas/ 或 ~/.tca/private/），跨项目复用；
- 项目级：<项目根>/.codebuddy/.tca/settings.yaml，随项目走，**逐字段**优先于全局（非空才覆盖）。
  首次写入时自动生成 <项目根>/.codebuddy/.tca/.gitignore（内容 `*`），防止令牌被提交。
- 两层都未配置时，server_url / docker_image 套用版本默认值（SaaS 有值，私有化为空），来源记为 default。

配置文件为 YAML 扁平键值映射。读取用纯标准库解析 `key: value` + 注释；若运行环境装了 PyYAML，
则优先用 `yaml.safe_load`。写入始终生成规范片段。

兼容 tca-localscan：每层同目录下的 settings.json 作为只读的低优先级来源（YAML 非空值覆盖 JSON；
YAML 中等于版本默认值的字段不覆盖 JSON 显式值）。本插件只写 settings.yaml，绝不改写 settings.json。

安全约束：
- 所有 LAYERED_FIELDS / RUNTIME_FLAG_FIELDS 均可写在项目级（与 tca-localscan 一致）。
  项目级覆盖 SENSITIVE_OVERRIDE_FIELDS（server_url / docker_image / download_base / puppy_version）
  时会给出提示：这些字段会改变令牌发送目标或执行的程序，只应在可信项目中使用。
- 项目级文件可声明 "edition"；与当前活跃 edition 不一致时整份文件忽略并告警。
- 所有写入均为原子写，文件权限 0600（仅当前用户可读写；Windows 忽略）。
- 本模块绝不打印任何字段值，只返回字段来源（global / project / default）。
- 用户只填 `plugin_token`（base64({"user_id","token"})），由本模块在内存里解码出 user_id / token；
  配置里不读取、不写入明文 `token` 字段；环境变量 TCA_PLUGIN_TOKEN 仍由 tca_cli.py 支持（CI / 无头环境）。

纯标准库，Python 3.8+（PyYAML 可选）。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import yaml as _yaml  # type: ignore  # 可选：装了 PyYAML 时用完整解析器
except ImportError:  # 纯标准库环境
    _yaml = None

from tca_engine_config import ACTIVE_EDITION, cfg  # noqa: E402

PROJECT_PARENT_DIR_NAME = ".codebuddy"
PROJECT_DIR_NAME = ".tca"
SETTINGS_FILE_NAME = "settings.yaml"
# tca-localscan 的配置文件（与 settings.yaml 同目录；本插件只读兼容，绝不写入）
SETTINGS_JSON_NAME = "settings.json"
EDITION_FIELD = "edition"
# settings.json 中不读取的明文凭证字段（只认 plugin_token）
LEGACY_PLAINTEXT_FIELDS: Tuple[str, ...] = ("token", "user_id")
# settings.json 中静默忽略的 tca-localscan 专有 / 已废弃字段
JSON_SILENT_FIELDS: Tuple[str, ...] = ("scheme_label",)

# 插件令牌及其派生的内部鉴权字段（与 tca-localscan 保持一致）
PLUGIN_TOKEN_FIELD = "plugin_token"
DERIVED_TOKEN_FIELD = "token"
DERIVED_USER_ID_FIELD = "user_id"

# ── 字段集合（来自版本配置）──
LAYERED_FIELDS: Tuple[str, ...] = tuple(cfg.LAYERED_FIELDS)
RUNTIME_FLAG_FIELDS: Tuple[str, ...] = tuple(cfg.RUNTIME_FLAG_FIELDS)
SENSITIVE_OVERRIDE_FIELDS: Tuple[str, ...] = tuple(cfg.SENSITIVE_OVERRIDE_FIELDS)
SETTINGS_TEMPLATE_FIELDS: Tuple[str, ...] = tuple(cfg.SETTINGS_TEMPLATE_FIELDS)
SETTINGS_TEMPLATE: Dict[str, Any] = {
    k: cfg.SETTINGS_TEMPLATE_DEFAULTS.get(k, "") for k in SETTINGS_TEMPLATE_FIELDS
}
# 兼容旧名
OA_SETTINGS_TEMPLATE = SETTINGS_TEMPLATE

# 项目级允许出现的字段（与 tca-localscan 一致：全部可分层字段 + 运行时开关）
PROJECT_FIELDS: Tuple[str, ...] = LAYERED_FIELDS + RUNTIME_FLAG_FIELDS
# 全局允许出现的字段
GLOBAL_FIELDS: Tuple[str, ...] = LAYERED_FIELDS + RUNTIME_FLAG_FIELDS

# 生成的 settings.yaml 头部注释（不含任何令牌值）
SETTINGS_YAML_HEADER = cfg.SETTINGS_YAML_HEADER

SCOPE_GLOBAL = "global"
SCOPE_PROJECT = "project"
SCOPE_DEFAULT = "default"
VALID_SCOPES: Tuple[str, ...] = (SCOPE_GLOBAL, SCOPE_PROJECT)

_TRUE_STRS = {"1", "true", "yes", "on", "y", "t"}
_FALSE_STRS = {"0", "false", "no", "off", "n", "f", ""}


def parse_bool(value: Any, default: bool = False) -> bool:
    """宽松解析布尔开关（true/false/yes/no/1/0/on/off）；无法识别时返回 default。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in _TRUE_STRS:
        return True
    if s in _FALSE_STRS:
        return False
    return default


def project_tca_dir(project_root: Path) -> Path:
    return Path(project_root) / PROJECT_PARENT_DIR_NAME / PROJECT_DIR_NAME


def project_settings_path(project_root: Path) -> Path:
    return project_tca_dir(project_root) / SETTINGS_FILE_NAME


def _yaml_scalar(value: Any) -> str:
    """把配置值渲染成 YAML 双引号标量（与 JSON 字符串转义兼容）。"""
    if value is None:
        return '""'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


_SAFE_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def render_yaml(data: Dict[str, Any], header: bool = True) -> str:
    """把扁平配置渲染成合法 YAML 文本（值统一用双引号标量，避免特殊字符歧义）。

    只输出形如标识符的键：文件里读回的未知键若含换行 / 冒号等字符，直接丢弃，防止写回时注入新行。
    """
    lines = [SETTINGS_YAML_HEADER.rstrip("\n")] if header else []
    lines.extend(
        f"{k}: {_yaml_scalar(v)}" for k, v in data.items()
        if isinstance(k, str) and _SAFE_KEY_RE.match(k)
    )
    return "\n".join(lines) + "\n"


def _parse_yaml_scalar(raw: str) -> str:
    """解析单个 YAML 标量（双/单引号字符串、裸标量、空值、行内注释）。"""
    s = raw.strip()
    if not s or s.startswith("#") or s in ("~", "null", "Null", "NULL"):
        return ""
    if s.startswith('"'):
        i = 1
        while i < len(s):
            if s[i] == "\\":
                i += 2
                continue
            if s[i] == '"':
                break
            i += 1
        quoted, rest = s[: i + 1], s[i + 1:].strip()
        if rest and not rest.startswith("#"):
            raise ValueError("引号后存在非法内容")
        try:
            value = json.loads(quoted)
        except ValueError:
            value = quoted[1:-1]
        return value if isinstance(value, str) else str(value)
    if s.startswith("'"):
        i = 1
        while i < len(s):
            if s[i] == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    i += 2
                    continue
                break
            i += 1
        rest = s[i + 1:].strip()
        if rest and not rest.startswith("#"):
            raise ValueError("引号后存在非法内容")
        return s[1:i].replace("''", "'")
    m = re.search(r"\s+#", s)
    if m:
        s = s[: m.start()].rstrip()
    return s


def read_settings_file(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """读取 settings.yaml 扁平映射。返回 (data, warning)；文件不存在返回 (None, None)。

    装了 PyYAML 时用 ``yaml.safe_load`` 解析完整 YAML；否则用纯标准库解析
    ``key: value`` + 注释（本插件模板与用户填写均在此范围内）。绝不执行 YAML 标签。
    """
    path = Path(path)
    if not path.is_file():
        return None, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return None, f"无法读取 {path}（{type(e).__name__}），已忽略"

    if _yaml is not None:
        try:
            data = _yaml.safe_load(text)
        except Exception as e:  # PyYAML 的异常类型不固定
            return None, f"{path} 不是合法 YAML（{type(e).__name__}），已忽略"
        if data is None:
            return {}, None
        if not isinstance(data, dict):
            return None, f"{path} 不是 YAML 键值映射，已忽略"
        return {str(k): v for k, v in data.items()}, None

    data: Dict[str, Any] = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            return None, f"{path} 第 {lineno} 行不是 key: value，已忽略整份配置"
        key, _, raw = stripped.partition(":")
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            return None, f"{path} 第 {lineno} 行字段名非法，已忽略整份配置"
        try:
            data[key] = _parse_yaml_scalar(raw)
        except ValueError as e:
            return None, f"{path} 第 {lineno} 行解析失败（{e}），已忽略整份配置"
    return data, None


def read_settings_json(
    path: Path, *, allow_symlink: bool = True
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """只读解析 tca-localscan 的 settings.json（扁平 JSON 对象）。文件不存在返回 (None, [])。

    - 只保留 str / int / bool 值；嵌套结构、null 丢弃；
    - 明文 ``token`` / ``user_id`` 不读取（与 tca-localscan 现行行为一致），给出提示；
    - localscan 专有或已废弃字段（JSON_SILENT_FIELDS）静默忽略；
    - 本插件绝不写 settings.json。
    """
    path = Path(path)
    if path.is_symlink() and not allow_symlink:
        return None, [f"{path} 是符号链接，出于安全考虑已忽略"]
    if not path.is_file():
        return None, []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return None, [f"无法读取 {path}（{type(e).__name__}），已忽略"]
    if not text.strip():
        return {}, []
    try:
        parsed = json.loads(text)
    except ValueError as e:
        return None, [f"{path} 不是合法 JSON（{type(e).__name__}），已忽略"]
    if not isinstance(parsed, dict):
        return None, [f"{path} 根节点不是 JSON 对象，已忽略"]

    warnings: List[str] = []
    legacy = sorted(k for k in LEGACY_PLAINTEXT_FIELDS if parsed.get(k) not in (None, ""))
    if legacy and parsed.get(PLUGIN_TOKEN_FIELD) in (None, ""):
        warnings.append(
            f"{path} 中的明文 {' / '.join(legacy)} 不再读取，请改填插件令牌 {PLUGIN_TOKEN_FIELD}"
            "（TCA 站点「个人中心 → 个人令牌」复制；请勿粘贴到对话中）"
        )
    data: Dict[str, Any] = {}
    for k, v in parsed.items():
        if not isinstance(k, str) or not _SAFE_KEY_RE.match(k):
            continue
        if k in LEGACY_PLAINTEXT_FIELDS or k in JSON_SILENT_FIELDS:
            continue
        if isinstance(v, (str, int, bool)):
            data[k] = v
    return data, warnings


def _is_blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def merge_yaml_over_json(
    yaml_data: Optional[Dict[str, Any]], json_data: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """同一层内合并：settings.yaml 非空值覆盖 settings.json。

    YAML 中等于版本内置默认值的字段（init-config / set-* 生成模板时预填的 server_url /
    docker_image 等）视为未设置，不覆盖 JSON 中的显式值。
    """
    merged: Dict[str, Any] = dict(json_data or {})
    for k, v in (yaml_data or {}).items():
        if _is_blank(v) and k in merged:
            continue
        default = SETTINGS_TEMPLATE.get(k)
        if k in RUNTIME_FLAG_FIELDS and isinstance(default, bool):
            is_default = parse_bool(v, default) == default
        else:
            is_default = default not in (None, "") and v == default
        if is_default and k in merged and not _is_blank(merged[k]):
            continue
        merged[k] = v
    return merged


def read_settings_layer(
    yaml_path: Path, *, is_project: bool = False
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """读取一层配置：同目录 settings.yaml（本插件）+ settings.json（tca-localscan，只读兼容）。

    两者都不存在返回 (None, warnings)。项目级拒绝符号链接的 settings.json。
    """
    yaml_path = Path(yaml_path)
    warnings: List[str] = []
    ydata, ywarn = read_settings_file(yaml_path)
    if ywarn:
        warnings.append(ywarn)
    jdata, jwarns = read_settings_json(
        yaml_path.with_name(SETTINGS_JSON_NAME), allow_symlink=not is_project)
    warnings.extend(jwarns)
    if jdata is not None and not is_project:
        jdata.pop(EDITION_FIELD, None)  # 全局版本只由 ~/.tca/active_edition 决定（同 tca-localscan）
    if ydata is None and jdata is None:
        return None, warnings
    return merge_yaml_over_json(ydata, jdata), warnings


def load_project_settings(
    project_root: Optional[Path], active_edition: str
) -> Tuple[Dict[str, Any], List[str]]:
    """读取项目级配置（全部可分层字段 + 运行时开关）。返回 (fields, warnings)。

    读取 <项目根>/.codebuddy/.tca/settings.yaml，并兼容 tca-localscan 的 settings.json（YAML 非空值优先）。
    项目级非空地覆盖 SENSITIVE_OVERRIDE_FIELDS 时追加一条提示（不阻断）。
    """
    warnings: List[str] = []
    if project_root is None:
        return {}, warnings
    path = project_settings_path(project_root)
    data, layer_warnings = read_settings_layer(path, is_project=True)
    warnings.extend(layer_warnings)
    if not data:
        return {}, warnings

    declared = str(data.get(EDITION_FIELD, "") or "").strip().lower()
    if declared and declared != active_edition:
        warnings.append(
            f"{path} 声明 edition={declared}，与当前版本 {active_edition} 不一致，整份项目级配置已忽略"
        )
        return {}, warnings

    fields, field_warnings = _filter_fields(data, PROJECT_FIELDS, path)
    warnings.extend(field_warnings)

    overridden = [
        k for k in SENSITIVE_OVERRIDE_FIELDS if str(fields.get(k, "") or "").strip()
    ]
    if overridden:
        warnings.append(
            f"提示：项目级配置 {path} 覆盖了 {', '.join(overridden)}，"
            "这会改变令牌发送目标或执行的镜像/程序，请确认该项目可信"
        )
    return fields, warnings


def _filter_fields(
    data: Dict[str, Any], allowed: Tuple[str, ...], path: Path
) -> Tuple[Dict[str, Any], List[str]]:
    """按允许字段过滤，校验类型（字符串/数字；运行时开关额外允许 bool）。"""
    warnings: List[str] = []
    ignored = sorted(k for k in data if k not in allowed and k != EDITION_FIELD)
    if ignored:
        warnings.append(f"{path} 中以下字段当前版本不支持，已忽略：{', '.join(ignored)}")
    fields: Dict[str, Any] = {}
    for k in allowed:
        v = data.get(k)
        if v is None:
            continue
        if k in RUNTIME_FLAG_FIELDS and isinstance(v, bool):
            fields[k] = v
        elif isinstance(v, (str, int)) and not isinstance(v, bool):
            fields[k] = v
        else:
            warnings.append(f"{path} 中字段 {k} 类型非法，已忽略")
    return fields, warnings


def load_global_settings(global_path: Path) -> Tuple[Dict[str, Any], List[str]]:
    """读取全局配置（只保留当前版本支持的字段）。返回 (fields, warnings)。

    读取 <TCA_HOME>/settings.yaml，并兼容同目录 tca-localscan 的 settings.json（YAML 非空值优先）。
    """
    data, warnings = read_settings_layer(global_path, is_project=False)
    if not data:
        return {}, warnings
    fields, field_warnings = _filter_fields(data, GLOBAL_FIELDS, Path(global_path))
    warnings.extend(field_warnings)
    return fields, warnings


def apply_edition_defaults(merged: Dict[str, Any], sources: Dict[str, str]) -> None:
    """两层都未配置时，server_url / docker_image 套用版本默认值（来源记为 default）。

    同时把运行时开关规范化为 bool（项目级优先已由 merge_layered 处理）。
    """
    defaults = {
        "server_url": getattr(cfg, "DEFAULT_SERVER_URL", "") or "",
        "docker_image": getattr(cfg, "DEFAULT_DOCKER_IMAGE", "") or "",
    }
    for k, v in defaults.items():
        if v and not str(merged.get(k, "") or "").strip():
            merged[k] = v
            sources[k] = SCOPE_DEFAULT
    for k in RUNTIME_FLAG_FIELDS:
        merged[k] = parse_bool(merged.get(k), False)


def validate_required(
    merged: Dict[str, Any],
    required: Tuple[str, ...],
    *,
    global_path: Optional[Path] = None,
    project_root: Optional[Path] = None,
) -> List[Dict[str, str]]:
    """校验必填字段，返回结构化错误列表（不含任何字段值）。

    每项：{"field", "message", "suggest_file"}；plugin_token 有值但解码失败也视为缺失（token 为空）。
    """
    errors: List[Dict[str, str]] = []
    suggest = ""
    if project_root is not None and project_settings_path(project_root).is_file():
        suggest = str(project_settings_path(project_root))
    elif global_path is not None:
        suggest = str(global_path)
    for field in required:
        if field == PLUGIN_TOKEN_FIELD:
            ok = bool(str(merged.get(DERIVED_TOKEN_FIELD, "") or "").strip())
        else:
            ok = bool(str(merged.get(field, "") or "").strip())
        if not ok:
            errors.append({
                "field": field,
                "message": f"缺少 {field}",
                "suggest_file": suggest,
            })
    return errors


def load_layered(
    global_path: Path,
    project_root: Optional[Path],
    active_edition: str = ACTIVE_EDITION,
) -> Tuple[Dict[str, Any], Dict[str, str], List[str]]:
    """一站式读取：全局 + 项目级合并 → 版本默认值 → plugin_token 解码。

    Returns:
        (merged, sources, warnings)；merged 含派生的 token / user_id（仅内存）。
    """
    global_cfg, warnings = load_global_settings(global_path)
    project_cfg, pwarn = load_project_settings(project_root, active_edition)
    warnings.extend(pwarn)
    merged, sources = merge_layered(global_cfg, project_cfg)
    apply_edition_defaults(merged, sources)
    apply_plugin_token(merged, sources, warnings)
    return merged, sources, warnings


def merge_layered(
    global_cfg: Dict[str, Any], project_cfg: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """逐字段合并：项目级非空值覆盖全局。返回 (merged, sources)，sources 只含非空字段。"""
    merged = dict(global_cfg)
    sources: Dict[str, str] = {}
    for k, v in global_cfg.items():
        if str(v if v is not None else "").strip():
            sources[k] = SCOPE_GLOBAL
    for k, v in project_cfg.items():
        if str(v if v is not None else "").strip():
            merged[k] = v
            sources[k] = SCOPE_PROJECT
    return merged, sources


def decode_plugin_token(value: Any) -> Dict[str, Any]:
    """解析插件令牌：base64 编码的 ``{"user_id", "token"}`` JSON（与 official-localscan 一致）。

    Raises:
        ValueError: plugin_token 无效（非 base64 / 非 JSON 对象）。
    """
    try:
        decoded = base64.b64decode(str(value).strip())
        info = json.loads(decoded.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
        raise ValueError("plugin_token 无效") from None
    if not isinstance(info, dict):
        raise ValueError("plugin_token 无效")
    return info


def apply_plugin_token(
    merged: Dict[str, Any],
    sources: Dict[str, str],
    warnings: List[str],
) -> None:
    """由 plugin_token 在内存中解码出 token（及 user_id），供客户端 -t / API ticket 鉴权使用。

    - 配置文件不提供明文 token；未填 plugin_token 时 token 保持为空（由调用方走默认方案 / 缺令牌提示）。
    - 填了 plugin_token：以解码结果为准；解析失败则清空并告警。
    - 绝不打印任何字段值；sources 只记录来源标识。
    """
    plugin_token = merged.get(PLUGIN_TOKEN_FIELD)
    merged[DERIVED_TOKEN_FIELD] = ""
    merged.pop(DERIVED_USER_ID_FIELD, None)
    sources.pop(DERIVED_TOKEN_FIELD, None)
    sources.pop(DERIVED_USER_ID_FIELD, None)
    if not isinstance(plugin_token, str) or not plugin_token.strip():
        return

    src = sources.get(PLUGIN_TOKEN_FIELD) or SCOPE_GLOBAL
    try:
        info = decode_plugin_token(plugin_token)
    except ValueError as e:
        warnings.append(
            f"{e}，请检查 {src} 级 settings.yaml（或 tca-localscan 的 settings.json）中的 {PLUGIN_TOKEN_FIELD}，"
            "重新从 TCA 平台复制完整的插件令牌（请勿粘贴到对话中）"
        )
        return

    token = info.get(DERIVED_TOKEN_FIELD)
    if token in (None, ""):
        warnings.append(
            f"{src} 级配置的 {PLUGIN_TOKEN_FIELD} 缺少 token 字段，"
            "请重新从 TCA 平台复制完整的插件令牌"
        )
        return

    merged[DERIVED_TOKEN_FIELD] = str(token)
    sources[DERIVED_TOKEN_FIELD] = f"{PLUGIN_TOKEN_FIELD}({src})"
    user_id = info.get(DERIVED_USER_ID_FIELD)
    if user_id not in (None, ""):
        merged[DERIVED_USER_ID_FIELD] = str(user_id)
        sources[DERIVED_USER_ID_FIELD] = f"{PLUGIN_TOKEN_FIELD}({src})"


def atomic_write_private(path: Path, content: bytes) -> None:
    """原子写入 0600 文件。

    临时文件由 tempfile.mkstemp 在同目录随机命名创建（O_CREAT|O_EXCL，权限 0600，不跟随符号链接），
    再 os.replace 到目标路径（替换的是目录项本身，即使目标是符号链接也不会写穿到链接目标）。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):  # Windows 无 fchmod
            pass
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_settings_file(path: Path, data: Dict[str, Any]) -> None:
    """原子写 settings.yaml（YAML 扁平键值映射），文件权限 0600。"""
    atomic_write_private(Path(path), render_yaml(data).encode("utf-8"))


def ensure_safe_project_dir(project_root: Path) -> Path:
    """校验并返回 <项目根>/.codebuddy/.tca 目录：拒绝符号链接，且解析后必须仍位于项目根之下。

    被扫描的仓库不可信：若 .codebuddy 或 .codebuddy/.tca 是指向其他目录（如 ~/.tca/<edition>）
    的符号链接，项目级写入会落到仓库外，覆盖任意同名文件。
    """
    root = Path(project_root).resolve()
    parent = root / PROJECT_PARENT_DIR_NAME
    d = parent / PROJECT_DIR_NAME
    for path, hint in ((parent, PROJECT_PARENT_DIR_NAME), (d, PROJECT_DIR_NAME)):
        if path.is_symlink():
            raise ValueError(f"{hint} 目录（{path}）是符号链接，出于安全考虑拒绝写入项目级配置")
        if path.exists() and not path.is_dir():
            raise ValueError(f"{path} 不是目录，拒绝写入项目级配置")
    parent.mkdir(parents=True, exist_ok=True)
    d.mkdir(parents=True, exist_ok=True)
    resolved = d.resolve()
    if resolved != parent.resolve() / PROJECT_DIR_NAME or parent.resolve() != root / PROJECT_PARENT_DIR_NAME:
        raise ValueError(f"{d} 解析后不在项目根 {root} 之下，拒绝写入项目级配置")
    return resolved


def ensure_project_gitignore(project_root: Path) -> Path:
    """幂等确保 <项目根>/.codebuddy/.tca/.gitignore 存在（内容 `*`）；已存在（含符号链接）则不覆盖。"""
    d = ensure_safe_project_dir(project_root)
    gi = d / ".gitignore"
    if os.path.lexists(str(gi)):
        return gi
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(gi), flags, 0o644)
    except FileExistsError:
        return gi
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# 自动生成：忽略本目录全部内容，防止 TCA 令牌被提交\n*\n")
    return gi


def update_project_settings(
    project_root: Path, field: str, value: Any, active_edition: str
) -> Path:
    """更新项目级配置中的单个字段（保留文件中其余内容），并写入 edition 声明。

    文件不存在时从项目级模板（edition + 模板字段，值均为空）起步，保证用户拿到可填的完整模板。
    """
    if field not in PROJECT_FIELDS:
        raise ValueError(f"字段 {field} 不支持项目级配置（仅支持：{', '.join(PROJECT_FIELDS)}）")
    ensure_project_gitignore(project_root)  # 内含 .codebuddy/.tca 目录符号链接 / 越界校验
    path = project_settings_path(project_root)
    if path.is_symlink():
        raise ValueError(f"{path} 是符号链接，出于安全考虑拒绝写入项目级配置")
    data, _ = read_settings_file(path)
    if data is None:
        data = project_template(active_edition)
    data = dict(data)
    declared = str(data.get(EDITION_FIELD, "") or "").strip().lower()
    if declared and declared != active_edition:
        raise ValueError(
            f"{path} 声明 edition={declared}，与当前版本 {active_edition} 不一致，拒绝写入"
        )
    data[EDITION_FIELD] = active_edition
    data[field] = value
    write_settings_file(path, data)
    return path


def set_project_edition(project_root: Path, edition: str) -> Path:
    """写入 / 修改项目级 settings.yaml 的 edition 字段（其余内容保留；文件不存在时从该版本模板起步）。"""
    ensure_project_gitignore(project_root)  # 内含 .codebuddy/.tca 目录符号链接 / 越界校验
    path = project_settings_path(project_root)
    if path.is_symlink():
        raise ValueError(f"{path} 是符号链接，出于安全考虑拒绝写入项目级配置")
    data, _ = read_settings_file(path)
    data = dict(data) if data is not None else project_template(edition)
    data.pop(EDITION_FIELD, None)
    write_settings_file(path, {EDITION_FIELD: edition, **data})
    return path


def project_template(active_edition: str = ACTIVE_EDITION) -> Dict[str, Any]:
    """项目级模板：edition + 模板字段，值全部留空（空值不会覆盖全局，也不会触发覆盖提示）。"""
    return {EDITION_FIELD: active_edition, **{k: "" for k in SETTINGS_TEMPLATE_FIELDS}}


def write_template(
    scope: str,
    *,
    global_path: Optional[Path] = None,
    project_root: Optional[Path] = None,
    active_edition: str = ACTIVE_EDITION,
) -> Tuple[Path, bool]:
    """生成当前版本的 settings.yaml 模板（YAML 格式，对齐 tca-localscan 的 ``init``）。

    - 全局模板带版本默认值（如 SaaS 的 server_url / docker_image），**不含任何令牌值**；
    - 项目级模板额外带 edition，字段值全部留空；
    - 目标文件已存在时**不覆盖**（避免破坏用户填过的内容）；
    - 原子写 + 0600；项目级自动生成 ``.codebuddy/.tca/.gitignore``（内容 ``*``）。

    Returns:
        (模板路径, 是否新建)；False 表示文件已存在、未改动。
    """
    if scope == SCOPE_GLOBAL:
        if global_path is None:
            raise ValueError("scope=global 时必须提供 global_path")
        path = Path(global_path)
        data: Dict[str, Any] = dict(SETTINGS_TEMPLATE)
    elif scope == SCOPE_PROJECT:
        if project_root is None:
            raise ValueError("scope=project 时必须提供 project_root")
        ensure_project_gitignore(project_root)  # 内含 .codebuddy/.tca 目录符号链接 / 越界校验
        path = project_settings_path(project_root)
        data = project_template(active_edition)
    else:
        raise ValueError(f"未知作用域 scope={scope!r}，仅支持 'global' / 'project'")

    if os.path.lexists(str(path)):
        return path, False
    write_settings_file(path, data)
    return path, True


def format_sources(sources: Dict[str, str], fields: Tuple[str, ...]) -> str:
    """生成不含任何值的来源摘要，如 "token=project, scheme_id=global, org_sid=未配置"。"""
    return ", ".join(f"{k}={sources.get(k, '未配置')}" for k in fields)
