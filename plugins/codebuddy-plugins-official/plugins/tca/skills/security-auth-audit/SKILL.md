---
name: security-auth-audit
description: 审计认证、会话管理、身份验证相关代码，包括登录流程、JWT 处理、密码重置、session cookie、OAuth 回调等。
allowed-tools: read_file, search_content, search_file, list_dir
---

# 认证审计方法

## 适用范围

- 带登录 / 登出 / session 的后端服务
- 校验用户身份或签发 token 的代码
- OAuth / OIDC / SAML 集成代码

## 检查清单

按下列子类逐条对照。明显不存在的类别可以跳过。每个候选的 `category` 字段填**该子类的 tag**（如 `auth.jwt.no_verify`）。

### 1. JWT 处理 — `auth.jwt.no_verify` / `auth.jwt.algo_confusion` / `auth.jwt.weak_secret` / `auth.jwt.exp_missing`

**关注模式**：

- 用 `jwt.decode()` 代替 `jwt.verify()`（未校验签名）
- `jwt.verify(token, secret, { algorithms: [...] })` 中 `algorithms` 缺失或为通配（接受 `none`，或同时接受 HS256 和 RS256 → 密钥混淆攻击）
- 密钥从硬编码字符串或弱默认值加载
- Token 从 query string / URL 接收（易通过日志和 referrer 泄露）
- 未强制 `expiresIn` / `exp` 声明

**不算漏洞**：

- `jwt.decode()` 仅用于在 `jwt.verify()` 前检视 header / claims
- `algorithms` 明确指定为单一强算法

### 2. 密码处理 — `auth.password.plaintext` / `auth.password.weak_hash` / `auth.password.timing_attack`

**关注模式**：

- 明文密码比对：`if (db.pw === input.pw)`
- 弱散列：`md5`、`sha1`、无盐 `sha256`
- 快速散列且无工作因子：裸 `sha256`、`sha512` 用于密码
- 存在时序攻击的比较（用常规 `==` 而非常量时间比较）——仅当明显是敏感值比较时才标记

**不算漏洞**：

- `bcrypt`、`argon2`、`scrypt`、`pbkdf2` 配合合理工作因子
- 常量时间比较器（如 `crypto.timingSafeEqual`）

### 3. 会话管理 — `auth.session.predictable` / `auth.session.cookie_flags` / `auth.session.no_invalidation` / `auth.session.fixation`

**关注模式**：

- Session ID 可预测（计数器、时间戳、非 CSPRNG 来源）
- Session ID 通过 URL 传递而非 cookie
- Cookie 缺少 `HttpOnly` / `Secure` / `SameSite`
- 登出时服务端未失效 session
- 登录后未轮换 session（存在 session fixation 风险）

**不算漏洞**：

- Session ID 由 `crypto.randomUUID()` / `crypto.randomBytes()` 生成
- Cookie 带 `HttpOnly; Secure; SameSite=Strict|Lax`

### 4. 密码重置 / 账户恢复 — `auth.reset.predictable_token` / `auth.reset.reusable_token`

**关注模式**：

- 重置 token 可预测或过短
- 旧 token 仍可被接受（未失效上一枚）
- 重置流程可枚举已注册邮箱
- 重置端点未要求旧密码，且未限流

### 5. OAuth / OIDC 回调 — `auth.oauth.csrf` / `auth.oauth.open_redirect` / `auth.oauth.no_pkce`

**关注模式**：

- 未校验 `state` 参数（OAuth 回调 CSRF）
- `redirect_uri` 接受不受信来源且未白名单
- OIDC 缺少 `nonce` 校验
- Access token 或 authorization code 泄露到 URL / 日志
- 公共客户端未使用 PKCE

### 6. 认证绕过逻辑 — `auth.bypass.middleware_gap` / `auth.bypass.debug_flag` / `auth.bypass.trusted_header`

**关注模式**：

- 中间件对某些路由被跳过，起因于路径前缀匹配缺陷（例如 `/admin/../public/x` 绕过 `/admin` 守卫）
- 调试 / 测试用的布尔开关被带到生产
- 直接把 `x-forwarded-for` 这类可伪造头当作身份来源

## 常见误报模式

- 中间件链上已有 `authenticate()`，即使逻辑跨多个文件：追一下调用链，不要第一眼就报
- 单独的 `jwt.decode()` 后紧跟同一 token 的 `jwt.verify()`：不算
- CSPRNG 生成的 128 bit 以上熵的重置 token：足够强，不报

## 输出

按 `security-discovery` 子 agent 的输出契约落盘 candidate JSON，`category` 字段用本文档列出的子类 tag。示例：

```json
{
  "id": "f-auth-1",
  "file": "src/auth/jwt.ts",
  "line": 42,
  "category": "auth.jwt.no_verify",
  "severity": "高",
  "confidence": 9,
  "description": "使用 jwt.decode() 而非 jwt.verify() 处理外部传入 token，未校验签名"
}
```