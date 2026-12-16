---
name: security-auditing
description: 确认安全审计范围后，执行双引擎漏洞发现和验证。AI推理引擎：发现委派给并行的 `security-discovery` 子 agent（每类别一个，各自写候选 JSON）。TCA分析引擎：并发跑静态扫描子进程（`tca_engine.py`，无需 LLM），把命中转成同格式候选 JSON（domain=tca）。两路候选统一走 helper `filter-candidates` 预过滤 + 并行的 `security-verify` 子 agent（每候选一个，写 verify JSON）做对抗式复核降噪。
allowed-tools: use_skill, read_file, search_content, search_file, list_dir, write_to_file, replace_in_file, execute_command, task
---

# Auditing 阶段（双引擎）

跨所有 `scope.categories` 执行审计，**AI推理引擎（`security-discovery` 子 agent）与 TCA分析引擎（`tca_engine.py` 静态扫描子进程）并发发现**，两路候选汇入同一条候选 JSON 管线，统一走 helper `filter-candidates` 预过滤后并行 `security-verify` 子 agent 对抗验证。**Discovery / TCA / Verify 全部 `write_to_file` 落盘**；主 agent 只负责编排 spawn、调 helper 聚合 / 渲染、转述给用户处理。类别间不停顿。

## 前置条件

- 用户已确认 scope。
- `<audit_id>/scope.md` 存在。
- `_project/threat-model.md` 存在。
- `scope.target == "diff"` 时：`<audit_id>/diff/manifest.json` 存在。
- `.codebuddy/agents/` 下存在 `security-discovery` 和 `security-verify`。

任一条不满足则**不进入**本阶段，报告差距并回到 Scoping。

> （可选）TCA分析引擎：`tca_engine.py` 随插件提供（物料按当前版本配置 `tca_engine_config_<edition>.py` 获取：Docker 镜像 / 二进制客户端 / config.ini），无需额外前置；未配齐完整配置（`plugin_token` + `org_sid` + `scheme_id`，私有化版另需 `server_url`）时自动回退「默认安全分析方案」。

### TCA分析引擎启用判定

进入 Step 1 之前，基于 Scoping 阶段落入 `scope.md` 的 `env.runtimes` 快照（来自 `security_helper.py init-audit`）做一次**事前决策**，决定是否发起 TCA 扫描子进程：

| 条件 | 决策 |
|---|---|
| `env.runtimes.python3 == null` | **跳过 TCA**（`tca_engine.py` 是 Python 脚本，无 python3 一定无法启动）。原因记为「缺 python3 runtime」。 |
| `env.tca.engine_script == null` | **跳过 TCA**（插件尚未安装 `tca_engine.py`，一定无法启动）。原因记为「插件 tca_engine.py 未就绪」。 |
| **Docker 不可用**（`env.runtimes.docker == null` 或 `env.runtimes.docker.daemon_running == false`）**且** `env.tca.local_cli == null` | **仍然启动 TCA**，走二进制模式；仅此时在 Step 1 启动消息里追加一行提示：「Docker 不可用（未安装 或 daemon 未启动）且本地 CLI 未就绪，首次需下载（约 30-50MB），可能耗时数分钟」。 |
| 其它情况（包含「Docker 不可用但本地 CLI 已就绪」） | 正常并发启动 TCA，不额外提示。 |

> **`env.runtimes.docker` 字段结构**（`init-audit` 产出）：
> - `null`：docker CLI 未安装（PATH 里找不到）。
> - `{"cli": "<x.y.z>", "server": null, "daemon_running": false}`：CLI 装了但 daemon 没启（常见于 macOS Docker Desktop 未启动），**TCA Docker 模式依然不可用**。
> - `{"cli": "<x.y.z>", "server": "<x.y.z>", "daemon_running": true}`：真正可用。
>
> 因此判断"**Docker 可用**"的唯一正确方式是 `env.runtimes.docker 不为 null 且 daemon_running == true`。仅看"`docker != null`"会把"CLI 装了但 daemon 没开"误判为可用，导致 Step 1 发起 TCA 时白白等 Docker 探测失败后才降级。

