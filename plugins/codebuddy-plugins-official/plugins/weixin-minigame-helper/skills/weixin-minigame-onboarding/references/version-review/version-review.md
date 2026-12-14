# 提审字段

## 版本身份

- `get_dev_version_list` 返回真实开发版本及各自的 `version_key`、`openid` 和 `user_version`。
- 当前提审对象由用户选中的 key 决定；版本号只作展示。服务端按 key 从真实列表反查 openid，缺失时拒绝提审。
- `publish` 上传开发版，不代表正式发布。成功上传后保留二维码页面，避免重新运行或刷新。

## 草稿保存

字段使用 `fields` 下的 `{ value, userNote }`。游戏引擎和更新说明基于真实项目；更新说明可以从当前版本变更、CHANGELOG 或 git 历史归纳，来源不足时说明待补信息。

本地草稿字段与提交参数是不同层次，不把网关的 snake_case 参数直接写进 `fields`：

| 内容 | 本地保存位置 | 分析返回来源 |
|---|---|---|
| 引擎 | `fields.gameEngine` | `versionInfo.gameEngine.engineName`，未知时等待用户指定 |
| 版本号草稿 | `fields.versionNumber` | `versionInfo.versionNumber`，实际提审目标仍取选中版本 |
| 更新说明 | `fields.versionUpdateDesc` | `versionInfo.versionUpdateDesc`；已有 `versionDesc` 仅兼容读取 |
| 更新提醒选择 | `fields.versionUpdateWordList` | 当前接口词条，按页面格式保存选择值 |
| 加急选择与原因 | `fields.auditExpedited`、`fields.auditExpeditedReason` | 用户确认，选择值为 normal / expedited |
| 引擎检测提示 | 顶层 `engineDetectionHint` | 纯字符串，不包装成字段对象 |

分析工具拒绝或没有更新说明时，可从真实变更记录归纳并写入同一个 `fields.versionUpdateDesc`。例如只修改说明时：

```text
mp_save_onboarding { workspacePath, patch: { fields: { versionUpdateDesc: { value: confirmedDescription, userNote: existingUserNote } } } }
```

仅在平台允许选择网络类型时，使用正确的增量参数：

```text
mp_save_onboarding { workspacePath, patch: { network_type: confirmedNetworkType } }
```

该值属于版本提审，与备案的 `playDescription.network_type` 独立；提审前接口回填可能覆盖本地值，提交前再次核对。

## 提交字段

| 字段 | 来源与处理 |
|---|---|
| `version_key` | 用户确认的真实开发版本 |
| `version_update_desc` | 确认后的更新说明，旧 `update_desc` 仅为兼容参数 |
| `game_engine` | 当前平台支持的选项或用户明确指定的自定义引擎 |
| `network_type` | 平台允许的当前业务值，不自行改变单机/联网性质 |
| `urgent`、`set_urgent_info` | 用户主动选择的加急请求，额度与可用性来自当前接口 |
| `whats_new_info.word_list` | 当前可选提醒词条与数量限制，不复制旧固定词库 |

服务端负责关联 openid 和开发者信息，Agent 不从其它版本借用字段。MCP action 只接受公开契约中的参数，不把前端内部函数参数照搬到网关。

## 隐私与适龄

页面先做适龄启发式分析，再让平台已有配置覆盖。8 个草稿字段非空不能证明平台状态已设置或审核通过；查看 `privacyStatus`、`ageRatingStatus` 的实际状态。

平台返回的适龄配置优先。当前实现中 `ageRatingGameBackground`、`ageRatingGameTheme` 各最多 10 字，`ageRatingPromotionFunction` 最多 100 字；若工具返回更具体要求则依其要求。用完整短语概括，不先生成长文再截断。签署和协议提交由用户完成必要确认。

## 审核与发布

`submit_version_by_agent` 成功返回 `actual_user_version`，不自动持久化审核通过状态。查询失败或结果未关联当前版本时，不推进为「审核通过」；要继续核对当前目标版本的实际结果。

版本审核中的基础信息冻结以 `versionReviewCanSubmit` 和实际原因判断；备案审核中不等于版本信息冻结。正式发布需用户在平台执行，当前 MCP 清单没有正式发布 action。

来源：[微信平台](https://mp.weixin.qq.com/)、[小游戏接入指南](https://developers.weixin.qq.com/minigame/introduction/guide/wxrz.html)。时效、加急条件和额度以当前页面为准。
