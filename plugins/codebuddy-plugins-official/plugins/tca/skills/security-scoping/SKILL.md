---
name: security-scoping
description: 仅当安全审计会话开始时使用（用户消息明确表达对当前代码库进行安全审计的意图，如"审下代码"、"audit this project"）。运行意图判定、按需澄清、生成/复用威胁模型、推荐审计类别，产出 scope 块供确认。
allowed-tools: read_file, list_dir, search_content, write_to_file, replace_in_file, execute_command, ask_followup_question, AskUserQuestion
---

# Scoping 阶段

审计会话首屏、或后续无活动 scope 时的审计意图消息，走本 skill。

## Step 1：init-audit + 加载历史上下文

首个动作，先于任何澄清和探索：

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py init-audit
```

stdout 是 JSON。关键字段：

- `audit_id`：`yyyyMMdd-HHmm`，用作 `<audit_id>/scope.md` 等目录名。
- `repo.root` / `repo.is_git`：workspace 绝对路径 / 是否 git 仓库。
- `repo.files`：字符串。精确数字（如 `"2340"`）或 `"large"`（≥8000）。仅 Step 6 提示大规模用；不进 scope 块。
- `env`：os + runtime 快照。原样嵌入 scope 块。
- `threat_model`：`_project/threat-model.md` 的存在性 + 新鲜度，决定 Step 4 的 `modeling_depth`。
- `audit_notes` / `index`：项目级历史文件存在性标志（`_project/audit-notes.md` / `_project/index.json`）。
- `path_filters`：本次审计生效的统一路径过滤规则（AI推理引擎与 TCA分析引擎共用）。`default_groups`（默认过滤分组的中文名，含测试文件）、`include` / `exclude`（settings.yaml 的 `regex_include` / `regex_exclude`）、`error`（用户规则非法时的原因，此时已退回默认规则）、`filtered`（整仓实际命中的被过滤目录 / 文件统计）、`notice`（给用户看的提示行，Step 6 原样展示）。`repo.files` 已是过滤后的文件数。

每个存在性字段返回 `{exists, path}`。`path` 是绝对路径，无论 `exists` 为 true 或 false 都会填上——写入时直接用它，无需拼接。

接着加载 `exists: true` 的历史文件：

- `index` → `read_file` 简读一眼 `audits` 数组长度（历史审计数量），不深读单条。
- `audit_notes` → `read_file` 全读，内容供 Auditing 阶段注入 discovery task prompt。
- `threat_model` → 延后到 Step 4 再全读。

三个都 false 就是首次审计，无需加载。

## Step 2：意图判定 + 按需澄清

针对下面的规则给每个维度打分。无明确信号 → **不明**。

### 明确信号

**`target` 明确**——消息含以下任一：
- 整体范围关键词：`整个项目` / `全量` / `whole project` / `entire codebase` / `full audit` 等
- diff/commit 引用：任何 git ref（`HEAD~N` / `main` / SHA），或 `最近 N 次 commit` / `staged` / `未提交` / `recent changes` 等
- 至少一个具体路径、文件、目录、模块名（`src/api/`、`internal/auth`、`login.go`）

**`categories` 明确**——消息点名任何漏洞类别或子类（`SQL 注入` / `认证` / `crypto` / `deser` / `ssrf` 等）。

**`severity` 明确**——消息点名阈值（`只看高危` / `only high` / `>= medium`）。

只有通用动词（`审` / `审计` / `audit` / `check` / `review`）不算。`帮我审下这个项目` / `check security` **所有维度都不明**。

### 动作规则

- `target` 不明 → **必须**问。不猜、不默认整项目。
- `target = diff` 但范围模糊（`审我改的代码` / `audit my changes`）→ **必须**问。
- `target` 明确且范围清晰 → 进 Step 3。
- `categories` 不明 → **不问**；Step 5 自动推荐，用户在确认时可调整。
- `severity` 不明 → **不问**；默认 `medium`，用户在确认时可调整。

**每轮只问一个问题**。scope 和 diff 范围都需要澄清时，先问 scope，下一轮再问 diff。拿不准时宁可多问一轮，也不要自行假设 scope。

scope 确认前只允许调用 `init-audit`（已跑）和 `diff-plan`。不要用 `list_dir` / `read_file` / `search_content` 做探索。仓库很大时可在澄清问题里引用 `repo.files` 的数字，不要自己编。

**澄清方式**：所有澄清问题均通过 `ask_followup_question` 或 `AskUserQuestion` 弹结构化选择题，不以纯文本方式澄清。弹窗自带文本框，用户可仅点选项、仅输文本、或选项 + 追加文本；`answers` 分别形如 `<label>` / `<自由文本>` / `<label>, <自由文本>`，按语义解析即可；label 未命中时当自由文本走原意图判定。

**question 措辞约束**：若某个选项需要用户补充信息，question 里必须显式提示“选中 xx 后请在文本框追加 xx”，否则用户看不到线索。下方各弹窗给出的 question 参考文案已含此提示，可原样使用或轻微改写，但不要省略“追加”这段引导。

### 2a. Scope 澄清（target 不明）

三选一，选项：`整个项目` / `最近变更` / `指定路径`。

question 参考文案：

> 请选择本次审计的范围。如果想指定具体文件或目录，请在下方文本框追加路径（多个用逗号或空格分隔），例如：`src/`、`internal/auth`。

answers → target：`整个项目` → `whole-project`；`最近变更` → `diff`（进 2b）；`指定路径` 带追加路径 → `files` + `target_paths`；`指定路径` 无追加 → 追问一次路径。

### 2b. Diff 模式澄清（target=diff，模式不明）

四选一，选项：`全部本地改动` / `仅暂存区` / `仅未暂存` / `已提交范围`。

question 参考文案：

> Diff 审计的具体范围？如果想审「已提交范围」，请在下方文本框追加范围。支持自然语言（如"最近5次提交"、"对比 main 分支"）或 git 语法（如 `HEAD~5..HEAD`、`main..HEAD`、SHA range）。

自然语言 range → git ref：`最近 N 次提交` → `HEAD~N`；`对比 X 分支` → `X...HEAD`；已是 git 语法则原样传入。

**untracked 追问**：仅当结果为 `全部本地改动` 或 `仅未暂存` 时，再弹一次是/否问是否包含未跟踪（全新）文件，默认否。此弹窗无追加输入需求，question 直接问即可。

### diff-plan 参数映射

必须**恰好一个**模式 flag：

| 用户选择（2b） | flag |
|---|---|
| 全部本地改动 | `--working-tree` |
| 仅暂存区 | `--staged` |
| 仅未暂存 | `--unstaged` |
| 已提交范围 | `--range <spec>` |

`--range` 直接接受：`HEAD~3`（N commit）、`main`（对比分支）、`A..B`、`A...B`。单 ref 会被脚本内部规范化为 `<ref>...HEAD`。

untracked 追问为 `是` → 追加 `--include-untracked`（仅 `--working-tree` / `--unstaged` 下有意义）。

**禁止**直接调用 `git log` / `git rev-parse` / `git status` 等原生 git 命令，所有模式与范围都交给 `diff-plan` 处理。

## Step 3：diff 预处理 + 空变更早停（仅 target=diff）

`target != diff` 时跳过本步。

跑 `diff-plan`：

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py diff-plan \
    <mode flag> [--include-untracked] \
    --out-dir .codebuddy/.tca/deep/<audit_id>/diff
```

