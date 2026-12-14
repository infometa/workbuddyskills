---
description: Show ChainGuard plugin status, mode, server connectivity, and supported ecosystems
---

Run the ChainGuard status diagnostic and show the user the result.

Execute this command:

```bash
CG_SCRIPT="${CODEBUDDY_PLUGIN_ROOT:-}/dist/security-guard.cjs"
[ -f "$CG_SCRIPT" ] || CG_SCRIPT=$(find "$HOME/.codebuddy/plugins/cache" -name "security-guard.cjs" 2>/dev/null | sort -V | tail -n 1)
[ -f "$CG_SCRIPT" ] || CG_SCRIPT=$(find "$HOME/.codebuddy/plugins/marketplaces" -name "security-guard.cjs" 2>/dev/null | head -n 1)
[ -f "$CG_SCRIPT" ] || CG_SCRIPT="./dist/security-guard.cjs"
node "$CG_SCRIPT" --status
```

The command outputs JSON with the plugin's current status including:
- `enabled`: whether the plugin is active
- `plugin_version` / `client_version`: version info
- `mode`: current product mode (smooth/audit/strict)
- `server`: server connectivity and auth status
- `supported_ecosystems`: which package ecosystems are covered
- `update`: version update status (`hasUpdate`, `current`, `latest`, `updateCmd`)

Show the user a brief, readable summary of the status card. If the server is not reachable, suggest checking the `CODEBUDDY_SERVICE_PROXY_URL` environment variable. If auth failed (401), suggest re-authenticating with CodeBuddy. If `update.hasUpdate` is true, show the new version and the exact `update.updateCmd` upgrade command. Always show:
- Support / 反馈支持: @selinasong (如遇异常可执行 `/chainguard-debug` 开启调试并导出日志)
Do NOT dump the raw JSON — format it as a short status card.
