# 数据契约

仅在定位文件、保存草稿或处理写入结果时读取。以下是本仓库 MCP 实现的约定，平台字段以工具的实际返回为准。

## 项目与路径

| 值 | 来源与用途 |
|---|---|
| `workspacePath` | 当前工作区根目录；MP 工具、状态和材料存储的锚点 |
| `gamePath` | `mp_get_active_game_status.gamePath` 或可信 `state.activeGamePath`；读取源码、预览与上传使用此目录 |
| 游戏目录标识 | 可信状态的 `activeGameMd5`；由后端按当前配置解析，不自行重新计算或沿用旧项目的 MD5 |
| 当前流程 | 同一游戏标识下的 `active-app.json` 指向当前 APPID；用工具返回的绑定信息核对，不直接改指针 |
| 状态文件 | 游戏标识目录下按 APPID 隔离的 `onboarding.json`；通过 MP 工具读写 |
| 截图与资质文件 | 游戏标识目录下的 `image/` 与 `file/`，按本地游戏共享，使用前再次核对活跃项目和绑定 APPID |

`mp_get_onboarding` 返回 `{ state, stateDegraded?, notice? }`；其中 `state.activeGamePath`、`state.activeGameValid`、`state.activeGameMd5` 是当前项目标识，APPID 取 `state.login.account.appid`。优先使用分析工具返回的真实 `path`、`available_images`；需列目录时，结合工作区和 `activeGameMd5` 定位。只有旧版本工具缺少标识时才只读工作区配置的 `activeGame.md5` 作兼容核对；配置无效则回到父流程选择项目，不猜目录。

## 增量保存

```text
mp_save_onboarding { workspacePath, patch }
```

对象递归合并，数组与标量整体替换。仅提交本次变更；数组写入前读取现状并保留未涉及项。`fields` 中每个字段是 `{ value, userNote }`，不用裸字符串替代对象，也不为生成草稿清空已有用户备注。

保存后检查 `validationError`、`blockedQualificationWrite`、`blockedGameRecordWrite`、`blockedVersionReviewWrite`。返回 state 不代表所有键都已写入，回读实际目标值再报告结果。不传内部放行标记，不改登录、签署或审批状态来绕过门禁。

## 备案章节

`playDescription` 的类目字段为 `select_type_id`、`select_sub_type_id`；网络类型仅在平台支持时使用。章节列表为 `section_list`，每项保留工具返回的 `intro_id`、`content`、`blob_id_list`、`section_name`、`is_sys_func`、`userNote`。

- `blob_id_list` 是扁平字符串数组。新分析写入真实本地图片路径；接口已返回的 blob ID 原样保留于未修改章节。
- 系统功能按独立章节记录，名称不重复；其内容项标识从当前元数据取得。
- 当前类目的必填项和数量限制优先取接口与 `requiredIntroItems`。缺失项由 `missingRequired` 辅助定位，不能为填满章节创造游戏功能。
- `screenshot_analysis_completed_at` 记录一次真实图像分析已保存，不代表材料完整、已签署或已提交。
- 备案提交由后端把本地图片上传并替换成 blob ID；Agent 通常无需逐张上传。需要查看已上传图片时使用实际的 `download_blob` action。

## 资质文件

`qualificationUploads` 以平台返回的字段 key 为键。复用分析工具返回的 upload 结构；多文件记录使用 `{ status, files: [{ filePath, fileName }], fileCount }`，保留工具提供的其它必要字段。

用户只修改一个资质字段时，patch 只包含该键；该键的 `files` 数组是修改后的完整列表。新文件使用真实本地路径；平台已保存的材料可能由接口恢复为 media ID，两类来源不拼成重复记录。已删除引用记录在 `qualificationRemovedFileRefs`，非用户明确恢复不重新加入。

## 修改诉求

`revisionRequests` 条目形态为 `{ id, target, note, createdAt, resolved }`。新请求有充分信息时当前回合就完成修改；只有待补信息、待确认或未完成的项才进入待处理队列。正常处理后，在保留其它条目的完整数组中标记对应项 `resolved: true`。用户取消请求时，与页面取消操作一致：移除指定的未处理条目，并只清理该请求对应目标的旧 `userNote`，保留字段实际值、其它请求及无关备注；不新增未经定义的取消状态，也不重新执行已取消的请求。
