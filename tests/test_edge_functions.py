"""Runs the offline edge-function tests in tests/edge/ with Node (TypeScript types stripped).
Skipped when Node 23.6+ is not installed."""
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
EDGE = Path(__file__).parent / "edge"


def _node_major() -> int:
    out = subprocess.run([NODE, "--version"], capture_output=True, text=True).stdout
    return int(out.strip().lstrip("v").split(".")[0])


@pytest.mark.skipif(not NODE or _node_major() < 23, reason="needs Node 23.6+ for TypeScript type stripping")
@pytest.mark.parametrize("test_file", sorted(p.name for p in EDGE.glob("*.test.mjs")))
def test_edge_function(test_file):
    r = subprocess.run([NODE, "--test", str(EDGE / test_file)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
