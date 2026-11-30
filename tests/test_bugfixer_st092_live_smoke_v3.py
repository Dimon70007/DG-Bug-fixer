"""TASK-092 ST-6: live smoke probe exits 0 and writes the cost log."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
PROBE = PLUGIN / "probes" / "st092_live_smoke_mirror.py"
COST_LOG = PLUGIN / "logs" / "st092-live-smoke-cost.json"


def test_st092_live_smoke_probe_writes_cost_log() -> None:
    """Run the smoke probe; assert exit 0 and cost JSON artifact."""
    env = {
        **os.environ,
        "PYTHONPATH": f"{PLUGIN / 'lib'}:{PLUGIN / 'hooks'}",
    }
    completed = subprocess.run(
        [sys.executable, str(PROBE)],
        cwd=str(PLUGIN),
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert COST_LOG.is_file(), COST_LOG
    payload = json.loads(COST_LOG.read_text(encoding="utf-8"))
    assert "calls_recorded" in payload
    assert payload.get("phase") == 2
