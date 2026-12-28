---
name: tendering
display_name: 千览标讯
display_name_en: Qianlan Tendering
description: 使用千览标讯查询全国招标公告、中标结果、单位画像、项目时间线与投标资料。调用前需配置用户本人的千览标讯访问密钥（API Key），工具可能根据账号权限返回公开数据或受限字段。
description_zh: 查询全国招标公告、中标结果、单位画像、项目时间线与投标资料。
description_en: Query nationwide tender notices, award results, company profiles, project timelines, and bidding documents via Qianlan Tendering.
version: "1.0.0"
author: 千览标讯
---

# 千览标讯（招标采购数据查询）

这个 Skill 让 AI 助手通过千览标讯 MCP 或 REST API 查询公开招投标数据、核对单位与项目关系。**所有调用都必须使用用户本人的访问密钥**，不要匿名调用，也不要编造数据。

## 鉴权与配置

1. 使用前确认已配置用户本人的千览标讯访问密钥，不要把密钥写入代码、日志或公开回复。
2. 优先使用已配置的 MCP 服务：
   - MCP 地址：`https://huassr.com/mcp`（兼容 `POST /` 与 `POST /mcp`）
   - 请求头：`Authorization: Bearer <用户访问密钥>`
   - JSON 配置示例：

```json
{
  "mcpServers": {
    "tendering": {
      "url": "https://huassr.com/mcp",
      "headers": {
        "Authorization": "Bearer <用户访问密钥>"
      }
    }
  }
}
```

3. 如果当前环境没有 MCP 工具，可改用 REST API：基础地址 `https://huassr.com/api/v1`，同样带 `Authorization: Bearer $TENDERING_API_KEY`。不要把 `$TENDERING_API_KEY` 当作公开值或环境变量证据输出。
4. 用户没有可用密钥时，先说明需要配置访问密钥，不要调用接口或编造数据。

## 权限与返回处理

- 接口会根据当前账号权限返回公开数据、完整数据或受限字段。
- 如果工具结果包含 `locked: true`：
  1. 先回答已返回的公开部分；
  2. 明确告诉用户其余内容当前账号无权查看；
  3. 不要猜测或伪造未返回的金额、联系方式、统计或历史记录。
- 收到 `429`（频次或每日额度超限）时，说明稍后重试或次日重置，不要循环重试。
- 功能未启用或暂无数据时接口可能返回空状态或 `204`（工具显示 `available: false`），按“暂无数据/暂未开放”回复，不要编造。

## 工具清单（与 MCP tools/list 同步）

### 标讯检索与详情

| MCP 工具 | 用途 | REST 接口 |
| :--- | :--- | :--- |
| `search_tenders` | 关键词、地区、行业搜索公告列表卡片 | `GET /tenders` |
| `match_tenders` | 关键词、地区、行业、分类、预算区间、发布时间组合筛选 | `GET /tenders` |
| `get_tender` | 按公告 ID 获取详情 | `GET /tenders/{id}` 或 `GET /tenders/{id}/detail` |
| `list_regions` | 省/市/区县行政区划 | `GET /regions`、`GET /regions/{code}/children` |
| `list_tags` | 行业标签与公告数量 | `GET /tags` |
| `get_tender_awards` | 结构化中标结果（中标单位、金额、日期） | `GET /tenders/{id}/awards` |
| `get_tender_award_lots` | 同项目分包成交结果 | `GET /tenders/{id}/award-lots` |
| `get_tender_changes` | 更正公告变更要点 | `GET /tenders/{id}/changes` |
| `get_similar_tenders` | 同标签、同地区、预算相近的近期项目 | `GET /tenders/{id}/similar` |
| `get_tender_related_companies` | 同采购单位/代理机构近期公告与相关公告 | `GET /tenders/{id}/related-companies` |
| `get_project` | 按项目键获取招标、更正、中标、终止时间线 | `GET /projects/{key}` |

### 单位画像与目录

| MCP 工具 | 用途 | REST 接口 |
| :--- | :--- | :--- |
| `search_companies` | 按名称片段搜索采购人、代理机构、中标单位 | `GET /companies/search?q=` |
| `get_company_profile` | 单位基础画像与最近公告 | `GET /companies?name=` |
| `list_companies` | 单位画像目录，可按名称、角色、地区、行业筛选 | `GET /companies/directory` |
| `get_company_wins` | 单位中标记录与趋势 | `GET /companies/wins?name=` |

### 地区与行业概览

| MCP 工具 | 用途 | REST 接口 |
| :--- | :--- | :--- |
| `get_region_overview` | 地区标讯概览、近期公告与统计 | `GET /regions/{code}/overview` |
| `get_tag_overview` | 行业标讯概览、近期公告与统计 | `GET /tags/{tag}/overview` |

### 深度分析

| MCP 工具 | 用途 | REST 接口 |
| :--- | :--- | :--- |
| `get_buyer_insights` | 采购人品类、月份、预算区间与历史供应商 | `GET /companies/buyer?name=` |
| `get_supplier_market` | 中标单位市场、主要地区、行业与采购人 | `GET /companies/market?name=` |
| `get_industry_winners` | 行业分省中标单位分布 | `GET /tags/{tag}/winners` |
| `get_supplier_lots` | 企业标包记录与分省成交价 | `GET /companies/lots?name=` |
| `get_tag_lot_prices` | 行业分包成交价与分省区间 | `GET /tags/{tag}/lot-prices` |
| `get_decisions` | 续采、重招、可比成交、采购意向、时间变更链 | `GET /decisions?notice=` 或 `?buyer=` |

### 投标资料库与核验

| MCP 工具 | 用途 | REST 接口 |
| :--- | :--- | :--- |
| `get_company_assets` | 当前账号维护的企业、资质、人员、业绩 | `GET /me/bid-profile` |
| `check_expiry` | 证书与资质到期检查 | `GET /me/bid-profile/expiry?days=` |
| `match_requirements` | 招标资格要求与资料库逐项比对 | `POST /me/bid-profile/match` |
| `compare_claims` | 标书人员/资质声明与资料库比对 | `POST /me/bid-profile/compare-claims` |

## 推荐工作流

1. **找标**：先用 `list_regions` / `list_tags` 确定地区和行业，再用 `match_tenders` 或 `search_tenders` 组合筛选；对候选项目用 `get_tender` 看详情，用 `get_tender_awards`、`get_tender_changes`、`get_project` 看清结果、更正与项目全流程。
2. **查单位与关系**：`search_companies` 确认单位全称 → `get_company_profile` / `get_company_wins` 看基础画像与中标 → 可继续用 `get_buyer_insights`、`get_supplier_market`、`get_supplier_lots` 或 `get_decisions` 做深入分析；遇到锁定字段时只展示公开部分。
3. **看地区/行业行情**：`get_region_overview` / `get_tag_overview` 查看概览；`get_industry_winners` / `get_tag_lot_prices` 查看深度数据。
4. **核验标书**：先从 `get_company_assets` 找到企业 ID，再用 `check_expiry` 查过期项；对招标要求调用 `match_requirements`，对本地标书声明调用 `compare_claims`。只传结构化字段，不整篇上传标书；结论只做资料核对，不构成资格审查或中标结论。

## 回复要求

- 用中文简洁回答；列出公告 ID、标题、发布日期、地区、预算/截止时间（若有）和结论。
- 需要回原文时附来源链接或提示用户打开对应公告详情；最终以官方公告和招标文件为准。
- 标注数据来自千览标讯已收录公告，不承诺全网无遗漏，不替用户报名、投标或承诺中标。
- 遇到字段锁定、无权限或密钥无效，直接说明原因，不绕过限制。
