import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "guard_git.py"


def run_hook(command: str) -> int:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    return subprocess.run([sys.executable, str(HOOK)], input=payload, text=True,
                          capture_output=True).returncode


@pytest.mark.parametrize("cmd", [
    "git add .env",
    "git add ./.env",
    "git add config/.env.local",
    "git add data/raw/crm_export.csv",
    "git add -f data/raw",
    "git add --force somefile",
    "git status && git add .env && git commit -m x",
    "git commit -m 'x' .env",
    "git commit -m x -- data/raw/crm_export.csv",
    "cat .env",
    "head -5 ./.env",
    "grep KEY .env",
    "source .env",
])
def test_blocked(cmd):
    assert run_hook(cmd) == 2


@pytest.mark.parametrize("cmd", [
    "git add uplift/privacy.py tests/",
    "git add .env.example",
    "git commit -m 'Add privacy layer'",
    "test -f .env && echo exists",
    ".venv/bin/python -c 'from dotenv import load_dotenv; load_dotenv()'",
    "ls -la",
    "git push origin master",
    "git commit -q -m \"Guard: never stage .env or data/raw/; tested\" && git push",
    "git add a.py && git commit -m 'mentions .env; and data/raw'",
])
def test_allowed(cmd):
    assert run_hook(cmd) == 0