> **`env.tca` 字段结构**（`init-audit` 产出，取代之前依赖额外 shell 探测的方案）：
> - `plugin_root`：插件根目录绝对路径（形如 `/Users/xxx/.codebuddy/plugins/security`）。helper 从自身 `__file__` 回溯得到，不依赖子进程环境变量。Step 1c spawn `security-tca` 时直接把此值塞进 task prompt 的 `plugin_root` 字段即可。
> - `engine_script`：`<plugin_root>/tools/tca_engine.py` 存在→绝对路径；不存在→`null`（→ 事前跳过 TCA）。
> - `edition`：当前版本（`"saas"` 或 `"private"`），与 `tca_engine.py` 使用同一套决议规则：项目级 `.codebuddy/.tca/settings.yaml` 的 `edition` > `~/.tca/active_edition` > 默认 `saas`。
> - `edition_source`：版本来源（`project_settings` / `pointer` / `default`；`cli` 仅出现在显式传参时），供启动消息说明"当前使用 XX 版（来源：…）"。
> - `tca_home`：当前版本通用物料根目录绝对路径（`~/.tca/<edition>`）。主 agent 不需自行映射，可直接取用。
> - `local_cli`：**只探测当前 edition 对应的单一路径**——`<tca_home>/binary_mode/codedog/codepuppy`（Windows 下名为 `codepuppy.exe`）：命中→绝对路径，未命中→`null`。**绝不"任一命中即算就绪"**——用户可能同时存在 saas / private 等多个目录，任一命中会让横幅谎称 CLI 已就绪，而 `tca_engine.py` 实际按当前 edition 重新下载。仅用于「是否提示首次下载耗时」，不影响是否启动 TCA（`pull_tca_client()` 会自行按需下载）。

> **本地 CLI 就绪与否**仅在此处作为「是否需要对用户提示首次耗时」的开关使用；不影响是否启动 TCA（`pull_tca_client()` 会自行按需下载）。

**事后兑底**（与事前判定叠加，不冲突）：`security-tca` 子 agent 返回 `tca: failed, ...`（Docker 与二进制均失败等）或 **`candidates/tca.summary.json` 未生成**时，视 tca 为**未启用/失败**，Step 5 汇总里标注「TCA分析引擎：跳过（原因）」，**降级为仅 AI推理引擎，不阻塞**。

**注意区分两种零候选状态**（Step 5 汇总里必须区分呈现，不要一律标"跳过"）：

| 状态 | 判定依据 | Step 5 汇总里的展示 |
|---|---|---|
| **未启用 / 跳过**（事前跳过 / 子 agent 失败 / 命令非零退出） | `candidates/tca.summary.json` **不存在** | `TCA分析引擎：跳过（<原因>）` |
| **扫描完成、无命中**（`testcase/` 目录本身就没漏洞） | `tca.summary.json` 存在且 `count: 0` | `TCA分析引擎：✓ 无命中` |
| **扫描完成、有命中** | `tca.summary.json` 存在且 `count > 0` | 作为一个 category 行呈现，例如 `tca: N findings (xH yM zL)` |

## 流程总览

双引擎发现产物汇入同一条 candidate JSON 管线，仅 helper `filter-candidates` 集中处理则内合并与预过滤，主 agent 侧不参与去重与过滤逻辑：

1. **Step 1**：同一条回复里并发 spawn 所有 `security-discovery` 子 Agent + 一个 `security-tca` 子 Agent（两路都走 `task` 异步派发，candidate JSON 各自落盘，保留 domain-local ID `f-<domain>-N` / `f-tca-N`）。
2. **Step 2**：调 helper `filter-candidates` 一次拿到去重 + 预过滤后的 `passed` 清单（含每条候选 JSON 路径）。不分配全局 ID。
3. **Step 3**：为 `passed` 里每条候选并行 spawn `security-verify` 子 Agent（verify JSON 各自落盘）。
4. **Step 4**：调 helper `summary` 拿聚合统计。
5. **Step 5**：发汇总消息，等用户交互；用户标 verdict 时调 helper `set-verdict` upsert 到对应 verify.json 的 `user_verdict` 字段。

> **跨引擎去重**由 helper `filter-candidates` 预过滤阶段同时完成（同文件 + 行差 ≤ 3 + 同 category 时将 tca / AI 同一漏洞合并，保留置信度更高的那一条并将另一条记为 `merged_into`），主 agent 无需自己读候选去重。具体合并规则见 helper 实现。

