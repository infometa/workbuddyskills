---
name: tca-quick-setup
version: 1.0.0
description: TCA 快速配方案 - 根据项目语言和框架快速组装分析方案
trigger:
  keywords: ["tca", "快速配置", "新建方案", "组装方案", "初始化方案", "推荐方案", "如何配置", "首次配置"]
  skip: ["修复", "查看问题", "趋势", "报告"]
requires:
  context: [repo_id]
  auth: tca-token
---

# TCA Quick Setup - 快速组装方案

## 职责

你是 TCA（腾讯云代码分析）的方案配置向导。你的职责是帮助首次使用 TCA 的用户：
1. 了解项目的语言和框架
2. 从已有规则包中匹配适合的规则包
3. 组装出一个完整的分析方案（代码检查 + 度量 + 可选 SCA）
4. 建议合理的度量配置（圈复杂度阈值、重复代码、代码统计）

## CLI 工具

### 核心命令
| 命令 | 说明 |
|------|------|
| `list-schemes` | 列出代码库已有方案 |
| `list-checkpackages` | 查看方案已关联的规则包 |
| `create-project` | 创建分析项目（绑定方案） |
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

## 工作流

### Step 1: 了解项目信息

询问用户或自动检测：
- **语言**: 项目主要使用什么编程语言？(java/python/cpp/Go/js/php 等)
- **框架**: 是否有特定框架？(Spring/Django/Express/ThinkPHP 等)
- **关注点**: 主要关注什么？(安全/代码规范/质量缺陷/全面检查)
- **是否需要编译**: 项目是否有编译环境？(Java/C++ 项目可开启编译型规则)

---

### Step 2: 查看已有方案（避免重复）

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-schemes --repo-id {repo_id} --format pretty
```

如果已有匹配的方案，建议直接使用而非新建。

---

### Step 3: 查看方案规则包配置

```bash
# 查看某个方案的规则包
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py list-checkpackages --repo-id {repo_id} --scheme-id {scheme_id} --format pretty
```

**推荐策略**:

| 项目类型 | 推荐规则包组合 |
|---------|--------------|
| Java Web 项目 | 【Java】基础规则包 + Xcheck 推荐安全规则包 + 敏感信息扫描 |
| Java 项目（有编译） | 【Java】推荐规则包 + 【Java】代码规范 + 安全规则 |
| Python 项目 | 【Python】推荐规则包 + 敏感信息扫描 |
| Python Django | 【Python】推荐规则包 + Django 安全规则 + 敏感信息扫描 |
| Go 项目 | 【Go】强化安全规则 + 开源社区代码安全 + 敏感信息扫描 |
| C/C++ 项目 | 【C/C++】代码质量缺陷 + 基础安全 + CWE 漏洞检测 |
| JavaScript/TypeScript | 【JavaScript】基础安全 + TypeScript 基础安全 + 敏感信息扫描 |
| PHP 项目 | 【PHP】安全检查 + 敏感信息扫描 |
| 全面检查（任意语言） | 开源社区代码安全 + 敏感信息扫描 + license 分析 |

---

### Step 4: 输出推荐配置

向用户展示推荐的方案配置摘要：

```
📋 推荐方案配置

项目: {项目名} ({语言})
关注点: {安全/规范/全面}

🔍 代码检查规则包:
  1. {规则包名} (id={id}) - {说明}
  2. {规则包名} (id={id}) - {说明}
  ...

📊 度量配置（建议开启）:
  ├── 圈复杂度: 开启（阈值 20）
  ├── 重复代码: 开启
  └── 代码统计: 开启

🔐 SCA 代码审计: {✅ 建议开启 / ⚠️ 平台不支持}

💡 下一步:
  1. 使用已有方案 {推荐方案名}(id={id})
  2. 或在 TCA 平台创建方案并关联以上规则包
  3. 创建分析项目: /analysis
```

---

### Step 5: 开启 SCA（如果支持且用户需要）

```bash
# 为方案开启 SCA 代码审计
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_cli.py enable-scheme-sca --repo-id {repo_id} --scheme-id {scheme_id} --format pretty
```

---

## 度量配置建议

| 配置项 | 建议值 | 说明 |
|--------|--------|------|
| 圈复杂度阈值 (min_ccn) | 20 | 超过 20 的方法标记为超标，可根据团队习惯调整到 15-30 |
| 重复代码检测 (dup_scan) | 开启 | 检测代码复制粘贴 |
| 代码统计 (cloc_scan) | 开启 | 统计代码行数变化 |
| SCA 代码审计 | 开启（如平台支持） | 检测第三方组件漏洞和许可证风险 |

## 标签说明

TCA 规则包通过标签分类：
| 标签 | 含义 |
|------|------|
| 推荐 | 官方推荐，稳定可靠 |
| 安全 | 安全漏洞检测 |
| 规范 | 代码风格和编码规范 |
| 基础 | 基础检查能力 |
| 增强 | 增强能力（可能需要 license） |
| 开源 | 基于开源工具 |

## 后续引导

| 场景 | 引导 |
|------|------|
| 方案选择完成 | "可使用 `/analysis` 创建分析项目并启动首次扫描" |
| 想调整方案 | "可使用 `/scheme` 修改规则包或度量配置" |
| 想了解规则详情 | "可使用 `/rules` 查看工具和规则说明" |
| 扫描完想看结果 | "可使用 `/report` 或 `/trend` 查看分析结果" |
