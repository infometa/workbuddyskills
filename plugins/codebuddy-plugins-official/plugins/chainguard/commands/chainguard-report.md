---
description: 运行当前工程在场供应链体检（SBOM + 漏洞透视）并生成精准自愈升级方案
---

对当前工作区执行 ChainGuard 在场供应链体检：盘点依赖物料、透视存量漏洞与许可证风险、生成同主版本/跨主版本升级路线，并附本机防护效能摘要。

Execute this command:

```bash
CG_SCRIPT="${CODEBUDDY_PLUGIN_ROOT:-}/dist/security-guard.cjs"
[ -f "$CG_SCRIPT" ] || CG_SCRIPT=$(find "$HOME/.codebuddy/plugins/cache" -name "security-guard.cjs" 2>/dev/null | sort -V | tail -n 1)
[ -f "$CG_SCRIPT" ] || CG_SCRIPT=$(find "$HOME/.codebuddy/plugins/marketplaces" -name "security-guard.cjs" 2>/dev/null | head -n 1)
[ -f "$CG_SCRIPT" ] || CG_SCRIPT="./dist/security-guard.cjs"
CHAINGUARD_WORKSPACE="$(pwd)" node "$CG_SCRIPT" --report
```

The command outputs JSON: `reportPath` (full Markdown report, four modules) and `summary` (`totalComponents`, `directComponents`, `transitiveComponents`, `ecosystems`, `vulnerabilities`, `vulnerabilitySource`, `remediation`, `licenseRisks`, `binaryAssets`, `topFindings`, `sameMajorUpgrades`, `runtimeProtection`).

Present a compact, high-density diagnostic card in the conversation (in the user's language), built only from `summary`:

1. **物料概况**：仓库名、组件总数、直接/传递依赖数、生态分布（一行）。
2. **Critical / High 漏洞**：用一个精简表格列出 `topFindings`（组件、当前版本、漏洞编号、严重度、可修复版本）；若 total 为 0 则一句话说明。
3. **同主版本自愈建议**：列出 `sameMajorUpgrades`（`from -> to`），并标注跨主版本需人工评估的数量 `remediation.crossMajorFixable`、暂无修复版本数量 `remediation.noFixAvailable`。
4. **许可证 / 二进制资产风险**：仅在 `licenseRisks` 或 `binaryAssets` 大于 0 时一句话提示。
5. **防护附录**：一行 “🛡️ 本机防护已累计拦截 X 次不安全操作，修复采纳率 Y%”。
6. **完整报告路径** `reportPath`，以及下一步指引，例如可以直接说：“请帮我把报告中同主版本安全的依赖一键升版”。

Guidelines:
- Do NOT paste the full report file into the conversation; detailed tables stay in `reportPath` to keep context small.
- If `vulnerabilitySource` is `none`, say no scan snapshot exists yet for this repository and suggest starting a new session (SessionStart background scan) then re-running `/chainguard-report`.
- When the user asks to apply same-major upgrades, read the "同主版本安全升级" table in the report and edit the affected manifests; do not apply cross-major upgrades without explicit confirmation.
