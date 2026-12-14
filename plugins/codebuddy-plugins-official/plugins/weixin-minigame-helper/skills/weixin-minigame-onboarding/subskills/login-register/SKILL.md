---
name: weixin-minigame-onboarding-login-register
description: 核对上线流程 login-register 阶段的微信扫码登录、选中 APPID 与本地项目绑定。
---

# 登录绑定

## 进入阶段

1. 读取当前 `state.login` 和绑定 APPID，核对用户打算上线的游戏与本地项目。
2. 未登录时引导用户在页面完成微信扫码；选中右上角小游戏后页面会自动绑定。绑定失败或存在冲突时按页面实际提示处理。
3. 「开始上线」按钮提供推进指令和重试入口，点击它不是绑定校验的必要条件。用户已经登录、选中且绑定生效后，可以直接在对话中要求继续。
4. 同一 APPID 对应其它本地项目时，由用户选择迁移原流程或中断重开；不替用户重置或切换。

## 推进条件

用户明确确认继续后交回父 skill。`mp_advance_step` 内部检查 `login.status === "active"`；失败时按返回原因补登录或绑定，不再调用旧 Token 登录流程或 `get_app_info` 作为登录前置校验。

## 答疑

注册、主体选择和账号问题按需读取 [注册与登录](../../references/login-register/login-register.md)。凭据在页面输入，不通过聊天收集。
