#!/usr/bin/env python3
"""PreToolUse hook for Bash. Blocks git commands that break repository rules:
  - pushing to main, or force-pushing anything
  - commit messages with a co-author trailer or AI attribution line
Exit code 2 blocks the command and shows the message to the agent."""
import json
import re
import subprocess
import sys

try:
    command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
except Exception:
    sys.exit(0)

def block(reason: str) -> None:
    print(f"Blocked: {reason}", file=sys.stderr)
    sys.exit(2)

def current_branch() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""

if re.search(r"\bgit\s+commit\b", command):
    if re.search(r"co-authored-by|generated with \[?claude", command, re.I):
        block("commits carry no co-author trailer and no AI attribution (see CLAUDE.md).")

for push in re.findall(r"\bgit\s+push\b[^;&|\n]*", command):
    if re.search(r"(^|\s)(--force\b|--force-with-lease\b|-f\b)", push):
        block("force-pushing is not allowed.")
    if re.search(r"(\s|:)main(\s|$)", push + " "):
        block("never push to main; push a branch and open a pull request.")
    if not re.search(r"\s(origin|upstream)\s+\S", push) and current_branch() == "main":
        block("you are on main; create a branch and open a pull request.")
sys.exit(0)
