# TCA(腾讯云代码分析) Agent 插件

TCA Agent 是 CodeBuddy IDE 插件，**一份插件同时支持两种版本**，按配置切换：

| 版本 | edition | 对接 | 物料 / 配置目录 |
|---|---|---|---|
| SaaS 版（默认） | `saas` | 腾讯云代码分析 https://tca.tencent.com | `~/.tca/saas/` |
| 私有化版 | `private` | 你所在组织私有化部署的 TCA Server（`server_url` 必须配置） | `~/.tca/private/` |

两类能力：

- **本地分析（默认）**：对项目做安全审计（确认范围 → 并行发现与对抗验证 → 生成报告），另有敏感信息检测 / 标准安全扫描两条快速通道（只跑 TCA分析引擎，不跑 AI）。
- **TCA 平台远端操作**：通过插件自带的 API CLI 查询平台上的仓库 / 项目 / 问题、发起远端扫描、修复或忽略问题、查看趋势、调整方案。

## 快速开始

> 前提：已在 CodeBuddy IDE 中安装本插件。
> - **SaaS 版**：本机能访问 `tca.tencent.com`；本地安全审计与默认方案扫描**无需任何配置**。
> - **私有化版**：先切换到私有化版并配置 `server_url`（见下文「选择版本」「配置」）。

### 对话触发（主 agent）

装好插件后直接在对话里说需求即可，无需在界面上选择 agent：

- `帮我审下这个项目` → agent 会问你 scope（A. 整个项目 / B. 最近变更 / C. 指定路径）
- `审 HEAD~3..HEAD 的 injection 相关` → 直接跑
- 审计过程中可以说 `f-injection-3 是误报，因为...` / `重审 auth` / `生成报告`
- `扫下敏感信息` / `标准安全分析一下` / `只跑 TCA 规则扫一下` → 本地快速通道（敏感信息检测 / 标准安全扫描）
- `列出我的 TCA 仓库` / `帮我修复当前仓库在 TCA 中的高危问题` / `看下 TCA 质量趋势` → TCA 平台远端操作（需先配置，见下文）
- `切换到私有化版` / `切回 SaaS 版` / `当前是哪个版本` → 版本切换
- `帮助` → 列出全部能力与触发示例

标记过的误报会保留，中断后接着对话也不会丢。

### 非交互式（斜杠命令）

```
/tca:security-review                     # 默认审 working tree + 未跟踪
/tca:security-review staged              # 仅暂存区
/tca:security-review HEAD~3..HEAD        # 已提交范围
/tca:security-review whole               # 全量
/tca:security-review src/api/            # 指定路径
```

命令模式全程不停顿（除末尾询问是否清理中间文件外），完成消息默认只发**概览 + 报告路径**；想看详情可自行打开 `report.html`、`cat report.md`，或让 AI 展开。

## 能做什么

本地分析按模式编号：**① 智能安全审计**（默认）· **② 标准安全扫描** · **③ 敏感信息检测**；**TCA 平台远端操作**是独立通道，不占本地编号。说模式名即按该模式执行，不需要额外说明"不要 AI"。

| 你想做的事 | 怎么说 |
|---|---|
| 审计整个项目或某次变更 | `帮我审下这个项目`、`审最近 3 次提交的注入问题` |
| 标记误报、重审某类问题 | `f-injection-3 是误报，因为...`、`重审 auth` |
| 查敏感信息 | `扫下敏感信息`、`查一下密钥泄漏` |
| 只跑 TCA分析引擎（不跑 AI，速度快） | `标准安全分析`、`标准安全扫描`、`只跑 TCA 规则扫一下`、`不用 AI，直接用 TCA 扫`、`用我的分析方案在本地扫一下` |
| 操作 TCA 平台上的数据 | `列出我的 TCA 仓库`、`修复这个链接里的 TCA 问题：<TCA 站点链接>` |
| 切换版本 | `切换到私有化版`、`这个项目用私有化版`、`切回 SaaS 版` |

标准安全扫描使用哪个分析方案：`settings.yaml` 里配齐了 `plugin_token` + `org_sid` + `scheme_id`（私有化版另需 `server_url`）就用该方案；否则用默认安全方案兜底。直接说 `用指定分析方案 1650386 跑 TCA`，Agent 会把方案 ID 写进当前版本的 `~/.tca/<edition>/settings.yaml`（文件不存在时自动生成模板）；缺少的字段 Agent 会告诉你在哪个文件补齐。

远端写操作（启动扫描、忽略问题、调整方案、登记代码库等）执行前会先向你确认；修复代码也会先给出方案，等你同意后才改。

## 选择版本（edition）

版本按以下顺序决定（与 tca-localscan 一致）：

1. 项目级 `<项目根>/.codebuddy/.tca/settings.yaml` 的 `edition` 字段（`saas` / `private`）；
2. 全局指针 `~/.tca/active_edition`（**与 tca-localscan 共用**，在一处切换两边同时生效）；
3. 都没有时默认 **SaaS 版**。

