---
name: security-reporting
description: 用户请求生成或归档审计报告时使用，或所有类别完成、用户同意收尾时。产出 HTML / MD / SARIF 三份报告，同时刷新项目级 FP 备忘。
allowed-tools: read_file, search_content, write_to_file, replace_in_file, execute_command, ask_followup_question, AskUserQuestion
---

# Reporting 阶段

本阶段产出：

- `<audit_id>/report.html`：推荐浏览器打开
- `<audit_id>/report.md`：AI / 终端 / IDE 预览
- `<audit_id>/report.sarif`：CI / VSCode SARIF Viewer / IDE 面板
- `_project/audit-notes.md`：项目级 FP 备忘（仅当本会话有用户标 FP 时刷新）
- `_project/index.json`：项目级审计索引，由 helper 自动维护

## 前置条件

- Auditing 完成（`candidates/<domain>/*.json` 和 `verifications/*.verify.json` 已就位）。
- 用户已请求结束本次分析（或被询问后同意）。
- `audit_id` 已知。

三份报告完全由 helper 脚本从 JSON 聚合渲染，AI 只按需 `read_file` 消费。

## Step 1：render-report

调 helper 一次生成所有报告产物：

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py render-report \
    --audit-id <audit_id>
```

调用产物：

- 存在需上报的 finding 时，生成 `report.html` / `report.md` / `report.sarif` 三份报告；
- 无 finding 时，仅生成 `report.sarif`（空 results 数组，CI 仍能消费），不生成 html / md；
- 将本次审计条目写入 `_project/index.json`；

### stdout 结构（`total > 0` 时）

```json
{
  "written": true,
  "total": <int>,
  "html_path":  ".codebuddy/.tca/deep/<audit_id>/report.html",
  "md_path":    ".codebuddy/.tca/deep/<audit_id>/report.md",
  "sarif_path": ".codebuddy/.tca/deep/<audit_id>/report.sarif",
  "index_path": ".codebuddy/.tca/deep/_project/index.json",
  "summary": {
    "audit_id": "...",
    "total": <int>,
    "audited_categories": ["injection", "auth", ...],
    "by_domain":   {"injection": {"total": N, "high": H, "medium": M, "low": L}, ...},
    "by_severity": {"高": H, "中": M, "低": L},
    "by_verdict":  {"TP": T, "FP": F, "FixLater": FL, "未定": U},
    "high_findings": [{"id": "f-injection-1", "location": "src/api.ts:42", "description": "..."}, ...]
  },
  "fp_findings": [
    {"id": "f-auth-2", "file": "src/auth/x.ts", "line": 12, "category": "auth.jwt.no_verify",
     "description": "...", "verdict_reason": "内部服务调用...", "verdict_source": "user"}
  ]
}
```

`fp_findings` 仅当本次有 FP 判定时存在，供 Step 2 消费。

### stdout 结构（`total == 0` 时）

```json
{
  "written": false,
  "total": 0,
  "reason": "no_findings",
  "sarif_path": "...",
  "index_path": "...",
  "summary": {...}
}
```

`written: false` 表明未生成 html / md。

### 可选参数

- 需要把 FP 卡片也写进报告：追加 `--include-fp`。
- 需要降低置信度门槛：追加 `--min-confidence 5`（默认 7）。

一般不传，仅在用户明确要求时使用。

## Step 2：刷新 audit-notes.md（仅当 stdout 含 `fp_findings` 时）

`_project/audit-notes.md` 是项目级的自然语言 FP 备忘，供未来审计在 Scoping 阶段读取，用于抑制重复 FP。仅当 Step 1 stdout 存在 `fp_findings` 且数组非空时执行本步；否则整步跳过。

TP / FixLater 不写入——真问题会被修复，写进备忘只是噪声。

数据源直接是 Step 1 stdout 的 `fp_findings` 数组（含 `id / file / line / category / description / verdict_reason / verdict_source`）。

### FP 理由来源

`verdict_reason` 字段：

- `verdict_source == "user"`：用户显式给的理由，直接使用。
- `verdict_source == "ai-inferred"`：AI 推断，`verdict_reason` 以 `[AI-inferred]` 前缀开头，原样保留。
- 罕见情况下 `verdict_reason` 为空：从 finding description 上下文推断，前缀加 `[AI-inferred]`。

### 加载 - 合并 - 写回

1. `read_file` `.codebuddy/.tca/deep/_project/audit-notes.md`；不存在时用下方模板。
2. 原样保留 `## 用户覆盖规则` 段（若存在），先提取，最后原样嵌回。
3. 合并本会话 FP 到 `## 已确认的误报模式`：
   - 按 finding `category`（完整 `domain.subcategory` tag）分组。
   - 已存在该类别段：追加新示例位置；理由是全新的才新增 bullet，同一模式不建重复 bullet。
   - 不存在该类别段：新建段，标题为一句话模式描述。
   - bullet 简短、聚焦模式。每个 bullet 不超过 2-3 个代表位置，不列全部。