stdout 拿：`mode`（或 `range`）填 scope 块的 `diff_range`；`stats.total` / `stats.included` / `stats.skipped` 用于早停判断和后续消息；`path_filter_notice` 是被统一过滤规则跳过的变更文件提示（按规则分组，含示例路径），diff 模式下 Step 6 用它**替代** `init-audit.path_filters.notice` 展示。被跳过的文件在 `manifest.json` 里为 `bucket=skipped`，`skip_reason` 为规则分组 key（`ide` / `tca` / `deps` / `build` / `lock` / `binary` / `tests` / `user-exclude` / `user-include`）。

### 空变更早停

`stats.total == 0` 或 `stats.included == 0`（所有变更都被跳过）→ 提前结束整个审计：

1. 跑 cleanup 清中间文件：
   ```
   python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py cleanup \
       --audit-id <audit_id> --commit
   ```
2. 发一条消息告知用户，直接退出本次审计。

消息模板：

```
ℹ️ 本次 scope 内没有可审计的代码变更。

   Scope:  <scope 摘要>
   <若 stats.total > 0 但全被跳过:>
   共发现 <total> 个变更文件，全部被跳过：<跳过原因分布，如 2 binary / 3 tests>
   如需强制审计这些文件，请重新指定路径，如 `<具体路径列表>`。
   <若 stats.total == 0:>
   工作区 / 指定范围内没有变更。如要审整个项目，请指定 `whole` 或 `整个项目`；
   如要审已提交范围，请指定 ref，如 `HEAD~5..HEAD`。
```

