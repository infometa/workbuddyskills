# 字段来源

只有用户询问可选值、选择不合法或需要修正字段时才展示相关选项；不在每次进入阶段时打印全量枚举。

| 字段 | 权威来源 | 处理方式 |
|---|---|---|
| 备案一二级类目 | `get_game_intro` 的 `intro_type_info_list`、分析工具的同源 ID/名称 | 从当前列表选取，名称与 ID 成对更新；用户已确认选择优先 |
| 备案必填章节与图片数量 | 当前类目 `required_intro_item_list`、`optional_intro_item_list` 和 `requiredIntroItems` | 按当前配置生成与检查，不将某类目的结构套给其它类目 |
| 备案网络类型 | 平台是否允许选择、接口上次值与真实源码分析 | 由后端控制回填；不支持时不强写 |
| 资质二级类目 | `get_qc_info` 的 `category_2_name` | 只读，不经 Agent 改写 |
| 资质三级类目 | `category_3_list` 的名称与 ID | `fields.qualificationThirdCategory` 与 `qc_info.category_3_id` 同步；没有合法 ID 时不猜 |
| 资质材料与文件类型 | `qcModules` 的组件配置、是否必填及上传限制 | 线上确认项不分配文件；仅 PDF 的项不接收图片 |
| 版本引擎 | 平台 `versionReviewGameEngineOptions`、已知检测结果与用户明确指定的自定义引擎 | 不强行把未知引擎匹配为近似枚举 |
| 提审版本 | 真实 `devVersionList`、用户选中的 `selectedDevVersionKey` | 不自动选最新版本；openid 由真实列表关联 |
| 版本网络类型 | `versionReviewCanSelectNetworkType`、`versionReviewLastNetworkType` 与顶层 `network_type` | 仅平台允许时修改；后续平台回填可能覆盖本地值 |
| 加急状态与额度 | `auditExpedited`、`versionReviewCanShowSetUrgent`、`versionReviewRemainUrgentCnt` 等实际字段 | 默认不加急，不把剩余次数写死为规则 |
| 适龄与隐私状态 | 当前接口返回的整体状态 | 分清已生成草稿与平台已配置；不因文本非空而标为通过 |

工具返回 `isFallback` 时说明它是兜底建议。平台配置缺失或请求失败时，展示已知信息与缺口；后端的内置默认配置不替代对当前账号的最终确认。