4. 更新 header：`- **最后更新**`（ISO datetime）、`- **最后审计**`（audit_id）。
5. `write_to_file` 一次覆盖 `_project/audit-notes.md`。`## 用户覆盖规则` 段原样在末尾。

### 空文件模板

```markdown
# 项目审计备忘

<!-- TCA Agent 维护，用户可编辑。审计开始时读取；本次会话产生新 FP 时在 Reporting 阶段覆盖写回。 -->

- **最后更新**: <ISO datetime>
- **最后审计**: <audit_id>

## 已确认的误报模式（避免再报）

### <category tag> · <一行模式描述>
- <一句话理由>。代表位置：`path/to/file.py:LINE`, `path/to/other.py:LINE`.

## 用户覆盖规则
<!-- 用户书写的指导。本段跨刷新原样保留。 -->
```

### 规则

- 一次审计只 `write_to_file` 一次；helper CLI 不参与本文件。
- 不写结构化字段（置信度、严重级、代码片段）——备忘给 AI 消费，这些字段审计时可重新推断。
- 不写 TP / FixLater。
- 无 FP 时不动本文件。

## Step 3：完成消息

会话内的分析结果概要在这里给出。所有数字直接从 Step 1 stdout 的 `summary` 字段取，不重复调 helper。

> **报告入口只有 `report.html` / `report.md` / `report.sarif` 这三份**——TCA 命中已通过 candidates/verify 管线并入其中（`引擎贡献` 行体现 TCA 占比）。**不要**额外提及或链接 `tca-report/`（`tca_report.json` / `scan_status.json`；客户端自带的原始 `index.html` 已在扫描后由 `tca_engine.py` 自动删除，从未落盘保留）：它是TCA分析引擎自身解析用的原始中间产物，内容与合并后报告重复且不含 AI 复核标注，作为"报告"展示给用户会造成混淆，且已在 Step 4 清理白名单内、审计结束后会被清掉。

### 交互模式

```
✅ 审计完成，报告已生成：

📄 `<html_path>`（浏览器打开查看）
📝 `<md_path>`（终端 / IDE 预览）
🔧 `<sarif_path>`（CI / SARIF Viewer）

**概要**
- 总 findings：<summary.total>（<summary.by_severity.高> 高 / <summary.by_severity.中> 中 / <summary.by_severity.低> 低）
- 判定分布：<summary.by_verdict.TP> TP / <summary.by_verdict.FP> FP / <summary.by_verdict.FixLater> FixLater / <summary.by_verdict.未定> 待定
- 引擎贡献：AI推理引擎 <summary.by_source.ai|0> 条 / TCA分析引擎 <summary.by_source.tca|0> 条（其中双引擎印证 <summary.by_source.ai_and_tca|0> 条）
- 已审计类别：<summary.audited_categories 列表>
- 跳过类别：<summary.skipped_categories 列表或 "无">

<若 written == false（total==0），将上述整段替换为一行：>
✅ 审计完成。本次未发现符合置信度阈值的问题，未生成 HTML 报告（SARIF 仍已产出：`<sarif_path>`）。已审计类别：<summary.audited_categories 列表>。

<若 Step 2 执行了（有 FP）:>
- 已归纳 <fp_findings 长度> 个误报模式到 `_project/audit-notes.md`

<若 summary.high_findings 非空:>
**建议优先处理**
- <id> `<location>` <一行描述>
- ...

需要进一步讨论某条 finding，或切 Craft Mode 修复吗？
```

### 命令模式

命令模式默认只发概览 + 报告路径，不展开完整 finding 卡片。用户可自行选择：

