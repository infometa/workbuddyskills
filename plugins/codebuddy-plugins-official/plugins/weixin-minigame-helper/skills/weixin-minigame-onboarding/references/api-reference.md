# 工具契约

工具名为逻辑短名，宿主 MCP 可能添加服务器前缀，以当前实际清单为准。本文由构建脚本从公开 schema 同步参数；无需通读，仅在对应操作需要时查阅。

## 编排工具

| 工具 | 必需参数 | 用途与副作用 |
|---|---|---|
| `open_onboarding` | `workspacePath` | 打开或复用面板；新打开时可能同步步骤并触发预取/材料恢复。platform 由平台版 skill 决定。 |
| `mp_get_onboarding` | `workspacePath` | 返回 state、stateDegraded、notice；降级时不据默认/旧快照修改进度。 |
| `mp_save_onboarding` | `workspacePath`、`patch` | 写 patch，对象合并、数组替换；检查 validationError 和 blocked*Write。 |
| `mp_sync_onboarding` | `workspacePath` | 聚焦与通知；备案会预取接口，资质会扫描/分析并合并材料；不是只读操作。 |
| `mp_advance_step` | `workspacePath`、`stepKey` | 校验并完成当前第一个未完成步骤，再同步下一步；不等于平台审批或正式发布。 |
| `mp_validate_step` | `workspacePath`、`stepKey` | 只检查本地完成条件；不代提交、不核验版本平台审批。 |
| `mp_analyze_game_info` | `workspacePath` | 分析源码并可能回填备案类目和网络类型；备案在审时整体拒绝。 |
| `mp_analyze_qualification_files` | `workspacePath` | 返回文本/图片匹配预览，持久化附件并可能回填三级类目；资质在审时拒绝。 |
| `mp_get_active_game_status` | `workspacePath` | 读取当前游戏路径及 game.json 是否存在。 |
| `mp_scan_candidate_projects` | `workspacePath` | 按实际深度限制扫描候选，不代用户选择。 |
| `mp_switch_game` | `workspacePath`、`gamePath` | 切换活跃项目配置，要求真实含 game.json 的 gamePath。 |
| `mp_api` | `action`、`workspacePath` | 按 action 分派下方查询、提交或重置操作。 |
| `run_game` | `workspacePath` | 启动/重载预览，workspacePath 使用 gamePath；随后检查 get_logs。 |
| `get_logs` | 无 | 读取当前预览日志，可限制 lines 与 filter。 |
| `publish` | `workspacePath`、`version` | 上传开发版，workspacePath 使用 gamePath；成功后保留二维码页面，不是正式发布。 |

## 网关参数

`mp_api` 使用 `action`、`workspacePath` 和该 action 的参数。不把前端函数参数、内部 token 或其它 action 的参数混入。参数是否可选不代替业务前置条件和用户授权。

`mp_save_onboarding` 的业务数据放在 `patch` 中；预览/上传用游戏目录，MP 操作用工作区根目录。对象、数组与材料的写入规则见 [数据契约](data-contract.md)。

以下为参数形态示例，变量均应来自本次真实输入或工具结果，不直接提交示例值。

## `get_app_info`

查询并回填当前绑定小游戏信息；不是扫码登录前置验证。

```text
mp_api { action: "get_app_info", workspacePath }
```

## `query_status`

查询 record / qualification / version。返回 status、reason、updatedAt；失败为 status="error"，不自动持久化审批结论。

```text
mp_api { action: "query_status", workspacePath, kind }
```

## `submit_record`

旧的通用小程序备案提交入口。当前协作步骤默认引导用户在平台办理；仅在真实接口支持且用户指定时使用。

```text
mp_api { action: "submit_record", workspacePath, payload }
```

## `submit_game_record`

提交备案签署文件和玩法介绍；payload 可省略，后端汇总当前材料并负责图片上传、成功项复用与提交标记。

```text
mp_api { action: "submit_game_record", workspacePath }
```

可选参数：`payload`。

## `submit_version`

通用版本提交入口，要求真实 auditId；当前版本页面使用 submit_version_by_agent，不混用路径。

```text
mp_api { action: "submit_version", workspacePath, payload }
```

## `get_notifications`

读取真实平台通知。失败返回错误及空列表，空列表不必然表示没有通知。

