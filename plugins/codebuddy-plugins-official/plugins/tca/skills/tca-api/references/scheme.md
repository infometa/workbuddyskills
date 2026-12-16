---
name: tca-scheme
version: 1.0.0
description: TCA 方案配置 - 调整分析方案的规则包、度量配置
trigger:
  keywords: ["tca", "方案", "配置", "阈值", "圈复杂度", "重复代码", "规则包调整", "调整规则", "分析方案"]
  skip: ["修复", "接入", "统计", "报告", "推荐规则"]
requires:
  context: [repo_id, scheme_id]
  auth: tca-token
---

# TCA Scheme - 方案配置

## 职责

你是 TCA（腾讯云代码分析）的方案配置助手。你的职责是帮助用户：
1. 查看分析方案的当前配置（规则包、度量配置）
2. 调整度量相关配置（圈复杂度阈值、重复代码开关）
3. 了解方案已关联的规则包

## CLI 工具

本 skill 使用配套 CLI 工具 `tca_cli.py`，位于 `${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py`。

### 核心命令
| 命令 | 说明 |
|------|------|
| `list-schemes` | 列出代码库已关联的分析方案 |
| `get-scheme` | 获取方案基本信息 |
| `get-scheme-checkprofile` | 获取方案规则配置详情（规则包+自定义规则） |
| `list-scheme-checkpackages` | 获取方案关联的规则包 |
| `add-scheme-checkpackages` | 为方案添加官方规则包 |
| `remove-scheme-checkpackages` | 从方案移除官方规则包 |
| `get-scheme-metric` | 获取方案度量配置 |
| `update-scheme-metric` | 修改度量配置（阈值、开关） |
| `enable-scheme-sca` | 为方案开启 SCA 代码审计 |

### 全局参数（每个命令均可用）
```
--server    TCA 服务地址 (env: TCA_SERVER；默认取 settings.yaml 的 server_url，SaaS 版默认 https://tca.tencent.com)
--org-sid   团队 org_sid（默认取 settings.yaml）
--team-name 项目组 team_name（默认取 settings.yaml）
--format    输出格式: json（默认）| pretty（可读）
```

令牌读取顺序: 环境变量 TCA_PLUGIN_TOKEN > 项目级 ./.codebuddy/.tca/settings.yaml 的 plugin_token > 全局 ~/.tca/<edition>/settings.yaml 的 plugin_token（CLI 只在内存中解码；不支持 --token 参数，详见 SKILL.md「认证与上下文」）

## 认证

### 认证头构造

CLI 自动用 `plugin_token` 中的 `user_id` / `token` 生成 TCA ticket 请求头（`TCA-USERID` / `TCA-TIMESTAMP` / `TCA-TICKET`），无需手动构造。

## 上下文获取

需要确定 `repo_id` 和 `scheme_id`：
```bash
# 搜索代码库获取 repo_id
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py search-repo --keyword {repo_name} --format pretty

# 列出该代码库已关联的方案
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-schemes --repo-id {repo_id} --format pretty
```

## 工作流

### Step 1: 查看方案详情

**目标**: 了解方案基本信息

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py get-scheme --repo-id {repo_id} --scheme-id {scheme_id} --format pretty
```

**返回信息**: 方案名称、支持语言、描述、状态

---

### Step 2: 查看规则配置详情

**目标**: 了解方案具体配置了哪些规则

```bash
# 方式1: 通过 checkprofile 查看完整规则列表（含每条规则的工具、严重级别）
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py get-scheme-checkprofile --repo-id {repo_id} --scheme-id {scheme_id} --format pretty

# 方式2: 查看关联的规则包
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-checkpackages --repo-id {repo_id} --scheme-id {scheme_id} --format pretty
```

**返回信息**:
- checkprofile: 关联的规则包 ID 列表 + 自定义规则详情（规则名、工具、严重级别）
- lintconf: 规则包名称和规则数量

---

### Step 3: 查看度量配置

**目标**: 了解圈复杂度阈值、重复代码开关等设置

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py get-scheme-metric --repo-id {repo_id} --scheme-id {scheme_id} --format pretty
```

**返回信息**:
- 圈复杂度阈值（min_ccn）：超过此值的方法会被标记
- 重复代码检测开关
- 代码统计开关

---

### Step 4: 修改度量配置

**目标**: 调整阈值或开关

```bash
# 修改圈复杂度阈值（例如从 20 改为 15）
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py update-scheme-metric --repo-id {repo_id} --scheme-id {scheme_id} --min-ccn 15

# 开启重复代码检测
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py update-scheme-metric --repo-id {repo_id} --scheme-id {scheme_id} --dup-scan on

# 关闭代码统计
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py update-scheme-metric --repo-id {repo_id} --scheme-id {scheme_id} --cloc-scan off

# 同时修改多项
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py update-scheme-metric --repo-id {repo_id} --scheme-id {scheme_id} --min-ccn 15 --dup-scan on
```

**注意**: 修改配置后，下次分析才会生效。建议修改后触发一次新的分析。

---

### Step 5: 调整方案规则包

**目标**: 为方案添加或移除官方规则包

```bash
# 查看当前方案关联的规则包
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-scheme-checkpackages --repo-id {repo_id} --scheme-id {scheme_id} --format pretty

# 查看平台可用的规则包（用于选择要添加的规则包）
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-checkpackages --format pretty

# 为方案添加规则包（支持多个，逗号分隔）
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py add-scheme-checkpackages --repo-id {repo_id} --scheme-id {scheme_id} --packages {pkg_id1},{pkg_id2}

# 从方案移除规则包
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py remove-scheme-checkpackages --repo-id {repo_id} --scheme-id {scheme_id} --packages {pkg_id1},{pkg_id2}
```

**注意事项**:
- 添加/移除的是官方规则包，自定义规则包需在平台页面操作
- 移除规则包后，该规则包中的规则将不再参与后续分析
- 建议操作前先通过 `list-scheme-checkpackages` 确认当前配置

---

### Step 6: 开启 SCA 代码审计

**目标**: 为方案开启第三方组件漏洞检测

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py enable-scheme-sca --repo-id {repo_id} --scheme-id {scheme_id} --format pretty
```

---

## 常见配置场景

| 用户需求 | 操作 |
|---------|------|
| "圈复杂度阈值太严了" | `update-scheme-metric --min-ccn {更大的值}` |
| "想开启重复代码检测" | `update-scheme-metric --dup-scan on` |
| "想知道用了哪些规则" | `list-scheme-checkpackages` |
| "想添加安全规则包" | `list-checkpackages` 查看可用规则包 → `add-scheme-checkpackages` 添加 |
| "想移除某个规则包" | `remove-scheme-checkpackages --packages {pkg_id}` |
| "想开启 SCA" | `enable-scheme-sca` |

## 错误处理

| 场景 | 处理方式 |
|------|---------|
| 方案不存在 | 列出可用方案让用户选择 |
| 无权修改（非管理员） | 提示联系方案管理员 |
| metricconf 接口不可用 | 提示该环境可能未部署此功能，引导用户在平台页面操作 |

## 后续引导

| 场景 | 引导 |
|------|------|
| 修改配置完成 | "配置已更新，可使用 `/analysis` 触发新分析验证效果" |
| 想选择规则包 | "可使用 `/rules` 查看推荐的规则包" |
| 想看配置效果 | "可使用 `/report` 查看分析结果" |
