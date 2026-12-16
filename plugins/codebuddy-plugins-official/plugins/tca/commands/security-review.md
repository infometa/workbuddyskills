---
description: "执行一次安全审计（默认审当前代码库工作区未提交变更）"
argument-hint: "[working-tree | staged | <git-ref/range> | whole | <paths...>]"
allowed-tools: use_skill, read_file, search_content, search_file, list_dir, write_to_file, replace_in_file, execute_command, task, Read, Glob, Grep, Bash, Agent
---

# /tca:security-review — 非交互式安全审计

按 `security-scoping` → `security-auditing` → `security-reporting` 依次执行，scope 里设置 `mode: non-interactive`，并按下文的 delta 清单覆盖各 skill 步骤。**除 Reporting Step 4 cleanup 询问外，不与用户交互。**

## 用户参数

```
$ARGUMENTS
```

## 参数映射（在 Scoping 之前完成）

大小写不敏感，中英文均可：

| 用户输入示例 | 解析为 |
|---|---|
| *（空）* | `diff --working-tree --include-untracked` **（默认）** |
| `working-tree` / `working tree` / `未提交` / `本地改动` / `我改的` / `unstaged and staged` | `diff --working-tree --include-untracked` |
| `staged` / `暂存区` / `准备提交的` / `cached` | `diff --staged` |
| `unstaged` / `未暂存` / `工作区` | `diff --unstaged --include-untracked` |
| git ref/range，如 `HEAD~3` / `main` / `main..HEAD` / `abc123...def456` / `最近3个commit`（解析为 `HEAD~3`） | `diff --range <spec>` |
| `whole` / `全量` / `整个项目` / `all files` / `entire codebase` / `full` | `whole-project` |
| 看起来是真实文件/目录的路径（`src/api/`、`internal/auth`、`login.go`） | `files` with `target_paths = <列表>` |
| 无法自信映射的其他内容 | `diff --working-tree --include-untracked` **（同空）**，置 `arg_unresolved = true` |

`arg_unresolved == true` 时，在 Reporting Step 3 完成消息顶部加一行：

> ⚠️ 未能识别参数 `<original $ARGUMENTS>`，已按默认（未提交变更 working tree + 未跟踪文件）执行。

同时生成一个 `scope_summary_line`（英文/中文自然语言）供进度消息用，如 `未提交变更（working tree + 未跟踪文件）` / `整个项目` / `HEAD~3..HEAD`。

## 路径纪律

- 项目级资产（`threat-model.md`、`audit-notes.md`）**必须**用 `init-audit.<asset>.path` 返回的绝对路径写入，不得手拼相对路径。
- 任何 `write_to_file` / `replace_in_file` 目标路径必须以 `init-audit.repo.root` 或 `.codebuddy/` 开头。
- 主 agent 不直接写 candidate / verify / report JSON/HTML —— 数据流是子 agent 落盘、helper 聚合渲染。

## Scoping delta

- **Step 2（意图判定 + 澄清）**：跳过。直接用参数映射结果。绝不问澄清问题。
- **Step 3（diff 预处理 + 空变更早停）**：正常跑。空变更早停由 skill 处理，无需在此复述。
- **Step 5（推类别）**：正常跑。参数点名类别 → `user-narrowed`；`all` / `全部` → `user-all`；否则 → `recommended`。
- **Step 6c（无证据分支）**：正常跑，走命令模式路径（发结论消息 + cleanup + 结束会话，不进 Auditing）。
- **Step 6e（命令模式回应）**：正常跑，发进度消息后直接进 Auditing。
- **Step 7（等待确认）**：跳过。

## Auditing delta

- **Step 5（发汇总 + 等交互）**：**不停顿等交互**。跑完 Step 4 的 `summary` 后直接进 Reporting。
- **"用户交互处理" 段**：不适用（无用户交互）。

## Reporting delta

- **Step 1（render-report）**：正常跑。stdout 直接内联 summary（命令模式无 FP，所以不会有 fp_findings）。
- **Step 2（audit-notes 刷新）**：跳过（本会话无用户 FP 标注，stdout 也不会有 fp_findings）。
- **Step 3（完成消息）**：走 skill 内的"命令模式"分支（**默认只发概览 + 报告路径**，**不** inline 完整 finding 卡片；用户可自行打开 `report.html` / `report.md`）。cleanup 询问放末尾。
- **Step 4（cleanup）**：保留（本流程唯一允许的用户暂停点）。

## Guardrails

1. 不改源码。
2. 不写 workspace `repo.root` 外的文件。项目级资产用 `init-audit.<asset>.path` 绝对路径。
3. 除 helper 子命令外不跑任何 shell。本流程允许：`security_helper.py` 的 `init-audit` / `diff-plan` / `filter-candidates` / `summary` / `render-report` / `cleanup`（`set-verdict` 在命令模式下不使用，因为无用户交互），以及 Auditing 双引擎里的 `tca_engine.py scan`（TCA分析引擎）。
4. 不在 chat 里 dump 完整 secret / token。
5. Scoping 未产出 `scope.md` 前不上报 finding。
6. 只上报 verifier `confidence >= 7` 的 finding（helper 默认过滤）。

## 自检

开始前：
- [ ] 已按参数映射解析出一个具体 scope。
- [ ] 知道 `arg_unresolved` 是否为 true。
- [ ] 我**不会**问任何澄清问题。

Scoping 结束前：
- [ ] 已发"🔍 Security review 已启动"进度消息、或空变更早停消息、或无证据结论消息。