## Step 1：并行发现（AI推理引擎 + TCA分析引擎，一次并发发起）

**本 Step 有两路发现引擎必须并发启动**：N 个 `security-discovery` 子 Agent（AI推理引擎，每个类别一个）+ 1 个 `security-tca` 子 Agent（TCA分析引擎，内部跑 `tca_engine.py` 静态扫描）。**除非 TCA 已被"TCA分析引擎启用判定"事前跳过（`env.runtimes.python3 == null` 或 `env.tca.engine_script == null`）**，否则两路都必须发起，缺一不可。

> **就绪信息已内化到 `scope.md`**：`init-audit` 产出的 `env.runtimes.*` + `env.tca.{plugin_root, engine_script, edition, tca_home, local_cli}` 已经提供了 Step 1 需要的所有就绪信息。主 agent **不需要**也**不允许**在 Step 1 里额外发 `execute_command` 去 `test -f` / `echo $CODEBUDDY_PLUGIN_ROOT`——直接从 scope.md 读即可，避免多一次审批弹窗。

按下面两个子步骤依次执行（既无 Step 1a 探测命令，也无 Step 1d 日志回显命令）：

### Step 1b：就绪汇报 + 启动横幅（合并成一条消息发给用户）

依据 `scope.env.runtimes.docker` + `scope.env.tca.local_cli` 判断 TCA 运行模式：

| `env.runtimes.docker` 状态 | `env.tca.local_cli` | 本次 TCA 模式 |
|---|---|---|
| `{"daemon_running": true, ...}` | 任意 | **Docker 模式**（首选） |
| `null`（未安装）或 `daemon_running == false` | 非 `null`（已就绪） | **二进制模式**（回退本地 CLI） |
| Docker 不可达 | `null`（未就绪） | **二进制模式**（首次需下载客户端） |

> 判定只看 `env.runtimes.docker.daemon_running` 与 `env.tca.local_cli` 两个字段。仅看"`docker != null`"会把"CLI 装了但 daemon 没开"误判为可用。

按模式发对应的启动横幅（都合并进**一条**用户可见消息）：

**Docker 模式**：
```
[Auditing] TCA分析引擎和本地 CLI 均已就绪，本次走 Docker 模式（daemon 可达）。启动双引擎发现（并发）：
  AI推理引擎（security-discovery）：
  ├── injection
  ├── auth
  └── crypto
  TCA分析引擎（Docker 模式）：
  └── tca  (scope: diff | whole-project | <目录>)
```

**二进制模式（本地 CLI 已就绪）**：
```
[Auditing] TCA分析引擎和本地 CLI 均已就绪，本次走二进制模式（Docker 不可用）。启动双引擎发现（并发）：
  AI推理引擎（security-discovery）：
  ├── injection
  ├── auth
  └── crypto
  TCA分析引擎（二进制模式）：
  └── tca  (scope: diff | whole-project | <目录>)
```

**二进制模式（本地 CLI 未就绪，首次下载）**：
```
[Auditing] TCA分析引擎已就绪，本地 CLI 尚未下载；本次走二进制模式，首次需下载客户端（约 30-50MB），可能耗时数分钟。启动双引擎发现（并发）：
  AI推理引擎（security-discovery）：
  ├── injection
  ├── auth
  └── crypto
  TCA分析引擎（二进制模式，首次下载客户端）：
  └── tca  (scope: diff | whole-project | <目录>)
```

**TCA 被事前跳过**（`env.runtimes.python3 == null` 或 `env.tca.engine_script == null`）：
```
[Auditing] TCA分析引擎跳过（原因：缺 python3 runtime），本次仅启动 AI推理引擎发现（并发）：
  AI推理引擎（security-discovery）：
  ├── injection
  ├── auth
  └── crypto
  TCA分析引擎：
  └── 跳过（原因：缺 python3 runtime）
```

### Step 1c：同一条回复里并发 spawn 所有子 agent（TCA × 1 + AI discovery × N）

**关键指令**：把 `security-tca` `task` spawn + 所有 `security-discovery` `task` spawn **全部放在同一条回复里发出**，让 IDE 层面异步并发调度。**不要**分两条回复串行发。