```text
mp_api { action: "get_notifications", workspacePath }
```

## `get_icpe_sign_summary`

获取签署摘要；scene/network_type 由后端按当前状态计算，networkType 仅兼容旧调用。

```text
mp_api { action: "get_icpe_sign_summary", workspacePath }
```

可选参数：`networkType`。

## `get_game_intro`

读取类目、章节要求与已有备案材料，可能回填状态；修改类目后刷新配置。

```text
mp_api { action: "get_game_intro", workspacePath }
```

## `upload_blob`

上传实际 localPath 并取得 blob 标识；常规备案提交已负责上传，无需 Agent 提前逐张调用。

```text
mp_api { action: "upload_blob", workspacePath, localPath }
```

## `download_blob`

下载或解析真实 blob，使用返回的地址/文件查看。isPdf、bizType、domain 按实际素材类型传入，不自造 savePath 参数。

```text
mp_api { action: "download_blob", workspacePath, blobId }
```

可选参数：`isPdf`、`bizType`、`domain`。

## `save_icpe_signed_file`

保存真实签署文件；通常由 submit_game_record 统一编排，备案在审时拒绝。

```text
mp_api { action: "save_icpe_signed_file", workspacePath }
```

## `submit_game_intro`

提交玩法内容；通常由 submit_game_record 编排，备案在审时拒绝。

```text
mp_api { action: "submit_game_intro", workspacePath }
```

可选参数：`payload`。

## `get_version_list`

读取通用版本列表，失败返回 error；开发版本选择使用 get_dev_version_list。

```text
mp_api { action: "get_version_list", workspacePath }
```

## `stop_service`

停止线上服务，有外部影响；只在用户明确要求该操作与目标时调用，结果未知先查询。

```text
mp_api { action: "stop_service", workspacePath }
```

## `submit_audit`

旧通用提审路径，要求 version，成功应有真实 auditId；不能替代当前 Agent 通道。

```text
mp_api { action: "submit_audit", workspacePath, version }
```

可选参数：`formData`。

## `rollback_version`

回退指定线上版本；只在用户明确要求并确定对象时调用，不因审核失败顺带执行。

```text
mp_api { action: "rollback_version", workspacePath, version }
```

## `get_dev_version_list`

获取并保存可提审开发版本列表；不自动选中版本，失败与空列表分开处理。

```text
mp_api { action: "get_dev_version_list", workspacePath }
```

## `submit_version_by_agent`

当前页面提审路径。除 version_key 外还需非空 version_update_desc（update_desc 仅兼容）。按真实版本列表反查 openid；成功应返回 actual_user_version，不自动记录审批通过或推进步骤。

```text
mp_api { action: "submit_version_by_agent", workspacePath, version_key, version_update_desc }
```

可选参数：`version_update_desc`、`update_desc`、`urgent`、`game_engine`、`network_type`、`whats_new_info`、`set_urgent_info`。

## `get_qc_info`

读取资质组件和类目，恢复平台已保存的材料；材料名称、文件限制、线上确认类型以此为准。

```text
mp_api { action: "get_qc_info", workspacePath }
```

## `get_gov_record_info`

刷新资质及备案流转状态并落盘；qcSubmitState=2、gameIntroSubmitState=2 各自表示对应材料在审。

```text
mp_api { action: "get_gov_record_info", workspacePath }
```

## `submit_qc_info`

上传本地资质材料并真实提交，成功写 submitted 标记；资质在审时拒绝。默认页面提交，Agent 代调需要用户的明确提交请求。

```text
mp_api { action: "submit_qc_info", workspacePath }
```

## `get_privacy_agreement`

读取并回填隐私指引草稿；有草稿不代表协议已经提交或审核通过。

```text
mp_api { action: "get_privacy_agreement", workspacePath }
```

## `submit_privacy_agreement`

提交用户确认的完整隐私指引；需要扫码 ticket 时先通过页面取得，不自行编造确认凭证。

```text
mp_api { action: "submit_privacy_agreement", workspacePath, draft }
```

可选参数：`qrcheck_ticket`。

## `reset_onboarding`

本地重置当前活跃 APPID 流程，清空步骤和材料并保留登录绑定；用户明确要求并了解影响后执行，不用于修复未知读取错误。

```text
mp_api { action: "reset_onboarding", workspacePath }
```
