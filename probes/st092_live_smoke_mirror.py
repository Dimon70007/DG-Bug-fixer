#!/usr/bin/env python3
"""TASK-092 ST-6: live smoke — monolithic user task → mirror → advance → brief-report → cost.

Writes ``logs/st092-live-smoke-cost.json`` under the plugin root. Exit 0 on success.

    python3 probes/st092_live_smoke_mirror.py
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "hooks"))

from bugfixer import mirror  # noqa: E402


def _load_gate():
    """Load the gate module from hooks/."""
    path = ROOT / "hooks" / "bugfixer_gate.py"
    spec = importlib.util.spec_from_file_location("bugfixer_gate_st092_smoke", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_state():
    """Load bugfixer_gate_state for advance."""
    path = ROOT / "hooks" / "bugfixer_gate_state.py"
    spec = importlib.util.spec_from_file_location("bugfixer_gate_state_st092_smoke", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    """Run the smoke sequence in a temp project."""
    gate = _load_gate()
    state = _load_state()
    with tempfile.TemporaryDirectory(prefix="st092-smoke-") as tmp:
        root = Path(tmp)
        (root / "bug-fixer.project.md").write_text(
            "Test paths: tests/\nTask/bug file: TASK-*.md\nPhase gate: on\n",
            encoding="utf-8",
        )
        rows = "\n".join(
            f"| ST-{i} | Subtask {i} | [`ST-{i}.md`](missing/ST-{i}.md) | ⬜ open |"
            for i in range(1, 3)
        )
        user = root / "TASK-092-smoke.md"
        user.write_text(
            "STATUS: RUNNING\n\n"
            "# TASK-092 smoke\n\n"
            "## Task\n\n"
            "monolithic smoke ledger\n\n"
            "## Subtasks\n\n"
            "| # | Subtask | File | Status |\n"
            "|---|---|---|---|\n"
            f"{rows}\n",
            encoding="utf-8",
        )
        result = mirror.build_mirror(user, project=root)
        assert result.main.is_file()
        # Satisfy REPRODUCED guard (phase-1 markers on the mirror ledger).
        result.main.write_text(
            result.main.read_text(encoding="utf-8")
            + "\n## Clarifications\n"
            + "Q: Scope?\nA: smoke only\n"
            + "Q: Env?\nA: temp project\n"
            + "Q: Success?\nA: mirror advance brief-report\n"
            + "\n## Phase 1 results\n"
            + "FAILING TEST: pytest tests/test_smoke.py — AssertionError: expected red\n"
            + "BASELINE: full suite green before the change\n",
            encoding="utf-8",
        )
        found = gate.discover_ledger(root)
        assert found == result.main.resolve(), f"discovery={found} mirror={result.main}"

        # Refuse user-file write while mirrored.
        deny = gate.decide(
            ledger=result.main,
            tool="write",
            args={"path": str(user), "content": user.read_text(encoding="utf-8") + "\nx\n"},
        )
        assert not deny.allow and deny.verdict_of == "mirrored-user-file"

        advanced, refusal = state.advance(
            result.main,
            2,
            edge="REPRODUCED",
            evidence="RED + BASELINE + clarified for smoke",
        )
        assert refusal is None, refusal
        assert advanced is not None

        # Hash check path: unchanged → OK; then brief-report refreshes hash.
        assert mirror.check_mirror(user, project=root) == mirror.EXIT_OK
        mirror.append_brief_report(
            user,
            subtask="ST-1",
            verdict="SMOKE — mirror path ok",
            full_report_path=result.subtasks[0],
            project=root,
        )
        assert mirror.check_mirror(user, project=root) == mirror.EXIT_OK

        # Cost counters (measure-only).
        events = __import__("bugfixer_journal", fromlist=["read_events"]).read_events(
            result.main
        )
        denies = [row for row in events if row.get("event") == "deny"]
        by_rule: dict[str, int] = {}
        for row in denies:
            key = str(row.get("verdict_of") or "unknown")
            by_rule[key] = by_rule.get(key, 0) + 1
        report = {
            "calls_recorded": len(events),
            "denies": len(denies),
            "denies_by_rule": by_rule,
            "advances": sum(1 for row in events if row.get("event") == "advance"),
            "phase": state.load(result.main).get("phase"),
            "note": "st092 live smoke — counters only",
            "mirror_main": str(result.main),
        }
        out = ROOT / "logs" / "st092-live-smoke-cost.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "cost_log": str(out), **report}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