`oa` / `woa` 或其他非法值会被忽略并告警，按上述顺序继续决定。

切换命令（也可以直接让 Agent 帮你执行）：

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py set-edition private                  # 全局切到私有化版
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py set-edition saas                     # 全局切回 SaaS 版
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py set-edition private --scope project  # 仅当前项目
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py init-config --edition private        # 切换并生成该版本的配置模板
```

两种版本的配置、物料（Docker / 二进制客户端 / config.ini）完全隔离，切换不会互相覆盖。若当前项目声明了 `edition`，全局切换在该项目里不生效（命令会提示），需要加 `--scope project`。

## 报告在哪里

一次智能安全审计结束后，报告在项目内：

```
.codebuddy/.tca/deep/<审计时间>/
├── report.html     ← 浏览器打开，看完整报告
├── report.md       ← 文本版 / IDE 预览
└── report.sarif    ← 供 CI 或 SARIF 查看器使用
```

敏感信息检测 / 标准安全扫描快速通道的产物在 `.codebuddy/.tca/quick/history/`。该目录会自动生成 `.gitignore`，审计产物不会被提交到仓库。

## 配置（settings.yaml）

SaaS 版的远端操作、指定分析方案扫描需要配置，本地默认扫描不需要；私有化版至少要配置 `server_url`。

### 获取令牌与团队信息

- **`server_url`**：SaaS 版默认 `https://tca.tencent.com`，无需填写；私有化版填你们 TCA 的访问地址（例如 `https://tca.example.com`），可以咨询平台管理员。
- **插件令牌 `plugin_token`**：登录 TCA 站点（SaaS 为 https://tca.tencent.com，私有化为你们自己的站点）→「个人中心 → 个人令牌」复制。程序只在内存中解码它并生成鉴权签名，不需要填明文 token。**不要**把令牌粘贴到对话中。
- **`org_sid` / `team_name`**：打开 TCA 的项目组页面，地址形如 `<server_url>/t/<org_sid>/p/<team_name>/...`。

### A. 生成模板后自己填写（推荐）

在 IDE 内置终端执行（也可以让 Agent 帮你执行，这一步不含任何令牌）：

```bash
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py init-config                      # 当前版本，全局生效
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py init-config --scope project      # 当前版本，仅当前项目
python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py init-config --edition private    # 切到私有化版并生成模板
```

它会生成一份 **YAML 格式**的模板（文件权限 600；项目级自动创建 `.codebuddy/.tca/.gitignore`；文件已存在则不覆盖），在编辑器里填写。

SaaS 版（`~/.tca/saas/settings.yaml`）：

```yaml
plugin_token: ""          # 必填（远端操作 / 指定方案）
org_sid: ""               # 必填（远端操作 / 指定方案）
team_name: ""             # 远端操作必填
scheme_id: ""             # 可选，留空用默认安全方案
server_url: "https://tca.tencent.com"
docker_image: "tencenttca/tca-client-trial:latest"
use_local_tools: false    # true：离线时跳过工具拉取
regex_include: ""         # 可选：只扫这些路径（正则，逗号分隔），如 'src/.*'
regex_exclude: ""         # 可选：额外过滤路径（正则，逗号分隔），如 'node_modules/.*,dist/.*'
```

私有化版（`~/.tca/private/settings.yaml`）：

```yaml
server_url: ""            # 必填：私有化 TCA 地址
plugin_token: ""          # 远端操作 / 指定方案 / 自动获取客户端时需要
org_sid: ""               # 同上
team_name: ""             # 远端操作必填
scheme_id: ""             # 可选，留空用默认安全方案
docker_image: ""          # 可选：留空时向 Server 查询，查不到则改用二进制客户端
puppy_version: ""         # 可选：指定客户端版本，留空取 Server 最新版本
download_base: ""         # 可选：客户端安装包下载基址（内网制品库），留空走 Server 接口
use_local_tools: false    # true：离线时跳过工具拉取
regex_include: ""         # 可选：只扫这些路径（正则，逗号分隔）
regex_exclude: ""         # 可选：额外过滤路径（正则，逗号分隔）
```

`regex_include` / `regex_exclude` 一般写在项目级配置里，三种通道都生效；智能安全审计中 AI推理引擎与 TCA分析引擎使用**同一份**过滤规则。路径基于项目根，排除项会追加到内置默认过滤列表：IDE / 工具配置目录（`.git/`、`.vscode/`、`.codebuddy/` 等）、`.codebuddy/.tca/`、第三方依赖（`node_modules/`、`vendor/`、`.venv/`）、构建产物（`dist/`、`build/`、`target/`、`coverage/` 等）、锁文件、二进制 / 媒体文件；智能安全审计另外跳过测试文件。每次扫描 / 审计都会提示本次过滤了哪些目录和文件。正则里有反斜杠时用单引号，例如 `regex_include: 'src/main\.py'`。

