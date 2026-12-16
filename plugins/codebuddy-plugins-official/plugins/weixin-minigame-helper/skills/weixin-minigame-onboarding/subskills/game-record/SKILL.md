---
name: weixin-minigame-onboarding-game-record
description: 执行上线流程 game-record 阶段，准备备案类目、路由截图分析、核对签署和材料，并在用户确认后提交小游戏备案。
---

# 小游戏备案

## 进入阶段

1. 检查最新 `state.gameIntroSubmitState`。为 `2` 时材料在审：保留只读状态，不分析、不改写、不重复提交。用户要求继续时交回父 skill，后端可免本地材料校验直接流转；修改须由用户在页面「撤回审核」后重新读取状态。
2. 正常进入时，父 skill 的打开面板或上一步推进通常已执行 `mp_sync_onboarding`，后端会预取备案内容与签署摘要。检查返回的 `prefetched`，有登录错误时先处理；已有成功结果不再重复拉取。
3. 类目为空或用户要求重新判断时，调用 `mp_analyze_game_info { workspacePath }`，此时仅准备一二级类目与平台支持的网络类型，不提前写入玩法文字或截图。字段已存在且用户未要求重判时复用。
4. 分析或用户修改改变类目后，调用 `mp_api { action: "get_game_intro", workspacePath }` 获取新类目的内容要求。名称和 ID 取自同一份接口或工具结果，保留用户已确认的选择。
5. 材料尚无截图时，按 [宿主适配](../../references/host.md) 引导用户预览并手动截图。已有历史材料时先核对可复用内容，不要求从头截图。

首次进入时说明：手动截图 → 分析并准备材料 → 用户核对与签署 → 提交。后续只报告当前缺口。

## 推进分流

用户明确要求「继续」「下一步」时，先用 `mp_get_onboarding { workspacePath }` 取得最新状态，并按下表处理。问题、否定或仅修改材料的请求不进入提交流程。

| 当前状态 | 本轮操作 | 停止点 |
|---|---|---|
| `gameIntroSubmitState === 2` | 不分析、不提交，交回父 skill 推进 | 说明在审状态及下一阶段 |
| 完成标记缺失或不大于 0，且 `section_list` 没有任何非空描述或截图 | 加载 [截图分析](../screenshot-analysis/SKILL.md)，本次推进词表示截图已准备 | 分析、保存并同步后结束本轮，等待用户新的确认 |
| 完成标记大于 0，或已有任一非空描述/截图章节 | 核对现有材料，按下节校验与提交 | 提交成功后交回父 skill，仅推进一个大步骤 |

已有章节代表可以进入确认校验，不代表材料已经完整或提交成功。用户明确要求重新分析时可加载截图分析，但不能将该消息同时用于提交。

## 校验与提交

1. 用户已核对材料并要求提交或继续时，调用 `mp_validate_step { workspacePath, stepKey: "game-record" }`。失败则说明实际缺口并停止提交。
2. `steps["game-record"].submitted === true` 时不重复提交，交回父 skill 推进。
3. 尚未提交且用户明确确认本次提交时，调用 `mp_api { action: "submit_game_record", workspacePath }`。后端从状态汇总材料，上传仍为本地路径的截图，分别提交签署文件和玩法介绍；部分成功后的重试由后端复用已成功项。
4. 检查 `success`、`message`。失败或结果未知时不标完成；先核对状态，避免盲目重新提交。`success === true` 后交回父 skill 调用原子推进工具。

签署二维码和签署文件由页面及接口维护，不把用户口述或 AI 推断写成签署成功。查询审核进度使用 `mp_api { action: "query_status", workspacePath, kind: "record" }`；有 `status: "error"` 时报告查询失败，不能沿用旧状态冒充最新结果。

## 按需参考

- [备案材料](../../references/game-record/game-record.md)：类目、截图和签署。
- [数据契约](../../references/data-contract.md)：章节结构与保存规则。
- [字段来源](../../references/field-options.md)：动态选项与来源优先级。
- [驳回处理](../../references/common-review/common-review.md)：用户询问审核问题时读取。
