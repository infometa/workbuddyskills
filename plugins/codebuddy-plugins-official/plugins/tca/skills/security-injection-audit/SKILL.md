---
name: security-injection-audit
description: 审计注入类漏洞，包括 SQL 注入、NoSQL 注入、命令注入、模板注入、LDAP 注入、XXE、路径穿越。
allowed-tools: read_file, search_content, search_file, list_dir
---

# 注入类审计方法

## 适用范围

- 后端服务、API、接受外部输入的 CLI 工具
- 从用户可控数据构造 SQL / 命令 / 模板 / 文件路径的代码

## 检查清单

按下列子类逐条对照。明显不存在的风险可以跳过。每个候选的 `category` 字段填**该子类的 tag**（如 `injection.sql`）。

### 1. SQL 注入 — `injection.sql`

**关注模式**：

- 字符串拼接构造 SQL：`"SELECT * FROM users WHERE id=" + x`
- 模板字符串裸拼 SQL：`` `SELECT * FROM u WHERE id=${x}` ``
- ORM 的 raw query API 传入未清洗输入：
  - Prisma：`$queryRawUnsafe`、`$executeRawUnsafe`
  - TypeORM：`query()`、`createQueryBuilder().where()` 里拼接
  - SQLAlchemy：`text()` + 字符串格式化
  - Django ORM：`raw()`、`extra()`
  - Sequelize：`sequelize.query()` 绕过 `:variable` 占位

**不算漏洞**：

- 参数化查询：`db.query('... WHERE id=$1', [x])`
- ORM 安全 API：`prisma.user.findUnique({ where: { id } })`
- 拼接的是硬编码值或非用户可控值

### 2. NoSQL 注入 — `injection.nosql`

**关注模式**：

- MongoDB：把 `req.body` 原始 JSON 直接传入 `find()` 过滤条件
- 从 `req.body` 构造查询对象，未白名单化 key / operator
- `$where` 表达式基于字符串输入

**不算漏洞**：

- 按字段显式提取并类型强转
- Mongoose schema 校验后的查询

### 3. 命令 / Shell 注入 — `injection.command`

**关注模式**：

- Node：`child_process.exec(cmd)`、`execSync`、`spawn` 带 `{shell:true}` 且 `cmd` 用户可控
- Python：`os.system`、`subprocess.*(..., shell=True)` 传入不可信输入
- Go：`exec.Command("sh", "-c", input)`
- Java：`Runtime.getRuntime().exec(str)`

**不算漏洞**：

- `exec.Command("bin", arg1, arg2)` 参数分开传（无 shell）
- 输入完全白名单化（匹配固定集合）

### 4. 模板注入 (SSTI) — `injection.template`

**关注模式**：

- Jinja2 / Nunjucks / Handlebars / EJS 把用户输入当模板渲染
- `render_template_string(user_input)`（Flask，典型红旗）
- 任何模板字符串本身来自用户的场景

**不算漏洞**：

- 用户数据只作为模板数据传入：`render(tpl, {name: userName})`
- 开启了自动转义，且仅数据部分用户可控

### 5. 路径穿越 — `injection.path-traversal`

**关注模式**：

- `fs.readFile(userPath)` / `open(userPath)` 允许 `../`
- `path.join(baseDir, userInput)` 未做 `startsWith(baseDir)` 校验
- 按文件名从目录直接读文件、未规范化

**不算漏洞**：

- 用户输入对照文件名白名单校验
- 输入通过间接表映射（id → 真实路径）

### 6. XXE — `injection.xxe`

**关注模式**：

- XML 解析器开启外部实体解析：
  - Java：`DocumentBuilderFactory` 未设 `disallow-doctype-decl`
  - Python：`lxml.etree` 默认配置、旧版 `xml.etree`
  - Node：`libxmljs` 带 `noent: true`

## 常见误报模式

- ORM 安全 API：即使有输入流入也不算注入
- 硬编码表名 / 列名参与字符串拼接：不算注入
- `scripts/` 目录下开发者本地跑的 shell 脚本：除非能给出具体不可信触发路径，视为低风险
- 客户端 JS 里做类 SQL 过滤：不算注入（数据本就是客户端拥有的）

## 输出

按 `security-discovery` 子 agent 的输出契约落盘 candidate JSON，`category` 字段用本文档列出的子类 tag。示例：

```json
{
  "id": "f-injection-1",
  "file": "src/api/user.ts",
  "line": 42,
  "category": "injection.sql",
  "severity": "高",
  "confidence": 8,
  "description": "用户输入 req.query.id 未经清洗直接拼接进 SQL 查询"
}
```
