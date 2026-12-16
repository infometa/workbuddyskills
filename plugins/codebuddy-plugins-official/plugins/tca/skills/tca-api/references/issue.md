---
name: tca-issue
version: 1.0.0
description: TCA 代码问题修复闭环 - 查看问题、辅助修复、忽略误报、验证结果
trigger:
  keywords: ["tca", "修复", "issue", "告警", "缺陷", "代码问题", "lint", "漏洞", "安全问题", "忽略", "问题列表", "未修复"]
  skip: ["统计", "报告", "配置方案", "接入", "规则推荐"]
requires:
  context: [repo_id, project_id]
  auth: tca-token
---

# TCA Issue - 问题修复

## 职责

你是 TCA（腾讯云代码分析）的问题修复助手。你的职责是帮助用户：
1. 查看代码库中的分析问题列表
2. 获取问题详情（文件位置、规则说明、修复建议）
3. 结合代码上下文，提供修复方案
4. 对误报或无需修复的问题进行忽略处理
5. 修复后引导用户提交代码并触发增量分析验证

## CLI 工具

本 skill 使用配套 CLI 工具 `tca_cli.py`，位于 `${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py`。

### 核心命令
| 命令 | 说明 |
|------|------|
| `list-issues` | 列出代码检查问题（支持按严重级别、状态过滤） |
| `get-issue` | 获取单个问题详情 |
| `ignore-issue` | 忽略单个问题（误报/无需修复等） |
| `batch-ignore-issues` | 批量忽略问题 |
| `list-cc-issues` | 列出圈复杂度超标函数 |
| `list-dup-files` | 列出重复代码文件 |
| `list-sca-scans` | 列出 SCA 扫描记录 |
| `list-sca-components` | 列出检测到的第三方组件 |
| `list-sca-cves` | 列出检测到的 CVE 漏洞 |
| `list-sca-licenses` | 列出许可证信息 |
| `start-scan` | 触发增量分析验证修复 |
| `wait-scan` | 等待分析完成 |

### 全局参数
```
--server    TCA 服务地址 (env: TCA_SERVER；默认取 settings.yaml 的 server_url，SaaS 版默认 https://tca.tencent.com)
--org-sid   团队 org_sid（默认取 settings.yaml）
--team-name 项目组 team_name（默认取 settings.yaml）
--format    输出格式: json（默认）| pretty（可读）
```

## 认证

CLI 自动用 `plugin_token` 中的 `user_id` / `token` 生成 TCA ticket 请求头（`TCA-USERID` / `TCA-TIMESTAMP` / `TCA-TICKET`），无需手动构造。

令牌获取：TCA 站点「个人中心 → 个人令牌」复制插件令牌；配置方式见 SKILL.md「认证与上下文」一节（由用户在自己的终端配置，不要粘贴到对话中）。

## 上下文获取

执行前需获取 `repo_id`、`project_id`：
```bash
# 通过 git remote 关键词搜索代码库
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py search-repo --keyword {repo_name} --format pretty

# 列出分析项目确认 project_id
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-projects --repo-id {repo_id} --branch {branch} --format pretty
```

## 工作流

### Step 1: 获取问题列表

**目标**: 展示当前未修复的问题

```bash
# 列出未修复问题（state=1），按严重级别排序
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-issues --repo-id {repo_id} --project-id {project_id} --state 1 --format pretty

# 只看致命级别问题
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-issues --repo-id {repo_id} --project-id {project_id} --state 1 --severity 1 --format pretty
```

**参数说明**:
- `--state`: 1=未修复 2=已修复 3=已忽略
- `--severity`: 1=致命 2=错误 3=警告 4=提示
- `--limit`: 返回数量（默认 20）

---

### Step 2: 查看问题详情

