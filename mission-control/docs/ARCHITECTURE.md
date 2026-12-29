# Architecture

```
mission-control/
  backend/          FastAPI app (Python 3.13), started by scripts/run-backend.sh -> app.serve
    app/
      services/     AI gateway, router, providers, auth, users, LAN/HTTPS, vault, policies, audit
      providers/    Splash, OpenAI-compatible + Anthropic HTTP, Claude Code / Codex CLI
      agents/       agent store, tool registry + sandbox, runtime (worker pool), Bot City API
      knowledge/    indexing, hybrid search, projects and workspaces
      workflows/    DAG engine, cron scheduler, notifications
      monitoring/   history, energy, alerts, services, logs, backups, nodes
      usage/        ledger, pricing, budgets, subscriptions, currency, marketplace
      system/       version, LaunchAgent, database safety, updates, config export/import, readiness
    tests/          pytest (unit, integration, security)
  frontend/         React 19 + Vite + Tailwind 4 + ECharts + three.js (Bot City)
  collectors/       native collectors (powermetrics, SMC, memory, storage)
  node-agent/       agent for remote nodes
  marketplace/      built-in signed packages
  scripts/          install.sh, run-backend.sh, run-frontend.sh, test-backend.sh
  data/             runtime data (git-ignored)
  VERSION           app version
```

## One process, one address

`app.serve` runs uvicorn on `127.0.0.1:8090`: the API under `/api/v1`, the live feed on
`/ws/telemetry`, and the built UI (`frontend/dist`) at `/`. UI assets have content hashes
and are cached for a year; `index.html` is always revalidated; responses are gzip
compressed (live streams excluded). When access from other devices is on, the same process
also listens with HTTPS on the chosen port (certificate from a private CA in
`~/.config/local-ai/tls`). Changing that setting applies live, without a restart.

Restart in place (after a restore, an update or an import) is done by `app.serve`
re-executing itself; `Ctrl+C` always stops within a few seconds.

## Data

| File (data/) | Content |
|---|---|
| conversations.sqlite3 | Ask AI chats and messages |
| agents.sqlite3 | agents, tasks, steps, approvals, messages |
| workflows.sqlite3 | workflows, versions, runs, notifications |
| knowledge.sqlite3 | documents, chunks, FTS5 index, vectors |
| telemetry.sqlite3 | hardware history and roll-ups |
| usage.sqlite3 | usage ledger |
| *.json | settings of each module |
| audit.jsonl | audit log |

Each store creates and upgrades its own tables when it opens. At the first start of a new
version `app.system.database` copies every database to `data/upgrade-backups/` first.
Secrets are never in `data/`: keys are in the Keychain (`security` CLI), the admin key and
certificates in `~/.config/local-ai`.

## Requests

1. **LanGuard** (ASGI middleware): requests from other devices need LAN mode, HTTPS, a
   known host name and a signed-in user.
2. **authorize**: on the Mac itself the browser gets an HttpOnly, SameSite=Strict session
   cookie automatically; Host and Origin must be the app's own. Roles (admin, operator,
   viewer) limit what users may change.
3. **Policies** decide whether a prompt may go to a cloud provider (local-only mode,
   sensitive data detection), and every cloud request is audited.

## Background service

`app.system.launchagent` writes `~/Library/LaunchAgents/com.dashx.mac-local-ai-os.plist`
(RunAtLoad, KeepAlive on crash) running `scripts/run-backend.sh` with
`LOCAL_AI_SERVICE=1`. The script waits for port 8090 to be free, so a copy started in
Terminal can hand over without a gap.
