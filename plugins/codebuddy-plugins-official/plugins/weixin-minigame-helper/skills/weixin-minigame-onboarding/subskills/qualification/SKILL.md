---
name: weixin-minigame-onboarding-qualification
description: 在上线流程 qualification 阶段读取动态资质要求、分析并匹配材料，按用户选择修改文件记录，核对真实提交后交回父流程。
---

# 资质审核

材料要求取自平台配置。

## 进入阶段

1. 检查最新 `qcSubmitState`。为 `2` 时材料在审：不增删、分析或重填材料，不重复提交；用户要求继续时交回父 skill，后端允许免本地材料校验流转。
2. 页面会拉取 `get_qc_info` 对应的配置。配置未取得或用户要求刷新时，调用 `mp_api { action: "get_qc_info", workspacePath }`，按返回的 `qcModules`、`qcCategoryInfo` 判断材料名称、是否必填、组件类型和文件限制。
3. **同步有副作用**：`mp_sync_onboarding` 到达或停留本步骤时会扫描 `file/`，在非在审状态自动分析文本并合并可用文件记录；已有记录优先。页面也可恢复平台已保存的材料。先读现状，不声称所有材料都在等待用户首次授权分析，也不将本地回填称为已经上传提交。
4. 二级类目由接口决定。三级类目从 `category_3_list` 选取，名称与 `qc_info.category_3_id` 同步；缺少合法候选时请求补充，不猜 ID。已有正确选择不为重复进入而重写。

## 文件分析

用户要求分析文件或资料时：

1. 调用 `mp_analyze_qualification_files { workspacePath, extraFiles }`；没有对话附件时省略 `extraFiles`。附件优先传 `{ name, path }`，只有实际取得文件内容时才用 `{ name, content }` 的 base64 形式。
2. 工具返回 `preview`、`uploads`、`unmatched`、`images`、`category3Match`；它会持久化附件并可能更新三级类目，但调用本身不批量写入资质上传记录。
3. `images` 非空时加载 [资质图片分析](../qualification-image-analysis/SKILL.md)。合并文本与图片的匹配预览，用同一组稳定序号展示，避免「确认 1」指向不同文件。
4. 用户已明确指定某文件对应某字段时，只修改该字段。否则展示匹配依据和不确定项，待用户确认后再写入本次选中的字段；不把一次分析自动扩大为修改全部材料。
5. 用 `mp_save_onboarding { workspacePath, patch }` 保存变更并回读。新文件引用使用实际本地路径，保留未涉及字段；用户删除过的文件不因重新分析恢复。结构见 [数据契约](../../references/data-contract.md)。

读取或解析失败时说明真实原因和可行的补充方式。同一批材料没有新增信息时不循环扫描；待用户补充或明确要求重试后再分析。

## 提交与推进

- 常规路径由用户点击页面「提交」：后端上传本地材料并调用 `submitqcinfo`，成功后写 `steps.qualification.submitted = true`。
- 用户说继续时，最新状态若已在审或已有真实 `submitted` 标记，交回父 skill 推进；否则引导先提交，不通过写步骤状态绕过。
- `submit_qc_info` 是实际存在的 MCP action，但本工作流默认使用页面提交。只有用户明确要求 Agent 代提交当前已确认材料时才调用它，检查真实成功结果后再推进。
- 查询进度用 `mp_api { action: "query_status", workspacePath, kind: "qualification" }`。已提交、在审与通过分别报告。

需要解释材料、商业化模式或驳回原因时读取 [资质参考](../../references/qualification/qualification.md)。
