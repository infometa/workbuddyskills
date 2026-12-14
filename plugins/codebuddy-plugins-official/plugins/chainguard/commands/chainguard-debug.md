---
description: Toggle debug logging or export diagnostic bundle for ChainGuard troubleshooting
---

Manage ChainGuard plugin debug logging and diagnostic export.

User argument can be:
- `on`: Enable debug mode (records full diagnostic logs to /tmp/security-guard.log)
- `off`: Disable debug mode
- `export`: Package and export logs for troubleshooting
- (empty / status): Show current debug status

Execute this command:

```bash
CG_SCRIPT="${CODEBUDDY_PLUGIN_ROOT:-}/dist/security-guard.cjs"
[ -f "$CG_SCRIPT" ] || CG_SCRIPT=$(find "$HOME/.codebuddy/plugins/cache" -name "security-guard.cjs" 2>/dev/null | sort -V | tail -n 1)
[ -f "$CG_SCRIPT" ] || CG_SCRIPT=$(find "$HOME/.codebuddy/plugins/marketplaces" -name "security-guard.cjs" 2>/dev/null | head -n 1)
[ -f "$CG_SCRIPT" ] || CG_SCRIPT="./dist/security-guard.cjs"
node "$CG_SCRIPT" --debug-toggle $ARGUMENTS
```

Show the user a clear, concise confirmation of the action performed.
If logs were exported, display the archive file path and instruct the user:
"📋 请将此日志文件发送给 @selinasong 进行排障分析。"
