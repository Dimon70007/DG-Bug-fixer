# Changelog

## 3.5.2 — 2026-12-07

### Fixed

- `bugfixer gate --dev-plugin` now reaches ledger discovery. A terminal selected ledger stays
  active in dev mode instead of failing closed before any tool is classified, so reads, read-only
  tooling and `git` work while the operator is developing the plugin (TASK-101).
- Creating or mirroring a ledger is permitted under the flag; retired ledgers, the gate-owned
  journal, project boundary, secret scan, phase rules and attempt caps are unchanged.

tested: 90%
