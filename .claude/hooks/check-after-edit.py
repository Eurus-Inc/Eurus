#!/usr/bin/env python3
"""PostToolUse hook for Edit/Write. Re-runs the module-boundary check when code changes,
so a deep import or a provider SDK outside the gateway is caught immediately."""
import json
import subprocess
import sys

try:
    path = json.load(sys.stdin).get("tool_input", {}).get("file_path", "")
except Exception:
    sys.exit(0)

if not any(part in path for part in ("/apps/", "/tools/")) or not path.endswith((".ts", ".tsx", ".py", ".mjs", ".js")):
    sys.exit(0)

result = subprocess.run(["node", "tools/check-boundaries.mjs"], capture_output=True, text=True)
if result.returncode != 0:
    print(result.stderr or result.stdout, file=sys.stderr)
    sys.exit(2)