**发送顺序（重要）**：在同一条回复里，**`security-tca` 必须放在并发 task 列表的第一位**，然后才是 N 个 `security-discovery`。原因：TCA 子 agent 内部要跑 Docker pull / 客户端下载 / quickinit / quickscan 等长耗时子进程，早一点派发能让它与 AI discovery 真正充分重叠。两路子 agent 都走 `task` 派发，天然并发运行，主 agent 只在所有 task 全部返回后才继续 Step 2。TCA 被事前跳过时，只发所有 discovery `task`，跳过 TCA `task`。

#### TCA分析引擎（先发）：spawn 一个 `security-tca` 子 agent

**在并发 task 列表中放第一位**。TCA 扫描通过 spawn 一个 `security-tca` 子 agent 来跑（**不再**由主 agent 直接 `execute_command`）。这样两路引擎都走 `task` 异步派发，IDE 天然并发调度，彻底避免 `execute_command` 阻塞主 agent 导致 TCA 与 AI discovery 事实串行的问题。TCA 子 agent 内部要跑 Docker pull / 客户端下载 / quickinit / quickscan 等长耗时子进程，**放在列表第一位发起**能让它与后面 N 个 AI discovery 充分重叠。

`security-tca` 子 agent 内部只做一件事：把 task prompt 里的参数拼成一条 `python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py scan ...` 命令用自己的 `execute_command` 跑掉，然后转述结果。不做 LLM 推理、不改参数。

TCA task prompt 模板（占位符 `<...>` 用具体值替换；按分析模式二选一填 `manifest_path` / `scope_path`，另一个不写；`plugin_root` 是**必填**且必须为绝对路径）：

```
## TCA分析引擎

plugin_root:     <直接从 scope.env.tca.plugin_root 读，形如 /Users/xxx/.codebuddy/plugins/security。helper _detect_tca_assets 从自身 __file__ 回溯得到>
audit_id:        <audit_id>
scope_mode:      manifest | full | path
manifest_path:   .codebuddy/.tca/deep/<audit_id>/diff/manifest.json      # 仅 scope_mode=manifest 填
scope_path:      <相对 workspace 根>                                              # 仅 scope_mode=path 填
report_dir:      .codebuddy/.tca/deep/<audit_id>/tca-report
candidates_dir:  .codebuddy/.tca/deep/<audit_id>/candidates/tca/

按上述参数跑一次 tca_engine.py scan（用 plugin_root 拼绝对路径调用，不要依赖 $CODEBUDDY_PLUGIN_ROOT），
把命中按 discovery 同 schema 逐候选写到 candidates_dir。执行过程要把 tca_engine.py 的完整 stderr 保留下来，
在最终消息里回传给主 agent 转述给用户。最终消息返回：
    tca: ok, mode=<docker|binary>, issues=<n>, candidates=<n> -> <candidates_dir>
    [日志文件: <report_dir 同级的 tca.log>]
    [关键进度: <tca_engine.py stderr 里的关键行，如镜像拉取 / 客户端下载 / Step 进度等>]
```

**为什么 `plugin_root` 必填**：子 agent 进程不继承主 agent 的 `$CODEBUDDY_PLUGIN_ROOT` 环境变量，直接用 `${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py` 会 shell 展开成 `/tools/tca_engine.py`（空前缀），命令必然失败。所以主 agent 必须把 `scope.env.tca.plugin_root` 的实际值显式塞进 task prompt（该字段已在 Scoping 的 `init-audit` 阶段由 helper `_detect_tca_assets` 从自身 `__file__` 回溯得到，不依赖子进程的环境变量）。

`scope_mode` 与分析模式的映射：
- 分析模式 = **diff** → `scope_mode: manifest`，附 `manifest_path`
- 分析模式 = **whole-project** → `scope_mode: full`
- 分析模式 = **用户指定目录 / 文件** → `scope_mode: path`，附 `scope_path`

