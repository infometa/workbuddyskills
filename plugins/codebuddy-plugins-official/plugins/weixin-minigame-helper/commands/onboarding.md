---
name: weixin-minigame-helper:commands:onboarding
description: "打开或继续微信小游戏上线对接流程。"
argument-hint: "[工作区目录]"
---

# 上线对接

读取已安装的 `weixin-minigame-onboarding` 父 skill，并按其中的入口、阶段路由和推进规则执行；本命令不维护第二套上线流程。

用户提供目录时核对它与当前工作区的关系，不递归选中某个游戏后把游戏目录当成另一个工作区，也不机械向上改路径。缺少确定的工作区时才询问。

WorkBuddy 使用 `open_onboarding { workspacePath, platform: "workbuddy" }`。面板地址在同一工作区的本地服务运行期间保持稳定。工具返回需展示的 URL 时打开，返回 `[PANEL ALIVE]` 时沿用已打开的面板。状态不可信或打开失败时保留进度，按父 skill 处理。若 `mp_sync_onboarding` 返回的新地址与已告知用户的不同，在回复中给出新地址。
