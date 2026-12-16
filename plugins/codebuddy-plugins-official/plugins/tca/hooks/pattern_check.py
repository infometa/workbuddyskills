#!/usr/bin/env python3
"""L1 pattern check — PostToolUse hook for TCA(腾讯云代码分析) security plugin.

Runs regex/substring checks from patterns.py against files just written or
edited by the AI. On a match, injects a non-blocking security reminder into
the AI's context via `hookSpecificOutput.additionalContext`.

Targets CodeBuddy IDE first (tool_name and field names follow the IDE Hook input spec). Also handles CodeBuddy Code style names as a fallback, so the same script works if the plugin is loaded from a CLI runtime.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from patterns import check_patterns  # noqa: E402


# Editing tool names. IDE-style (per ide-zh/hooks.md appendix E) first;
# CLI-style kept as fallback. Unknown tool_name → skip.
_EDIT_TOOLS = {
    # IDE style (Craft Agent)
    "write_to_file",
    "replace_in_file",
    # Additional IDE tools present in current runtime but not yet listed
    # in the public mapping table — kept for coverage.
    "edit_file",
    "multi_replace",
    # CLI style
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
}


def _extract_path(tool_input: dict) -> str:
    """Pull the target file path from tool_input.

    Field name priority follows IDE spec first (`filePath` per the sample hook in ide-zh/hooks.md), then falls back to CLI / other variants.
    """
    for key in ("filePath", "file_path", "path", "notebook_path"):
        v = tool_input.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


def _extract_content(tool_name: str, tool_input: dict) -> str:
    """Pull the newly-written content across tool variants.

    We only scan the *new* content, not the full resulting file — this matches
    the upstream security-guidance behavior and keeps the check cheap.
    """
    # Full-file writes: single content field.
    if tool_name in ("write_to_file", "Write"):
        return tool_input.get("content", "") or ""

    # Single-shot search/replace edits.
    if tool_name in ("replace_in_file", "Edit"):
        for key in ("new_str", "new_string", "newString"):
            v = tool_input.get(key)
            if isinstance(v, str) and v:
                return v
        return ""

    # edit_file uses a single code_edit blob.
    if tool_name == "edit_file":
        for key in ("code_edit", "codeEdit"):
            v = tool_input.get(key)
            if isinstance(v, str) and v:
                return v
        return ""

    # multi_replace / MultiEdit: concatenate all new_string values so a single
    # scan covers every hunk in the same call.
    if tool_name in ("multi_replace", "MultiEdit"):
        edits = tool_input.get("edits") or []
        parts = []
        for e in edits:
            if not isinstance(e, dict):
                continue
            for key in ("new_string", "new_str", "newString"):
                v = e.get(key)
                if isinstance(v, str) and v:
                    parts.append(v)
                    break
        return "\n".join(parts)

    # NotebookEdit: notebook cells edit.
    if tool_name == "NotebookEdit":
        return tool_input.get("new_source", "") or tool_input.get("source", "") or ""

    # Unknown shape → best-effort: try common single-string fields. Kept
    # narrowly to well-known "new-content-holding" field names so we don't
    # accidentally scan an `old_str` field on some future tool variant.
    for key in ("content", "new_string", "new_str", "code_edit", "text"):
        v = tool_input.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


def _emit(payload: dict) -> None:
    """Emit stdout JSON and exit 0. Any output failure is swallowed."""
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False))
        sys.stdout.flush()
    except Exception:
        pass
    sys.exit(0)


def main() -> None:
    # Read stdin defensively — never let hook errors block the user.
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        _emit({"continue": True})
        return

    tool_name = data.get("tool_name") or ""
    if tool_name not in _EDIT_TOOLS:
        _emit({"continue": True})
        return

    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        _emit({"continue": True})
        return

    file_path = _extract_path(tool_input)
    content = _extract_content(tool_name, tool_input)

    if not file_path and not content:
        _emit({"continue": True})
        return

    try:
        matches = check_patterns(file_path, content)
    except Exception:
        _emit({"continue": True})
        return

    if not matches:
        _emit({"continue": True})
        return

    # Assemble a single additionalContext blob. Each hit gets a header line
    # naming the rule so the model can attribute the warning.
    blocks = []
    for rule_name, reminder in matches:
        blocks.append(f"[{rule_name}]\n{reminder}")

    header = (
        "🛡️ Security guidance (non-blocking): the code you just wrote matches "
        "known risky patterns. Review each warning below and either fix it or "
        "briefly note why it's intentional.\n"
    )

    _emit({
        "continue": True,
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": header + "\n\n" + "\n\n---\n\n".join(blocks),
        },
    })


if __name__ == "__main__":
    main()