## Step 4：建立或复用威胁模型

读 Step 1 payload 里的 `threat_model` 字段：

- `exists && fresh` → `modeling_depth = reuse`（直接复用）
- 否则 → `modeling_depth = refresh`（需刷新）。同时将 `threat_model.reason`（如 `not_exists`、`12 commits > 100`、`45 days > 30`）带到 Step 6，让用户能看到刷新原因。

### 4a. 复用已有模型

`read_file` 读 `init-audit.threat_model.path` 全文，装入工作记忆，供 Step 5 使用。

### 4b. 刷新模型

先做项目栈探测，轻量：

1. `list_dir` workspace 根目录和 `src` 顶层前 3 层（或等价目录）。
2. 读最多 5 个存在的技术栈标记文件：`package.json`、`pnpm-lock.yaml`、`requirements.txt`、`pyproject.toml`、`go.mod`、`pom.xml`、`Cargo.toml`。
3. `search_content` 搜 HTTP 路由装饰器、`sanitize` / `validate` / `auth` 类文件名。

推断并记录：
- `project_type`：`web-backend` | `frontend` | `cli-lib` | `mobile` | `mixed`
- `project_stack`：识别到的语言 / 框架
- **入口点**：HTTP 路由 / CLI 命令 / MQ 消费者的位置与数量
- **敏感 sink**：SQL / 命令执行 / 文件 I/O / 模板渲染 / 反序列化 / 外发 HTTP / XML 解析

然后 `write_to_file` 到 `init-audit.threat_model.path`（helper 返回的绝对路径，永远填充；**不要**手拼相对路径）。模板：

```markdown
# 项目威胁模型

<!-- TCA Agent 自动生成。用户在 `## 用户覆盖` 里的编辑会被保留。 -->

- **最后更新**: <ISO datetime>
- **最后审计**: <audit_id>
- **生成自 commit**: <当前 HEAD short sha，或 "unknown">

## 技术栈
- 语言: <检测到>
- 框架: <检测到>
- 关键库: <检测到>

## 入口点
- <kind>: <位置模式>

## 敏感 Sink
- <kind>: <库 / 模式>

## 现有安全工具
- <path:function> — <作用>（<已验证 | 未验证>）

## 信任边界
- <不可信来源>
- <可信来源>

## 推荐审计类别
- <category tag，每条一行理由>

## 用户覆盖
<!-- 用户手动写入的备注，跨刷新保留。 -->
<!-- 刷新已有模型时，本节从旧文件原样保留。 -->
```

刷新已有模型时：先 `read_file` 旧文件，抽出 `## 用户覆盖` 段原样保留，用新内容 + 保留段覆盖写入。

## Step 5：推类别

产出 `recommended_categories`。快速判断，不要做智能安全审计。

- **whole-project / files**：从威胁模型的 `## 敏感 Sink` 和 `## 入口点` 推，有证据才推。
- **diff（`stats.included <= 10`）**：读 manifest 拿变更清单，结合文件路径命名（如 `auth/` / `api/` / `db/` / `crypt` / `parse`）和威胁模型 sink，抽样看 1-3 个最可能敏感的变更佐证后推。
- **diff（`stats.included > 10`）**：**不读 manifest**，直接以威胁模型的敏感 sink 和入口点为依据推。精细判断交给 discovery。
- 都没证据 → 空列表（走 Step 6c 无证据分支）。

`all_supported_categories` 覆盖 auditing 支持的全部类别：`injection.sql` / `injection.command` / `injection.template` / `injection.path-traversal` / `injection.xxe` / `auth` / `crypto` / `deser` / `ssrf` / `sensitive-data`。用户回复 `all` 时启用全集。

## Step 6：写 scope.md + 回应用户

### 6a. 确定 `categories` 和 `categories_source`

- 用户说 `all` / `全部` / `所有类别` → `categories = all_supported_categories`，`source = user-all`。
- 用户点名具体类别 → `categories = <该列表>`，`source = user-narrowed`。
- 其他 → `categories = recommended_categories`，`source = recommended`。

### 6b. 写 `<audit_id>/scope.md`

内容为一个 YAML 代码块：

