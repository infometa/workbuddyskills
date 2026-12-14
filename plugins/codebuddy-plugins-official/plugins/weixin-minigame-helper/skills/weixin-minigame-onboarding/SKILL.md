---
name: weixin-minigame-onboarding
description: 协助已完成的微信小游戏进行上线对接，用于启动或继续上线流程、打开上线面板、办理微信认证、小游戏或小程序备案、资质审核、版本提审及查询审核进度。
metadata:
  version: "0.4.0"
---

# 小游戏上线对接

本 skill 是上线流程的统一入口，负责确定项目、读取状态、加载子 skill 和推进流程；子 skill 负责当前阶段的准备、分析、修改、提交与结果解释。按用户本次请求执行，已有明确授权无需重复询问。

## 请求分类

- **流程执行**：启动、恢复、推进上线流程，或修改当前流程材料，执行下方入口。
- **状态查询**：确定项目与 APPID 后读取状态，仅调用与问题相关的查询；不因查询打开页面或推进步骤。
- **流程答疑**：只读取对应阶段的答疑参考。涉及当前账号的资格、额度或进度时再查询实际数据。
- **资料分析**：在已定位的备案或资质步骤内加载对应分析子 skill。收到文件不等于用户请求提交审核。

结合语义判断意图。「下一步怎么操作」「先别提交」「解释一下分析截图」是问题或限制，不能仅凭关键词推进。

## 流程入口

1. 确定 `workspacePath`（当前工作区根目录）与游戏项目 `gamePath`。优先使用用户已提供或宿主明确给出的路径；缺少信息且无法确定时再询问。两者可以相同，不要机械改用父目录。
2. 调用 `mp_get_active_game_status { workspacePath }`。路径合法则复用；未配置时，使用用户已明确指定的游戏路径，或调用 `mp_scan_candidate_projects { workspacePath }` 展示候选。选择明确后调用 `mp_switch_game { workspacePath, gamePath }`，不自行挑选多个候选之一。
3. 调用 `mp_get_onboarding { workspacePath }` 获取 `{ state, stateDegraded?, notice? }`。`stateDegraded === true` 时不打开或同步面板，不据此写材料、提交或重置；可重读一次，仍降级则报告原因并停止相关写入。
4. 状态可信后，首次进入、恢复流程或用户要求查看页面时，按下节打开面板；同一步骤内的普通对话无需重复打开。若面板新建、同步或返回了不同工作区锚点，再读取该锚点的最新可信状态后路由。`mp_advance_step` 已同步下一步，子 skill 不再重复执行入口。
5. 以最新 `state.steps` 中第一个非 `done` 步骤为当前阶段。全部为 `done` 时进入结果核对，不再推进。用户请求修改已完成阶段时，加载目标子 skill 检查可编辑性并保留步骤状态。用户要求查看其它阶段时可读取对应指南，但不能把未完成阶段伪造为完成。
6. 从路由表只加载当前阶段。若用户请求只是该阶段的一项操作，执行该项即可，不从头重跑全部步骤。

## 面板适配

调用 `open_onboarding { workspacePath, platform: "workbuddy" }`。返回 `[PANEL ALIVE]` 时不重复打开或刷新；返回页面 URL 时，用宿主实际可用的浏览器能力展示该地址。打开失败可重试一次，仍失败则给用户真实地址。面板地址随 MCP 进程重启会变化：推进流程时 `mp_sync_onboarding` 返回文本里的 `Onboarding panel URL` 是最新地址，若与已告知用户的地址不同，必须在回复中给出最新地址；相同则不重复展示。

使用 `open_onboarding` 返回的 `项目路径` 作为后续 MP 工具的工作区锚点；它可能被服务端规范化。失败时说明实际错误；超时可重试一次，持续失败则保留进度并告知恢复办法。预览方式见 [宿主适配](references/host.md)，仅在阶段需要截图或用户要求预览时读取。

## 阶段路由

顺序由后端维护，导航与完成是两种操作。