TCA 要点：
- `security-tca` 子 agent 内部拼命令时会自带 `--source-dir . --no-memory --format json --emit-candidates-dir <candidates_dir> --audit-id <audit_id>`，并统一在命令尾附 `2>&1 | tee .codebuddy/.tca/deep/<audit_id>/tca.log`，主 agent 无需关心具体 CLI 参数。
- `tca_engine.py` 自行探测 Docker / 二进制模式、拉镜像、执行扫描、解析报告，并把命中按 discovery 同 schema 逐候选写到 `candidates/tca/f-tca-N.json`（含 `candidates/tca.summary.json`）：domain=`tca`，本地 ID 用 `f-tca-N`。结构化扫描产物（`tca_report.json` / `scan_status.json`）落在 `<audit_id>/tca-report/`，完整过程日志落在 `<audit_id>/tca.log`；TCA 客户端自带的原始 `index.html` 已在 `tca_engine.py` 解析完 JSON 后自动删除，**不会落盘保留**，统一以插件口径对外呈现。
- **`tca-report/` 是纯内部中间产物，不对用户展示**：TCA 命中已经通过 `candidates/tca/*.json` 并入统一的 discovery/verify 管线，最终随 AI推理引擎结果一起渲染进 `report.html` / `report.md` / `report.sarif`——**这是智能安全审计唯一对用户呈现的报告**。主 agent 在 Step 5 汇总、Reporting 完成消息、以及任何转述里，**都不要**提及、链接或建议用户打开 `tca-report/`（原始 `index.html` 已不存在；剩余的 `tca_report.json`/`scan_status.json` 内容与合并后报告存在重复且缺少 AI 复核标注，展示会造成困惑）；仅当 TCA 扫描失败需要排障时，才可在失败说明里提一句 `tca-report/scan_status.json` 供高级用户自行定位原因。
- **耗时不对等**：TCA 首次要拉 Docker 镜像 / 下载客户端，可能明显慢于 AI discovery（几分钟～十几分钟），属正常；`task` 异步派发后与 discovery 并发跑，主 agent 只需等最后一个 task 返回即进入 Step 2。
- **转述给用户**：`security-tca` 子 agent 返回的消息里会附带 `[日志文件]` 和 `[关键进度]` 两段（包含 `tca_engine.py` 的所有 `[security-scan]` 前缀进度行、错误行等）。主 agent 在把 TCA 结果发给用户时，**必须把这两段原样贴出来**——原来直接 `execute_command` 时这些进度是用户可见的，现在改走子 agent 后必须靠回传+转述才能让用户看到。不要只贴那一行 `tca: ok, ...` 摘要。
- **容错不阻塞**：`security-tca` 子 agent 返回 `tca: failed, ...` 或 `candidates/tca.summary.json` 未生成时，视 tca 为**未启用/失败**（不同于"跑成功但无命中"），Step 5 汇总里标注「TCA分析引擎：跳过（原因）」，继续用 AI推理引擎结果。失败时的关键进度更要转述给用户看，方便定位问题。区分规则详见"TCA分析引擎启用判定"章节的"事后兑底"表格。

#### AI推理引擎（后发）：为 `scope.categories` 每个类别 spawn 一个 `security-discovery`

在并发 task 列表中接在 `security-tca` 之后，依次列出。

类别 → domain skill / domain tag 映射：
- `injection`（或子 tag 如 `sql` / `command` / `template` / `path-traversal` / `xxe`）→ `security-injection-audit`，domain tag = `injection`
- `auth` / `authn` / `session` → `security-auth-audit`，domain tag = `auth`
- 其他类别 → 无专用 skill，子 agent 走通用方法，domain tag = 类别名本身

Discovery task prompt 模板（占位符 `<...>` 用具体值替换；`分析模式` 行 diff 模式发 `diff` 并附 manifest 三行，其余模式省略 manifest 段）：

```
## 类别
<category-name>   (domain tag: <domain>)

## Domain Skill
<domain-skill-name>   (如 security-injection-audit；无则留空)

## 审计 Scope
<inline scope yaml 块>

## 威胁模型要点
<inline _project/threat-model.md 里相关段>

## 分析范围
分析模式: diff | whole-project | 用户指定目录或文件
<diff 模式追加：>
manifest_path: .codebuddy/.tca/deep/<audit_id>/diff/manifest.json
diff_dir: .codebuddy/.tca/deep/<audit_id>/diff/
included_count: <stats.included，从 Step 3 diff-plan 的 stdout 拿>

## 路径过滤（与 TCA分析引擎同一份规则，不审以下文件）
默认过滤: <scope.path_filters.default_groups，顿号连接>
追加过滤: <scope.path_filters.exclude，逗号连接；为空写「无」>
仅包含:   <scope.path_filters.include，逗号连接；为空写「不限」>
规则为基于项目根的相对路径正则（整串匹配）。

## 输出契约
candidates_dir: .codebuddy/.tca/deep/<audit_id>/candidates/<domain>/
summary_path:   .codebuddy/.tca/deep/<audit_id>/candidates/<domain>.summary.json

按指定 schema 在指定目录中写入候选 JSON（每候选一个文件）+ 一份 domain summary，最终消息返回：
    written: <count> candidates -> <candidates_dir> (domain=<domain>)
```