```yaml
scope:
  audit_id: <Step 1>
  mode: interactive | non-interactive        # 主 agent 触发为 interactive；/tca:security-review 命令触发为 non-interactive
  target: whole-project | diff | files
  diff_range: <见下>                          # 仅 target=diff
  # diff_range 取值：
  #   - "working-tree" / "staged" / "unstaged" —— 未提交模式
  #   - "<A>...<B>" 或 "<A>..<B>"              —— 已提交范围
  # （单 ref --range 如 `main` 会规范化为 `main...HEAD`）
  diff_include_untracked: true | false        # 仅 target=diff 且模式为 working-tree/unstaged
  target_paths: [...]                         # 仅 target=files
  project_type: <auto-detected>
  project_stack: [<auto-detected>]
  categories: [<最终生效列表>]
  recommended_categories: [<Step 5>]
  all_supported_categories: [<全部已知类别的并集>]
  categories_source: recommended | user-all | user-narrowed
  severity_threshold: medium
  modeling_depth: reuse | refresh
  env: <Step 1 里的 env 对象，原样嵌入>
  path_filters:                               # 取自 init-audit.path_filters，Auditing 拼 discovery prompt 用
    default_groups: [<default_groups>]
    include: [<include>]
    exclude: [<exclude>]
```

### 6c. 无证据分支（`recommended_categories == []` 且 `categories_source == recommended`）

diff 模式下 Step 5 未识别到任何敏感操作时，跳过常规的 6d / 6e，走本分支。

**交互模式**：先发上下文消息（下方模板），再弹窗询问三选一：`直接结束` / `强制审全部类别` / `指定要审的类别`。

question 参考文案：

> 本次 diff 未识别到明显敏感操作。如何继续？如果想指定具体要审的类别，请选中最后一项后在下方文本框追加类别名（逗号分隔），例如：`crypto, deser`。

上下文消息：

```
本次 diff 未识别到明显敏感操作（无 SQL / 命令执行 / 认证 / 加密 / 反序列化 / SSRF / 敏感数据处理相关迹象）。

Scope: <scope 摘要>
Files: <stats.included> 个变更文件
```

Step 7 处理 answers：`直接结束` → 跑 cleanup 后结束；`强制审全部类别` → `categories = all_supported_categories`, `source = user-all`；`指定要审的类别` 带追加 → 解析类别名, `source = user-narrowed`；无追加则追问；其他自由文本走原意图判定。

**命令模式**：直接发结论消息并结束（不进 Auditing / Reporting）：

```
✅ 已完成快速评估

   Scope:  <scope 摘要>
   Files:  <stats.included> 个变更文件
   Result: 本次变更未涉及常见的安全敏感操作，未发现明显安全风险。

   如需强制审全部类别或复审，切换到 TCA Agent（`TCA`）交互式指定。
```

结束前跑 cleanup：

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py cleanup \
    --audit-id <audit_id> --commit
```

### 6d. 交互模式回应（常规）

回复分两部分，使用与用户一致的语言。

**Part 1 — 审计摘要**，固定结构，字段顺序和格式如下：

```
🔍 审计摘要

- 范围：<scope 一句话，如 "整个项目（约 2340 个文件）" / "diff：working-tree，5 个变更文件" / "指定路径：src/api/, internal/auth"）>
- 项目：<project_type>，<project_stack 逗号连接>
- 路径过滤（AI推理引擎与 TCA分析引擎一致）：
  - <过滤提示行：diff 模式用 diff-plan 的 `path_filter_notice`，其余用 init-audit 的 `path_filters.notice`，每行一条原样列出>

推荐审计类别（<N>）：
- <中文名>
- ...

