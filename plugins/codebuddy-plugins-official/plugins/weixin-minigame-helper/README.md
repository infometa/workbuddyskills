# 小游戏开发者助手

小游戏开发者助手 —— 预览、调试、真机预览、发布一站式解决。

## 功能概览

- **浏览器预览**：本地实时运行微信小游戏，支持多机型模拟
- **自动重载**：代码修改后自动刷新预览
- **画面截图**：单帧截图与多帧连拍，AI 可随时查看游戏画面
- **真机预览**：一键生成二维码，微信扫码即可真机体验
- **发布上传**：直接上传到微信平台，无需打开开发者工具
- **AI 驱动**：代码生成后自动预览，发现错误自动修复

## 快速上手

### 启动本地服务

在终端启动小游戏助手，再在 WorkBuddy 中打开对应工作区：

```bash
npx -y --prefer-online @weadmin/weixin-minigame-helper-mcp@latest --platform workbuddy --panel-service "/项目工作区"
```

每个工作区有独立的本地服务、面板地址、预览和日志。同一工作区的对话复用服务和微信扫码会话。可以在不同终端同时启动多个工作区。关闭某个工作区的页面并完成请求后，该服务空闲 20 分钟会自动退出。也可以在启动终端按 Ctrl+C，或指定工作区停止：

```bash
npx -y --prefer-online @weadmin/weixin-minigame-helper-mcp@latest --platform workbuddy --stop-panel-service "/项目工作区"
```

源码调试时，构建后可用 `npm run workbuddy:panel -- /项目工作区` 启动，`npm run workbuddy:panel:stop -- /项目工作区` 停止。对话未关联项目目录时，调用 `get_logs` 等工具需带 `workspacePath` 指定工作区。

### 自然语言交互

直接告诉 AI 你想做什么：

- "帮我做一个打砖块小游戏"
- "预览一下小游戏"
- "真机预览"
- "发布到微信"

AI 会自动调用对应工具完成操作。

### 斜杠命令

| 命令 | 功能 |
|------|------|
| `/weixin-minigame-helper:preview` | 启动游戏预览 |
| `/weixin-minigame-helper:device-test` | 真机预览 |
| `/weixin-minigame-helper:publish 1.0.0` | 发布到微信 |
| `/onboarding` | 打开或继续上线对接 |

## 真机预览与发布配置

真机预览和发布需要配置微信 AppID 和上传密钥：

1. 在 `project.config.json` 中确保 `appid` 字段已填写
2. 设置上传密钥（从[微信公众平台](https://mp.weixin.qq.com/) → 开发 → 开发设置 → 小程序代码上传密钥 下载）
3. 如遇 IP 白名单错误，请在微信公众平台 → 开发 → 开发设置 → IP白名单 中添加本机 IP

## 项目结构要求

确保你的微信小游戏项目包含以下文件：

```
├── game.js                 # 入口文件（必须）
├── game.json               # 游戏配置（必须）
└── project.config.json     # 项目配置（必须）
```

## 常见问题

**Q: 提示"这不是一个标准的微信小游戏结构"**
A: 请检查项目是否包含 `game.js`、`game.json`、`project.config.json` 三个文件。

**Q: 真机预览提示配置缺失**
A: 请确保 `project.config.json` 中填写了正确的 `appid`，并配置了上传密钥。

**Q: 上传提示 IP 白名单错误**
A: 前往微信公众平台 → 开发 → 开发设置 → IP白名单，添加本机公网 IP。