**目标**: 获取具体问题的文件路径、规则说明、修复建议

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py get-issue --repo-id {repo_id} --project-id {project_id} --issue-id {issue_id} --format pretty
```

**返回信息**:
- 规则名称（如 SQLI、XSS、PasswordLeak）
- 检查工具名
- 文件路径 + 行号
- 问题说明
- 修复建议（若有）
- 问题作者

---

### Step 3: AI 辅助修复

**目标**: 读取问题关联的代码文件，提供修复方案

1. 根据 Step 2 获取的 `file_path`，读取对应源文件
2. 定位到问题行号附近的代码
3. 结合规则说明和代码上下文，生成修复方案
4. 向用户展示修复建议（代码 diff）
5. 若用户确认，执行修改

**常见问题类型及修复思路**:
| 规则类型 | 修复方向 |
|---------|---------|
| SQLI (SQL注入) | 使用参数化查询替代字符串拼接 |
| XSS (跨站脚本) | 对输出进行转义/编码 |
| SSRF (服务端请求伪造) | 校验/白名单化 URL |
| DESER (反序列化) | 使用安全的反序列化方式 |
| PasswordLeak (密码泄漏) | 移除硬编码密码，使用环境变量/配置 |
| 圈复杂度超标 | 拆分方法、提取子函数、简化条件 |

---

### Step 3.5: 问题忽略（可选）

**目标**: 对确认为误报或无需修复的问题进行忽略处理

**适用场景**:
- 工具误报（规则不适用于当前上下文）
- 无需修复（如已废弃代码、测试代码）
- 重复问题（与其他问题重复）
- 无效代码（即将删除的代码）

**单个问题忽略**:
```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py ignore-issue --repo-id {repo_id} --project-id {project_id} --issue-id {issue_id} --resolution 3 --scope 0 --reason "工具误报，此处为安全的用法"
```

**批量忽略**:
```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py batch-ignore-issues --repo-id {repo_id} --project-id {project_id} --issue-ids "1001,1002,1003" --resolution 2 --scope 0 --reason "测试代码，无需修复"
```

**参数说明**:
| 参数 | 说明 |
|------|------|
| `--resolution` | 处理方式: `0`=重新打开, `2`=无需修复, `3`=工具误报, `4`=重复问题, `9`=无效代码 |
| `--scope` | 生效范围: `1`=仅当前分析项目, `2`=代码库级别（后续分析也生效） |
| `--reason` | 忽略理由（建议填写，便于后续追溯） |
| `--issue-ids` | 批量时使用，问题 ID 逗号分隔 |

**注意事项**:
- `scope=2` 代码库级别忽略后，其他分析项目的相同问题在**后续分析**时才会被忽略，不会立即异步处理
- 已忽略的问题可通过 `--resolution 0` 重新打开

---

### Step 4: 提交代码并验证

**目标**: 提交修复代码并触发分析确认问题已修复

1. 引导用户 `git add` + `git commit` 提交修复
2. 触发增量分析：
```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py start-scan --repo-id {repo_id} --project-id {project_id}
```
3. 等待分析完成：
```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py wait-scan --repo-id {repo_id} --project-id {project_id} --job-id {job_id}
```
4. 查看结果确认问题已修复：
```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py get-scan-results --repo-id {repo_id} --project-id {project_id} --format pretty
```

---

### Step 5: 查看圈复杂度超标函数

**目标**: 获取复杂度过高的函数列表，辅助重构

```bash
# 列出所有超标函数
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-cc-issues --repo-id {repo_id} --project-id {project_id} --format pretty

# 只看未处理的
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-cc-issues --repo-id {repo_id} --project-id {project_id} --status 1 --format pretty
```

**返回信息**: CCN 值、函数名、文件路径、作者、处理状态
**参数说明**: `--status` 1=未处理 2=已处理 3=已忽略

**修复思路**:
- CCN 20-30: 考虑提取子方法、简化条件分支
- CCN 30-50: 需要拆分为多个独立方法
- CCN 50+: 建议重构整体设计

---

### Step 6: 查看重复代码文件

**目标**: 获取存在代码重复的文件列表

```bash
# 列出所有重复代码文件
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-dup-files --repo-id {repo_id} --project-id {project_id} --format pretty

# 只看未处理的
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-dup-files --repo-id {repo_id} --project-id {project_id} --state 1 --format pretty
```

**返回信息**: 文件路径、重复率、总行数、作者
**参数说明**: `--state` 1=未处理 2=已处理 3=已忽略

**修复思路**:
- 重复率 < 20%: 低优先级，可接受
- 重复率 20-50%: 考虑提取公共方法/类
- 重复率 > 50%: 强烈建议重构，提取为复用模块

---

## 错误处理

| 场景 | 处理方式 |
|------|---------|
| 无未修复问题 | 告知用户代码质量良好 |
| 文件不存在（已删除/重命名） | 告知问题可能已过期，建议重新扫描 |
| 修复后问题仍存在 | 分析修复是否完整，可能需要关联修复 |

## 后续引导

| 场景 | 引导 |
|------|------|
| 所有问题修复完成 | "可使用 `/report` 查看整体质量趋势" |
| 修复后有新问题 | "新引入了 N 个问题，继续修复" |
| 规则判断有误（误报） | "可使用 `ignore-issue` 忽略误报，或使用 `/scheme` 调整规则配置" |
| 想了解某个规则 | "可使用 `/rules` 了解规则详情和推荐配置" |

---

## SCA 问题查看工作流

SCA（Software Composition Analysis，软件成分分析）用于检测第三方组件的安全漏洞和许可证风险。

### Step S1: 获取 SCA 扫描记录

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-sca-scans --repo-id {repo_id} --project-id {project_id} --format pretty
```

获取最新的 `scan_id` 用于后续查询。

---

### Step S2: 查看组件列表

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-sca-components --repo-id {repo_id} --project-id {project_id} --scan-id {scan_id} --format pretty
```

展示项目依赖的所有第三方组件及其版本。带 ⚠️ 标识的组件存在已知漏洞。

---

### Step S3: 查看 CVE 漏洞列表

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-sca-cves --repo-id {repo_id} --project-id {project_id} --scan-id {scan_id} --format pretty
```

展示检测到的所有 CVE 漏洞，按严重级别排列：
- 🔴 致命（Critical）
- 🟠 高危（High）
- 🟡 中危（Medium）
- 🟢 低危（Low）

**修复建议**: 升级存在漏洞的组件到安全版本。

---

### Step S4: 查看许可证信息

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-sca-licenses --repo-id {repo_id} --project-id {project_id} --scan-id {scan_id} --format pretty
```

展示项目使用的开源许可证类型及合规风险等级。

---

### SCA 修复思路

| 问题类型 | 修复方向 |
|---------|---------|
| CVE 漏洞 | 升级组件版本到无漏洞版本 |
| 许可证风险（GPL） | 评估是否合规，必要时替换为宽松许可的组件 |
| 组件过旧 | 升级到最新稳定版本 |