已跳过类别（<K>）：
- <中文名>
- ...
（若 K=0 则整段省略）
```

**类别 tag → 中文名**（固定映射，摘要里直接写中文名）：

- `injection.sql` → SQL 注入
- `injection.command` → 命令执行注入
- `injection.template` → 模板注入
- `injection.path-traversal` → 路径穿越
- `injection.xxe` → XML 外部实体注入（XXE）
- `auth` → 认证与会话管理
- `crypto` → 加密算法与密钥使用
- `deser` → 不安全反序列化
- `ssrf` → 服务端请求伪造（SSRF）
- `sensitive-data` → 敏感数据泄露

推荐类别之外的 `all_supported_categories` 一律列入"已跳过"，不写跳过理由。

**路径过滤提示**是必显项（用户需要知道哪些文件不会被审）。若 `path_filters.error` 非空，提示行首条即为规则错误说明，务必展示。用户想额外排除目录 / 只审部分路径时，告知在项目 `.codebuddy/.tca/settings.yaml` 写 `regex_exclude`（如 `'docs/.*,examples/.*'`）或 `regex_include`，修改后重新发起审计。默认过滤规则当前不支持关闭（即使用「指定路径」指向 `build/` 等目录也会被过滤），如实告知用户。

**规模感知**：`repo.files == "large"` / diff `stats.included` 明显大 / 大仓跑 whole-project 时，摘要末尾追加一行："⚠️ 代码规模较大，本次审计可能耗时数十分钟。如需缩小范围，可在下方选择「自由调整」。"

**Part 2 — 确认询问**，用 `ask_followup_question` 或 `AskUserQuestion` 弹三选一。

**常规情况**（`categories_source == recommended` 或 `user-narrowed`），选项：`确认开审` / `强制审全部类别` / `自由调整`。

question 参考文案（`<N>` 用推荐类别数量填入）：

> 确认按上述推荐启动审计？如果想调整（改类别、改范围、改威胁模型深度等），请选中「自由调整」后在下方文本框追加你的调整说明，例如："加 ssrf"、"只审注入"、"改成 HEAD~5..HEAD"。

选项 description：

- `确认开审` — 按推荐的 `<N>` 个类别启动
- `强制审全部类别` — 跑全部 `<M>` 个支持类别
- `自由调整` — 在文本框追加调整说明

**`categories_source == user-all` 时**（用户上一轮已选 all），选项措辞和 question 措辞相应调整——比如去掉 `强制审全部类别` 这个冗余项、把 `确认开审` 措辞对齐当前状态。具体表达自行发挥，只需满足：仍是"确认 / 自由调整"骨架，不静默进 Auditing。

### 6e. 命令模式回应（常规）

不问确认，发一条进度告知后**直接进 Auditing**：

```
🔍 Security review 已启动
   Audit ID: <audit_id>
   Scope:    <scope_summary_line>       ← 来源: <argument | default>
   Files:    <N>                        ← diff 模式用 stats.included；whole-project 用 repo.files
   Filters:  <过滤提示行，同 6d 的路径过滤，每行一条缩进列出>

   Categories: <effective list>         ← <recommended | user-all | user-narrowed>
   Threat model: <reuse | refresh (<reason>)>  → `<init-audit.threat_model.path>`
   <若命令有 arg_unresolved>: ⚠️ 未能识别参数 "<original>"，已用默认 scope
   <若规模较大>:
   ⚠️ 代码规模较大，本次审计可能耗时数十分钟。如需缩小范围，请中止后重新指定，例如：
      /tca:security-review staged
      /tca:security-review src/api/
```

## Step 7：等待确认

- **交互模式**（answers 来自 6d/6c 弹窗或用户直接文本）：
  - 肯定回复（弹窗 `确认开审` label / 文本 `确认` / `开审` / `ok` / `可以` / ...）→ 进 Auditing。
  - 弹窗 `强制审全部类别` label / 文本 `all` / `全部` → 设 `categories = all_supported_categories`、`source = user-all`，简短重述后进 Auditing（无需再一轮确认）。
  - 弹窗 `直接结束` label / 文本 `退出` / `跳过`（仅 6c 无证据分支下有意义）→ 跑 cleanup 后结束会话。
  - 弹窗 `自由调整, <说明>` / `指定要审的类别, <类别>` / 或纯文本字段调整 → 解析调整意图，更新 scope 块，重新走 6d 弹窗确认。
  - `自由调整` 无追加 → 追问一次"你想调整什么"。
  - `project_type` 变更 → 只改字段，**不**自动刷新威胁模型（除非用户明说 `重新建模` / `re-model`）。
  - 明显不耐烦（`别啰嗦` / `直接开审` / `skip`）→ 视为确认，静默进 Auditing。
- **命令模式**：跳过，直接进 Auditing（或已在 6c 结束）。

## 退出条件

进 Auditing 需要同时满足：

- 用户已确认（显式或不耐烦式）——命令模式跳过此条。
- 若 `target=diff`：`<audit_id>/diff/manifest.json` 已生成且 `stats.included > 0`。
- `recommended_categories` 非空，或用户已选择 `all` / 指定类别。