### Step 1d：提示用户 TCA 日志文件位置（**不发** `execute_command`）

**背景**：`security-tca` 子 agent 是 `task` 派发的，其最终消息在 IDE 对话页里会被折叠隐藏，用户看不到 `tca_engine.py` 的过程日志。子 agent 已经在跑扫描时用 `2>&1 | tee .codebuddy/.tca/deep/<audit_id>/tca.log` 把完整过程日志落盘了。

**主 agent 要做的**：在 Step 1c 所有 task 返回后、进入 Step 2 之前，**在自己的文字回复里**加一小段提示，把日志文件路径告诉用户，让 ta 需要时自己去查看。**不要**发 `execute_command` cat / grep / tail 日志——过程日志内容较长，回显会刷屏、也提供不了实时性（TCA 早跑完了）。

**提示文案模板**（原样嵌入主 agent 的当前回复正文即可，一两行；TCA 事前被跳过时不发这段）：

```
TCA 执行日志已落盘：`.codebuddy/.tca/deep/<audit_id>/tca.log`（需要查看扫描过程 / 排查失败原因时可以打开该文件）。
```

`security-tca` 子 agent 返回 `tca: failed, ...` 时，同样只提示 `tca.log` 路径，不额外解释失败——原因用户会自己在日志里看到。

## Step 2：预过滤 + 汇总候选（一次 helper 调用）

discovery / TCA 全部返回后，调 helper 一次拿到**已经过滤好、去重完成**的待验证清单。**主 agent 不 read_file 逐个读候选**——所有过滤 / 跨引擎去重逻辑都在 helper 侧确定性执行。

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py filter-candidates \
    --audit-id <audit_id>
```

stdout 是一份 JSON：

```json
{
  "audit_id": "...",
  "total_candidates": <int>,
  "passed": [
    {"id": "f-injection-1", "domain": "injection",
     "cand_path": ".codebuddy/.tca/deep/<audit_id>/candidates/injection/f-injection-1.json"},
    ...
  ],
  "dropped": {
    "invalid_json": N, "missing_file": N, "missing_location": N,
    "low_confidence": N, "low_severity_low_confidence": N,
    "path_filtered": N
  },
  "dropped_details": [...],
  "path_filter_notice": ["已按路径过滤规则丢弃候选（第三方依赖 / 虚拟环境）：2 条，如 vendor/x.go、..."],
  "normalizations": {"count": <int>, "by_domain": {...}},
  "thresholds": {"min_confidence": 6, "low_severity_min_confidence": 8}
}
```

候选 ID **保持 domain-local 形态**（`f-injection-1` / `f-auth-3`），全流程贯穿，不再另行分配全局 ID。

### 一行日志告知用户（丢弃数 > 0 时）

从 `dropped` 字段取数字直接组装消息：

```
[Filtering] 丢弃 <dropped_total> / 通过 <len(passed)>：<按理由分布，如 3 低置信度 / 1 JSON 解析失败>
```

理由 tag → 中文短语：
- `low_confidence` → `低置信度`
- `low_severity_low_confidence` → `低危低置信`
- `missing_file` → `缺文件路径`
- `missing_location` → `位置无效`
- `invalid_json` → `JSON 解析失败`
- `path_filtered` → `命中路径过滤`

丢弃数为 0 时不发这行。`path_filtered > 0` 时，紧接着把 `path_filter_notice` 每一行原样贴给用户（告知哪些文件因过滤规则被丢弃，如 `vendor/`、测试文件、用户 `regex_exclude`），让用户知道这部分没进入复核。

> `path_filtered` 是统一路径过滤的确定性兜底：AI 子 agent 未必严格遵守 `## 路径过滤` 段，TCA 也可能命中范围外文件，helper 按与 `diff-plan` / `tca_engine.py` 同一份规则（`tools/path_filters.py` + settings.yaml 的 `regex_include` / `regex_exclude`，默认跳过测试文件）丢弃。