项目级 `<项目根>/.codebuddy/.tca/settings.yaml` 多一行 `edition: "<saas|private>"`（同时决定该项目使用的版本），所有字段都可以写，非空字段优先于全局。项目级覆盖 `server_url` / `docker_image` 等会改变令牌发送目标或执行程序的字段时会打印提示，请只在可信项目中这样做。

`server_url` / `org_sid` / `team_name` 不是令牌，可以直接告诉 Agent，由它执行 `set-server` / `set-org-sid` / `set-team-name` 写入。

**已经在用 tca-localscan？** 它的 `settings.json`（同在 `~/.tca/<edition>/` 或 `<项目根>/.codebuddy/.tca/`）会被插件直接读取，不用重复配置；两份文件同时存在时 `settings.yaml` 中的非空值优先。插件只写 `settings.yaml`，不会改动 `settings.json`。注意 `settings.json` 里要填的是插件令牌 `plugin_token`，旧的明文 `token` 字段不会被读取。

### B. 环境变量

`export TCA_PLUGIN_TOKEN=<插件令牌>`（仅当前终端会话有效，适合 CI / 无头环境）；`server_url` / `org_sid` / `team_name` 仍从 settings.yaml 读取，也可以用 `TCA_SERVER` 临时指定服务地址、CLI 参数 `--org-sid` / `--team-name` 传入团队信息。

外部终端没有 `${CODEBUDDY_PLUGIN_ROOT}`，可先在 IDE 内置终端执行 `echo "$CODEBUDDY_PLUGIN_ROOT"` 拿到插件目录再替换。

### 私有化网络说明

- `server_url` 可以是 `http://`，但令牌签名会以明文传输，插件会打印告警；建议使用 https（SaaS 版只接受 https）。
- 自签证书：设置环境变量 `TCA_VERIFY_SSL=false` 可跳过证书校验（会打印告警，仅私有化版生效）。
- 完整配置模式需要 `config.ini`：本地没有时会自动从 Server 拉取；离线环境可从 TCA 平台下载后放到 `~/.tca/private/docker_mode/config.ini`。
- 离线环境：先在联网时跑一次扫描拉取工具集，之后把 `use_local_tools` 设为 `true`。

## TCA 平台远端能力

### 常用说法

- `列出我的 TCA 仓库` / `用 TCA 平台扫一下当前仓库` / `查看 TCA 任务进度`
- `帮我修复当前仓库在 TCA 中的高危问题` / `修复这个链接里的问题：<server_url>/t/<org_sid>/p/<team_name>/code-analysis/repos/…/projects/…/codelint-issues`
- `把这几个 TCA 问题标为误报` / `看下 TCA 质量趋势` / `给 TCA 方案加安全规则包`

### 常见问题

- **提示"未配置 TCA 服务地址 server_url"**：当前是私有化版，在 settings.yaml 中填写，或直接告诉 Agent 地址；如果你用的是 SaaS，说明版本被切到了私有化，执行 `set-edition saas` 切回。
- **提示"缺少有效的 TCA 插件令牌"**：按上面的 A / B 任选一种配置（注意令牌要填在当前版本的 settings.yaml 中）。
- **提示"缺少 org_sid / team_name"**：在 settings.yaml 中补齐，或直接告诉 Agent。
- **搜索不到仓库**：仓库尚未接入 TCA，可在 TCA 站点接入，或让 Agent（经你确认后）代为接入。
- **证书校验失败**：确认证书有效；私有化自签证书请设置 `TCA_VERIFY_SSL=false`。
- **扫描报"拉取扫描工具失败"/ 网络错误**：本机代理指向 `127.0.0.1`（如 `HTTP_PROXY=http://127.0.0.1:<port>`）时，Docker 容器与二进制模式子进程都连不通该代理。插件在扫描入口检测到回环代理会自动移除、改为直连（`TCA_KEEP_PROXY=1` 可保留）；若所在网络必须经代理出网，手动跑扫描时可临时清空代理变量：`HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= python3 ${CODEBUDDY_PLUGIN_ROOT}/tools/tca_engine.py scan ...`。
- **某个命令返回 404**：当前 TCA 版本不支持该接口，Agent 会如实告知。

## 环境要求

- CodeBuddy IDE；SaaS 版能访问 `tca.tencent.com`，私有化版能访问你们的 TCA Server
- Python 3.8+（插件脚本仅依赖标准库）、Git
- Docker 可选：可用且能获取到镜像时走 Docker 模式（SaaS 默认镜像 `tencenttca/tca-client-trial:latest`），否则使用二进制客户端

## 隐私说明

审计产物只写在你的项目内，含代码片段与发现详情，请妥善保管。SaaS 版当前**不上报**任何使用统计（上报地址留空即不上报），私有化版**不上报**。令牌只保存在你本机的 settings.yaml（权限 600）中，插件不会在输出中回显。
