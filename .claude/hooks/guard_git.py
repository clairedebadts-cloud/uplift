"""PreToolUse hook on Bash.

Blocks (exit 2):
- git add / git commit that names .env (any .env* except .env.example) or data/raw
- git add with -f / --force (would bypass .gitignore)
- git commit while .env or data/raw/ files are staged
- shell commands that print or copy .env contents (cat, head, tail, less, more, grep, sed, awk, cp, source)
"""
import json
import re
import subprocess
import sys

ENV_TOKEN = re.compile(r"(?<![\w.-])\.env(?:\.[\w-]+)?(?![\w/.-])")
RAW_PATH = re.compile(r"data/(raw|work|clean)|(^|[\s/])private/")
READERS = re.compile(r"(?:^|[\s;&|(])(cat|head|tail|less|more|grep|egrep|rg|sed|awk|cp|mv|source|\.|xxd|od|strings|base64|bat)\s")


def secret_env_tokens(cmd: str) -> list[str]:
    return [t for t in ENV_TOKEN.findall(cmd) if t != ".env.example"]


def staged_forbidden() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return []
    bad = []
    for path in out.splitlines():
        name = path.rsplit("/", 1)[-1]
        if path.startswith(("data/raw/", "data/work/", "data/clean/", "private/")) or (name.startswith(".env") and name != ".env.example"):
            bad.append(path)
    return bad


COMMIT_MSG = re.compile(r"""(?:-m|--message)(?:=|\s+)(?:"(?:[^"\\]|\\.)*"|'[^']*'|\S+)""", re.S)


def check(cmd: str) -> str | None:
    # Commit message text is prose, not paths; the staged-files check still guards commits.
    cmd = COMMIT_MSG.sub("-m MSG", cmd)
    segments = re.split(r"&&|\|\||;|\|", cmd)
    for seg in segments:
        s = seg.strip()
        is_git_add = re.search(r"\bgit\s+(?:-C\s+\S+\s+)?add\b", s)
        is_git_commit = re.search(r"\bgit\s+(?:-C\s+\S+\s+)?commit\b", s)
        if is_git_add or is_git_commit:
            if secret_env_tokens(s):
                return "Blocked: git add/commit must never include .env"
            if RAW_PATH.search(s):
                return "Blocked: git add/commit must never include data/raw/"
        if is_git_add and re.search(r"(?:^|\s)(-f|--force)(?:\s|$)", s):
            return "Blocked: git add --force could stage gitignored secrets or raw data"
        if is_git_commit:
            bad = staged_forbidden()
            if bad:
                return f"Blocked: forbidden files are staged: {', '.join(bad)}"
        if READERS.search(" " + s) and secret_env_tokens(s):
            return "Blocked: do not read .env; load it with python-dotenv"
    return None


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    cmd = (payload.get("tool_input") or {}).get("command") or ""
    reason = check(cmd)
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