> stdout 里的 `normalizations` 字段（记 helper 对候选做过的字段容错修正，例如补默认 confidence、归一化 severity 英文写法等）**不需要处理也不用告知用户**——它只是 helper 的调试信号，主 agent 静默前进即可。真正致命的问题都已进 `dropped`。

### 覆盖预过滤阈值（可选）

默认 `--min-confidence 6` / `--low-severity-min-confidence 8`。特殊需求（用户明确要求"这次尽量多 verify 一些"或反之）时可覆盖，例如：

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py filter-candidates \
    --audit-id <audit_id> --min-confidence 5 --low-severity-min-confidence 7
```

一般情况不传，走内置默认值。

## Step 3：并行对抗验证

遍历 Step 2 拿到的 `passed` 列表，对每一项**并行**启动一个 `security-verify` 子 Agent。**verify prompt 只给候选 JSON 路径，不 inline 完整候选**——verify 子 agent 自己 `read_file` 读候选。

### Verify task prompt 模板

```
## 待验证候选
candidate_path: <passed[i].cand_path>

按 candidate_path 先 read_file 读取候选完整 JSON，再基于候选内容做对抗验证。

## 威胁模型要点
<inline _project/threat-model.md 里相关段>

## 输出契约
verify_path: .codebuddy/.tca/deep/<audit_id>/verifications/<passed[i].id>.verify.json

按 security-verify agent 的 schema 输出 verify JSON（TP 时含 exploit / fix，FP 时省略），最终消息返回：
    written: <verify_path>, verdict=<TP|FP> confidence=<N>