- 打开 `report.html` 浏览
- `cat report.md` 或 IDE 预览 `report.md`
- 或让 AI 展开（回复"详细列出所有 finding"、"展开 f-injection-3" 等），此时 AI `read_file` `report.md` 或具体 candidate / verify JSON

消息结构：

1. 头部：`✅ 完成` + 报告路径（html / md / sarif 三行）。若 `arg_unresolved`，最上方加一行未识别参数告知。
2. 摘要行：`Scope / Categories / Findings`（数字来自 Step 1 stdout.summary）+ high_findings 一行摘要（`<id> <location> <一行描述>`）。
3. `total == 0` 时跳过 finding 摘要段，头部去掉 html / md 两行（未生成），只保留 sarif 一行加一句"本次审计未发现符合置信度阈值的问题"。
4. 引导语：`完整列表见 report.md / report.html。需要展开某条、切 Craft Mode 修复、或标注误报，直接告诉我。`
5. Cleanup 询问（Step 4）放在最末尾。

## Step 4：清理中间文件

审计目录下的中间产物在报告写完后可清理：`diff/`、`candidates/`、`verifications/`、`tca-report/`（以及历史遗留的 `candidates-filtered.md` / `report-body.html`）。diff-heavy 场景下 `diff/` 单目录可能几十 MB；`tca-report/`（TCA分析引擎自身解析用的原始中间产物，findings 已并入 `report.{html,md,sarif}`，从未对用户展示）也可能较大。

**保留不清理**：`report.html` / `report.md` / `report.sarif`、`scope.md`、`_project/**`。

不要自己跑 `rm`、不要自己拼路径，一律通过 helper `cleanup` 子命令。

### 4.1 dry-run 探测

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py cleanup \
    --audit-id <audit_id> --dry-run
```

stdout JSON：`total_files` / `total_size_bytes` / `targets: [{path, type, exists, files, size_bytes}]`。

- `total_files == 0` → 整步跳过，不再提清理。
- 否则进 4.2。

### 4.2 询问用户

追加到 Step 3 消息末尾（用户语言），要点：

- 将删除什么：白名单目录及其文件数、大小（`exists == true` 的）。
- 保留什么：三份报告（`report.html` / `report.md` / `report.sarif`）、`scope.md`、`_project/**`。
- 可释放空间（以 `36.5 MB` 之类可读单位呈现）。
- 命令模式：以告知性文案提示，不弹窗：

  ```
  🧹 本次产生的中间文件占用 <可读大小>（<文件数> 个文件）。
     回复 `清理` / `ok` 释放；忽略或回复其他则保留（`.codebuddy/.tca/deep/<audit_id>/` 下的 diff / candidates / verifications / tca-report）。
     报告（html / md / sarif）、scope.md 及项目级历史资产（`_project/**`）不受影响。
  ```

- 交互模式：调用 `ask_followup_question` 或 `AskUserQuestion` 弹二选一：`清理` / `保留`。问题里说清将删除什么、释放多少空间。

发完消息 / 弹窗后停下等回复，不要直接执行 `--commit`。

### 4.3 用户回复处理

- 肯定（弹窗 `清理` label / 文本 `清理` / `清` / `ok` / `yes` / `删` / `可以` 等）→ 调 `cleanup --commit`，回一行确认（如 `已清理 XX MB，报告保留完好`）。
- 其他回复（弹窗 `保留` label、沉默、任何否定文本）→ 不真删，审计视为完成，不再追问。

### 4.4 规则

- 每次会话最多一次 `--dry-run` + 一次 `--commit`。
- `cleanup` 幂等，对已清理目录重跑 `--commit` 是 no-op。
- `cleanup --commit` 之后 `verifications/` 已被删，本 audit 不再支持追加 `set-verdict`（会报 `verify.json not found`）。用户此后仍想改判定时，如实回复"审计中间态已清理，无法追加判定；若要更新报告请重新发起审计"，不要尝试重建 verify.json，也不要直接改 report 文件。

## 退出条件

- 有 finding 时三份报告已写；零 finding 时已明确告知用户未生成 html / md（sarif 仍有）；
- 会话有用户标 FP 时 `audit-notes.md` 已刷新，否则未动；
- `_project/index.json` 已由 helper 自动更新；
- 用户已获完成通知（含分析结果概要）；
- 已 dry-run 询问 cleanup（`total_files == 0` 时跳过）；`--commit` 仅在用户明确同意后执行。
