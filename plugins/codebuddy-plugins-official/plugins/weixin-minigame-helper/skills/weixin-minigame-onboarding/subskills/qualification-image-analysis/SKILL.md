---
name: weixin-minigame-onboarding-qualification-image-analysis
description: 在 qualification 阶段读取真实资质图片，按平台字段配置识别材料类型并提出匹配建议，经用户选择后写入对应文件记录。
---

# 资质图片分析

由 [资质审核](../qualification/SKILL.md) 根据用户的资料分析请求加载。

## 读取与匹配

1. 读取最新可信状态，确认当前为 `qualification` 且 `qcSubmitState !== 2`。项目切换或在审时不写材料。
2. 优先使用当前 `mp_analyze_qualification_files` 返回的 `images[].path`。用户明确指定的图片也可使用；目录定位见 [数据契约](../../references/data-contract.md)。
3. 对每张图片使用宿主的图片查看能力，结合标题、正文、公章、编号和文件完整性判断类型。不得凭文件名或某个孤立关键词确定材料归属。
4. 以 `get_qc_info` 返回的组件和材料要求筛选候选：线上确认项不分配文件，仅 PDF 的字段不分配图片。字段名称相似时也使用实际返回的字段 key，不凭记忆配对。
5. 展示文件、建议字段、依据和不确定项；与文本预览共用稳定序号。模糊、打不开或无法判断的图片说明实际原因，允许用户指定字段或补充清晰文件。

## 确认与保存

用户已明确指定文件和字段时可直接保存该对应项；其它匹配建议等待用户确认。只写本次选中的字段，保留未涉及项；用户已删除的材料不因扫描重新恢复。

调用 `mp_save_onboarding { workspacePath, patch }` 写入 `qualificationUploads`，新文件使用真实本地路径，不主动上传换取 blob。对应字段的文件列表整体替换，格式见 [数据契约](../../references/data-contract.md)。检查工具返回的阻止信息并回读，报告实际保存结果；本步骤不自动提交资质或推进大步骤。
