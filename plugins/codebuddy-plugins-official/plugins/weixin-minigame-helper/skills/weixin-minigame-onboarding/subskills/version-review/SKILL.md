---
name: weixin-minigame-onboarding-version-review
description: 执行上线流程 version-review 阶段，准备开发版本、核对选中版本与提审信息，在用户授权后提交并解释真实审核状态。
---

# 版本提审

本阶段按「准备开发版本 → 选择版本 → 核对信息 → 提交与查询」执行。

## 进入阶段

1. 读取最新状态，区分备案审核与版本审核。`gameIntroSubmitState === 2` 只冻结备案材料，不代表版本提审基础信息冻结。
2. `versionReviewCanSubmit === false` 且 `versionReviewCanNotSubmitReason` 表示版本审核中时，版本基础信息处于冻结态；说明真实原因，不重复提审或修改被冻结字段。其它不能提交的原因按接口原文处理。
3. 页面进入本阶段会自动获取开发版本列表、进行适龄启发式分析，再以平台已有适龄配置覆盖；选定开发版本后才按该版本的 openid 查询提审前状态。Agent 先读实际结果，不重复执行页面已完成的分析，也不选列表第一项代替用户选择。

## 准备开发版本

1. 页面已有 `devVersionList` 时核对其内容；需要刷新时调用 `mp_api { action: "get_dev_version_list", workspacePath }`。失败和空列表分别说明。
2. 没有可提审版本时，引导用户在预览页上传。用户明确要求 Agent 上传时才调用 `publish { workspacePath: gamePath, version, desc }`；它上传的是开发版本，`workspacePath` 在此工具中是含 `game.js` 的游戏目录。
3. AppID 和上传密钥通过预览页设置配置，不在聊天中索取。上传成功后不刷新或重新运行预览，以免关闭二维码；用户完成使用后再按需刷新版本列表。

## 选择版本

由用户在页面下拉框选择开发版本，页面同步 `selectedDevVersionKey` 与 `selectedDevOpenid`。用户在对话中明确指定版本时，先从真实列表精确匹配并核对目标；不自动选择最新版本或写入猜测的 openid。

未选定目标版本时，说明仍需选择；可以回答问题，但不提交。

## 信息准备

1. 本阶段允许提前准备通用草稿；首次需要生成引擎或更新说明、用户要求重分析，或源码发生相关变化时调用 `mp_analyze_game_info { workspacePath }`。选版本前不要求执行这次分析，选定后也不机械重复已有有效分析。
2. 分析工具因备案在审整体返回 `[REFUSED]` 时保留已有字段，不重试、不撤回备案来解锁版本分析。可根据用户授权读取真实源码生成版本草稿；这不修改备案内容。
3. 使用实际引擎、代码与变更记录生成更新说明。工具兜底的版本号只作为待核对建议；提审目标以选定开发版本为准，不能用本地 `1.0.0` 替代远端选中版本。
4. 明确的用户修改优先于生成结果。用 `mp_save_onboarding { workspacePath, patch }` 写变化，回读确认；填写细节见 [提审字段](../../references/version-review/version-review.md)。
5. 隐私与适龄整体状态以平台回填为准，草稿有内容不等于已经配置通过。相关签署、隐私协议确认和适龄设置由用户在页面完成。
6. 加急由用户决定。可用性、剩余额度、提示词条从当前接口字段读取；默认不加急，不写死账号额度或引导购买。

## 提交与结果

1. 用户核对并明确要求提审后，优先使用页面提交。Agent 代提审时，调用真实 action：

   ```text
   mp_api { action: "submit_version_by_agent", workspacePath, version_key: selectedVersionKey, version_update_desc: confirmedDescription }
   ```

   其余业务字段按用户已确认值和 [工具契约](../../references/api-reference.md) 传入；不用旧的 `submit_audit` 路径替代当前页面流程。
2. 提交前检查当前页面/工具缺失项与阻塞原因，确认目标版本、隐私、适龄和必要签署。`success === false` 或 `skipped === true` 表示未成功提交；`success === true` 且返回真实 `actual_user_version` 才报告该版本已提审。该 action 不自动把本地步骤改成完成，也不证明审核通过。
3. 用户查询时调用 `mp_api { action: "query_status", workspacePath, kind: "version" }`。失败则报告未知或查询失败；在审时等待后续用户查询，不自行无限轮询。
4. 平台结果明确显示当前目标版本已通过、且用户要求完成本阶段时，交回父 skill 推进。`mp_advance_step` 在本阶段仅检查本地字段，不检查真实提交凭证或平台审批，不能拿它的成功响应当作审核通过。
5. 正式发布由用户在微信平台完成；`publish` 仅上传开发版。实际工具清单没有正式发布 action 时说明边界，不宣称游戏已上架。

回退版本或停止服务只在用户明确指定该操作与对象后调用对应 action，结果未知先核对，不顺带执行。
