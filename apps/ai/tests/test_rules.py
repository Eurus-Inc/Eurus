"""Rules checked by reading the source: R7 (one writer per table) and the container start command (D-5k)."""

import re

from .conftest import REPO

AI = REPO / "apps/ai"


def test_the_ai_plane_never_creates_or_alters_platform_tables():
    offenders = []
    for f in (AI / "eurus_ai").rglob("*.py"):
        text = f.read_text()
        if re.search(
            r"\b(CREATE|ALTER|DROP)\s+(TABLE|INDEX|SCHEMA)\s+(IF\s+(NOT\s+)?EXISTS\s+)?platform\.", text, re.IGNORECASE
        ):
            offenders.append(str(f))
    assert offenders == [], "platform tables belong to the control chassis (D-5e)"


def test_the_image_starts_without_a_shell_on_python_3_12():
    dockerfile = (AI / "Dockerfile").read_text()
    cmd = [line for line in dockerfile.splitlines() if line.startswith("CMD")]
    assert cmd and "sh" not in cmd[0] and "eurus_ai" in cmd[0]
    assert re.search(r"^FROM python:3\.12-slim@sha256:[0-9a-f]{64}", dockerfile, re.MULTILINE), "pinned by digest"


def test_new_releases_are_held_back_for_a_week():
    assert 'exclude-newer = "7 days"' in (AI / "pyproject.toml").read_text()
