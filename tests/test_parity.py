"""TypeScript (edge function) and Python (stats.py) must agree on sample size and days."""
import json
import shutil
import subprocess

import pytest

from uplift import config, stats

TS = config.ROOT / "supabase" / "functions" / "extract-spec" / "samplesize.ts"
CASES = [  # baseline, min_uplift, daily users per variant
    (0.04, 0.25, 866),
    (0.05, 0.20, 895),
    (0.10, 0.10, 1500),
    (0.02, 0.50, 400),
    (0.30, 0.05, 5000),
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_typescript_and_python_agree():
    script = (
        f"import {{ sampleSizePerVariant, daysNeeded }} from {json.dumps(str(TS))};\n"
        f"const cases = {json.dumps(CASES)};\n"
        "console.log(JSON.stringify(cases.map(([b, u, d]) => {"
        " const n = sampleSizePerVariant(b, u); return [n, daysNeeded(n, d)]; })));\n"
    )
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    ts = json.loads(out.stdout)
    py = []
    for b, u, d in CASES:
        n = stats.sample_size_per_variant(b, u)
        py.append([n, stats.days_needed(n, d)])
    assert ts == py