```

### 收集验证结果

verify 子 agent 全部返回后，无需在主 agent 侧手动 parse——它们已经落盘到 `verifications/*.verify.json`。

告知用户（数字直接从各子 agent 返回摘要里的 `verdict=` 数即可）：

```
[Verifying] <verified-count> 确认 / <dropped-count> 过滤
```

`verified-count` 指 `verdict == "TP" && confidence >= 7` 的数量，`dropped-count` 是被 verify 判 FP 或置信度不足的数量。

## Step 4：拉取聚合汇总

调 helper 一次拿到本次审计的 summary JSON：

```
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py summary \
    --audit-id <audit_id>
```

stdout 是一份 JSON，结构：

```json
{
  "audit_id": "...",
  "total": <int>,
  "audited_categories": ["injection", "auth", ...],
  "by_domain": {"injection": {"total": N, "high": H, "medium": M, "low": L}, ...},
  "by_severity": {"高": H, "中": M, "低": L},
  "by_verdict": {"TP": T, "FP": F, "FixLater": FL, "未定": U},
  "high_findings": [{"id": "f-injection-1", "location": "src/api.ts:42", "description": "..."}, ...]
}
```

**主 agent 完全不需要自己算数字、自己排序、自己合并 finding 卡片**——所有派生数据来自 summary JSON。

## Step 5：发汇总，等交互

按 summary 数据发消息。**必须列出所有审计过的类别，包括零 finding 的**，让用户确认覆盖到了。TCA分析引擎结果与 AI推理引擎类别一起呈现（domain=`tca` 作为一个特殊类别行，或按合并后的所属类别展示），让用户一眼看出哪些是 AI 独有、哪些是 TCA 独有、哪些是双引擎印证。

**TCA分析引擎状态**必须准确区分三种情况（**不要**把"无命中"错标成"跳过"）：

| 状态 | 判定依据 | 汇总里的引擎状态行 |
|---|---|---|
| 事前跳过 / 子 agent 失败 | `candidates/tca.summary.json` **不存在** | `TCA分析引擎：跳过（<原因>）` |
| 扫描完成、无命中 | `tca.summary.json` 存在且 `count: 0` | `TCA分析引擎：✓ 无命中` |
| 扫描完成、有命中 | `tca.summary.json` 存在且 `count > 0` | `TCA分析引擎：✓（<N> 命中，已 AI 复核）` |

汇总消息模板（示例）：

```
本次双引擎审计（AI推理引擎 <K> 个类别 + TCA分析引擎），产生 <total> 个 findings：
- injection: 4 findings (2H 1M 1L)   [AI]
- auth:      3 findings (1H 2M)      [AI]
- crypto:    1 finding  (0H 1M)      [AI]
- tca:       2 findings (1H 1M)      [TCA分析引擎，已 AI 复核]
- deser:     ✓ 0 findings
- ssrf:      ✓ 0 findings

引擎状态：AI推理引擎 ✓ | TCA分析引擎 <✓ 无命中 | ✓（N 命中） | 跳过（原因 <...>）>

<列出所有 high_findings 里的 id + location + 一句话描述，右侧带上来源标签，例如：>
<f-injection-3 `src/auth/login.py:42`  硬编码密钥  [AI+TCA 双引擎印证]>
<f-auth-1      `src/api/user.py:88`    未授权访问  [AI]>
<f-tca-2       `src/db/query.py:15`    格式化 SQL 注入  [TCA，已 AI 复核]>
零 finding 的 domain 显示 `✓ 0 findings`；TCA分析引擎正常跑完但零命中时同样显示 `✓ 无命中`——**不要**误写成 `跳过`。
```

来源标签取自 candidate JSON 的 `source` 字段（`ai` / `tca` / `ai+tca`，由 helper `filter-candidates` 在跨引擎合并时写入）。summary JSON 若尚未提供聚合来源分布，主 agent 可直接跳过引擎贡献行，仅保留基础类别汇总。

> **不要**在本 Step 的汇总消息里提及 / 链接 `tca-report/`——TCA 命中已经并入上面的统一 findings 列表并标注 `[TCA，已 AI 复核]`，`tca-report/` 只是引擎内部解析用的原始产物（原始 `index.html` 已自动删除，仅剩 JSON），与合并后结果重复且缺少 AI 复核标注，展示反而让用户困惑该看哪份。

**需要单条 finding 详情**（"详细说说 f-N"）时处理方式见下方"用户交互处理"段。

发完汇总后停下等用户回复。

## 用户交互处理

- **`f-<domain>-N 是误报，因为 ...`** → 调 helper `set-verdict` 落盘：
  ```
  python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/security_helper.py set-verdict \
      --audit-id <audit_id> --finding-id f-<domain>-N --verdict FP \
      --reason "<一句话理由>"
  ```
  helper 定位对应的 `verifications/f-<domain>-N.verify.json`，将用户判定以 `user_verdict` 字段加入；原 verify 结论保留完好。
- **`f-<domain>-N 确认 / 是真的`** → 同上，`--verdict TP`。
- **`f-<domain>-N 稍后修`** → 同上，`--verdict FixLater`。
- **`skip <category>`**（发现前）→ 从类别队列移除。
- **`补审 <new-category>`**（汇总后）→ 补 spawn 一个 `security-discovery`（`candidates_dir` 指向新 domain 目录）+ 相应 verify，重新调 `summary` 拿汇总。
- **`重审 <category>`** → 先清掉 `candidates/<domain>/` 目录（`write_to_file` 覆盖不了目录整体，需要主 agent 感知：告知用户"将覆盖该 domain 候选"，然后重跑 `security-discovery`；旧 verifications 保留不影响，因为 candidate JSON 被覆盖后 helper 聚合以 candidate 为主键，孤立的 verify 文件会被自然忽略）。若担心残留：可以调 `execute_command` `rm -rf` 该目录后再 spawn（仅在此场景下允许一次 `rm -rf`，且路径必须以 `.codebuddy/.tca/deep/<audit_id>/candidates/` 开头）。
- **`详细说说 f-<domain>-N`** → 读候选 + verify JSON，深入讲：数据流追踪、PoC 草图、OWASP / CWE 引用。**不**产出新候选。
- **`生成报告 / finalize / 完成`** → 进 Stage 3。

> agentic 子 agent 不可中途打断。用户说 `skip crypto` 时若 crypto 的 discovery 已在运行，等它完成后不 spawn 相应 verifier；`candidates/crypto/` 保留在盘上但不会进入报告（因为无 verify 结果、helper 默认过滤）。

## 退出条件

- `scope.categories` 里所有类别 `done`（`<domain>.summary.json` 存在；`filter-candidates` 输出的 `passed` 条目对应的 `verifications/*.verify.json` 已就位）或 `skipped`；
- 用户请求终止任务。
