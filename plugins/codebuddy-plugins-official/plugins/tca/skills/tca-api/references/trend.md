---
name: tca-trend
version: 1.0.0
description: TCA 趋势分析 - 查看代码质量各维度的变化趋势
trigger:
  keywords: ["tca", "趋势", "变化", "历史", "对比", "恶化", "改善", "门禁变化", "scans", "质量趋势"]
  skip: ["修复", "接入", "配置方案", "规则推荐"]
requires:
  context: [repo_id, project_id]
  auth: tca-token
---

# TCA Trend - 趋势分析

## 职责

你是 TCA（腾讯云代码分析）的趋势分析助手。你的职责是帮助用户：
1. 查看分析项目的扫描历史和各维度趋势变化
2. 分析代码检查问题数、圈复杂度、重复代码率、代码行数的走势
3. 追踪质量门禁通过情况的变化
4. 查看 SCA（软件成分分析）漏洞趋势

## CLI 工具

本 skill 使用配套 CLI 工具 `tca_cli.py`，位于 `${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py`。

### 核心命令
| 命令 | 说明 |
|------|------|
| `list-scan-history` | 获取扫描历史趋势（代码问题/CC/重复率/代码行/门禁） |
| `list-sca-scans` | 获取 SCA 扫描历史趋势（漏洞风险变化） |
| `get-scan-results` | 获取最新一次扫描的详细数据 |
| `quick-overview` | 一键获取概览（自动解析上下文） |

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

```bash
# 一键解析上下文
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py resolve-context --keyword {repo_name} --branch {branch} --format pretty

# 或分步获取
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py search-repo --keyword {repo_name} --format pretty
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-projects --repo-id {repo_id} --format pretty
```

## 工作流

### Step 1: 查看代码扫描趋势

**目标**: 查看多次扫描的各维度数据变化

```bash
# 查看最近 10 次扫描的趋势
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-scan-history --repo-id {repo_id} --project-id {project_id} --format pretty

# 查看更多历史（如最近 20 次）
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-scan-history --repo-id {repo_id} --project-id {project_id} --limit 20 --format pretty
```

**输出内容**:
- 表格形式展示每次扫描的数据：
  - 日期
  - 问题新增数 / 修复数
  - 圈复杂度超标方法数
  - 重复代码率
  - 代码行数
  - 质量门禁状态（✅/❌/⚠️）
- 趋势摘要：自动对比最新和最早记录，展示各指标变化方向

**趋势解读**:
| 指标 | ⬆️ 上升含义 | ⬇️ 下降含义 |
|------|------------|------------|
| 问题新增 | 代码质量恶化，引入新缺陷 | 新代码质量好 |
| CC 超标 | 代码复杂度增加 | 重构有效 |
| 重复率 | 复制粘贴代码增多 | 代码复用改善 |
| 代码行数 | 项目规模增长 | 代码精简/清理 |

---

### Step 2: 查看 SCA 漏洞趋势

**目标**: 了解第三方组件安全风险的变化

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-sca-scans --repo-id {repo_id} --project-id {project_id} --format pretty
```

**输出内容**:
- 每次 SCA 扫描的时间、扫描文件数
- 各风险级别的漏洞数量变化：High / Medium / Low
- 可观察：升级组件后漏洞数是否减少

---

### Step 3: 查看当前最新状态

**目标**: 获取最新一次扫描的详细数据作为基准

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py get-scan-results --repo-id {repo_id} --project-id {project_id} --format pretty
```

---

### Step 4: 趋势分析建议

根据趋势数据给出建议：

| 观察到的趋势 | 建议 |
|-------------|------|
| 门禁持续❌ | 问题持续未修复，建议使用 `/issue` 逐个修复或 `/scheme` 调整阈值 |
| CC 超标持续增加 | 代码复杂度增长，建议重构超标方法 |
| 重复率上升 | 建议提取公共模块减少复制粘贴 |
| SCA 高危漏洞未变 | 建议升级存在漏洞的第三方组件 |
| 代码行数快速增长 | 正常增长可接受，但需关注伴随的质量指标 |
| 全部指标稳定 | 代码质量保持良好 |

---

## 使用场景

| 用户问题 | 推荐操作 |
|---------|---------|
| "最近代码质量怎么样？" | `list-scan-history` 查看趋势 |
| "门禁为什么一直不过？" | `list-scan-history` 看门禁历史 + `get-scan-results` 看当前门禁详情 |
| "我们的安全漏洞有改善吗？" | `list-sca-scans` 看漏洞数变化 |
| "圈复杂度是不是越来越高了？" | `list-scan-history` 看 CC 列变化 |
| "重复代码有没有减少？" | `list-scan-history` 看重复率列变化 |
| "项目代码量增长了多少？" | `list-scan-history` 看代码行列变化 |

## 后续引导

| 场景 | 引导 |
|------|------|
| 趋势恶化 | "可使用 `/issue` 查看具体问题并修复" |
| 想调整门禁标准 | "可使用 `/scheme` 调整质量门禁阈值" |
| 想重新扫描 | "可使用 `/analysis` 触发新的分析" |
| 想看具体问题列表 | "可使用 `/issue` 查看代码检查/CC/重复代码问题" |
