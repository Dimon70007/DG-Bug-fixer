# Changelog

## 3.5.3 — 2026-12-09

### Fixed

- Ambiguous or otherwise unreadable ledger (`LedgerNotFoundError`, including tied
  `tasks/TASK-*.md` mtimes) no longer fail-closes every tool call. Read-only tools and
  retrieval MCP (`MCP:list_collections`, `MCP:search_code`, …) are allowed; filesystem
  writes and remote-mutating MCP (`index_*`, `clear_*`, `add_documents`, …) stay denied
  with the ledger message (TASK-102.3).
- Name-only payloads that announce a read verb (e.g. `list_collections` via a proxy) are
  classified as reads instead of unknown.

tested: 100%

## 3.5.2 — 2026-12-07

### Fixed

- `bugfixer gate --dev-plugin` now reaches ledger discovery. A terminal selected ledger stays
  active in dev mode instead of failing closed before any tool is classified, so reads, read-only
  tooling and `git` work while the operator is developing the plugin (TASK-101).
- Creating or mirroring a ledger is permitted under the flag; retired ledgers, the gate-owned
  journal, project boundary, secret scan, phase rules and attempt caps are unchanged.

tested: 90%