| 步骤 | 子 skill | 阶段职责 |
|---|---|---|
| `login-register` | [登录绑定](subskills/login-register/SKILL.md) | 扫码登录、选择 APPID、核对本地项目 |
| `game-info` | [游戏信息](subskills/game-info/SKILL.md) | 生成名称、简称、头像提示词和简介草稿 |
| `weixin-auth` | [微信认证](subskills/weixin-auth/SKILL.md) | 引导用户在平台完成认证并记录确认 |
| `game-record` | [小游戏备案](subskills/game-record/SKILL.md) | 类目准备、签署、材料确认和真实提交 |
| `qualification` | [资质审核](subskills/qualification/SKILL.md) | 动态资质配置、文件匹配、确认与提交 |
| `miniapp-record` | [小程序备案](subskills/miniapp-record/SKILL.md) | 引导用户在平台办理并核对当前进度 |
| `version-review` | [版本提审](subskills/version-review/SKILL.md) | 上传开发版、选择版本、准备信息与提审 |

阶段内按需加载：

- 备案截图分析 → [截图分析](subskills/screenshot-analysis/SKILL.md)。
- 资质图片识别 → [资质图片分析](subskills/qualification-image-analysis/SKILL.md)。
- 字段形态、数组替换、材料路径 → [数据契约](references/data-contract.md)。
- 工具参数、返回值和副作用 → [工具契约](references/api-reference.md)。工具不存在时先检查实际清单，不构造替代工具名。

## 推进控制

1. 用户明确要求完成当前阶段后，读取最新状态并让当前子 skill 检查本阶段提交条件。备案截图的两阶段分流只在 [小游戏备案](subskills/game-record/SKILL.md) 定义；父 skill 不维护第二套判断。
2. 子 skill 完成必要操作、确认允许推进后，父 skill 调用 `mp_advance_step { workspacePath, stepKey: currentStep }`。不用 `mp_save_onboarding` 手写步骤完成状态。
3. `advanced: false` 时反馈实际缺失项或阻塞原因；`advanced: true` 时使用返回的 `nextStep` 加载下一个子 skill，完成该阶段必要的进入准备并说明下一项操作。
4. 一条用户确认最多推进一个大步骤。进入下一阶段可以准备草稿，不能把同一条确认再次当作下一阶段已完成或已同意提交。
5. 用户要求直达后续步骤时，说明当前未完成项；如需服务端纠正定位，可调用 `mp_sync_onboarding { workspacePath, activeStep: targetStep, allowSkip: true }`，以返回结果为准。此参数不会跳过或完成任何步骤。

`mp_advance_step` 负责步骤顺序、字段校验和已实现的提交门禁；它不证明平台审核通过或正式发布。具体阶段的事实判定见 [流程状态](references/overview/overview.md)。

## 共享约束

- 所有读写属于同一个工作区、活跃游戏和绑定 APPID。切换项目或 APPID 后重新读取状态，旧分析和旧确认不能移用。
- 使用真实文件、代码、截图和接口返回。建议值、工具兜底值、用户确认与平台已保存值要区分；信息不足时说明缺口，不为凑齐字段编造内容。
- 登录、签署和支付由用户在对应页面完成。账号密码、令牌、上传密钥不通过聊天收集。
- 截图由用户采集，Agent 分析已有图片。分析授权不等于提交授权；在审材料和工具拒绝的写入不通过其它入口绕过。
- 用户明确要求修改可编辑草稿时，本轮直接完成、回读确认并同步页面。`revisionRequests` 记录未完成或需进一步确认的事项，已授权且可完成的修改不强制延后到下一轮；已取消或过时事项不重新执行。
- 更新完成的本地步骤时先查平台当前状态与写入限制，不回退步骤冒充新流程。重置会清空当前 APPID 流程，仅在用户明确要求并了解影响后使用实际的重置 action。
- 对外提交、回退版本、停止服务按用户明确指定的对象和操作执行；准备资料、查询状态不扩大为其它外部动作。结果未知时先查询，避免盲目重复提交。

## 结果反馈

报告本次实际完成的动作、当前平台状态、还缺的内容和下一项操作。首次进入阶段时给必要引导，之后只回答当前问题或变化，不重复整段流程和完整枚举表。

页面按钮优先承担交互入口；用户需要来源或访问地址时可以提供链接。图片读取失败、接口异常和不确定项如实说明，不用固定话术掩盖。流程答疑按需读取各阶段参考；时效、额度、材料要求以当前接口或官方页面为准，来源不明确时先核实。
