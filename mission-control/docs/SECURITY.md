# Security model

## Principles

* **Local first.** Models, data, indexes and logs stay on this Mac. Cloud providers are
  used only when you add them and your policy allows it.
* **No secrets in the project folder.** API keys live in the macOS Keychain; the admin key,
  certificates and model profiles live in `~/.config/local-ai` (mode 700). The repository
  and backups never contain them (encrypted backups may include them if you choose).
* **Official sign-in only.** Claude Code and Codex run through their official CLIs with
  your own login. Mac Local AI OS never reads app sessions or tokens and never works
  around plan limits. API key variables are removed from the CLI environment.
* **Least privilege for agents.** Shell and Python tools run under `sandbox-exec` with
  write access only to the agent's workspace and temp folder and no network unless the
  agent allows it. Risky actions wait for approval.

## Access

| From | How |
|---|---|
| This Mac (127.0.0.1) | automatic session cookie (HttpOnly, SameSite=Strict); Host and Origin checked |
| Other devices | only when switched on; HTTPS only; known host names; password sign-in; roles |

Every API route requires sign-in except: health/info, the sign-in routes, the private
CA certificate and the node agent script (both needed by devices before they can sign in).
This is enforced by an automated test (`tests/test_system.py`). Sign-in attempts are rate
limited (5 failures per 5 minutes per address). Passwords are stored as PBKDF2 hashes.

Changing the background service, installing updates and restarting are allowed only for
an admin on the Mac itself.

## Mac control
- Off by default, and only for agents that got the tool. A separate helper app holds the macOS permissions; Python does not. The helper talks to the backend over a socket only your user can open, with a key that sandboxed agent commands cannot read.
- The rules live in the backend (`app/maccontrol/guard.py`), not in a prompt. One window at a time, a fresh check before every step, a new look after every OK. The card text comes from the window, not from the model.
- Recognising sign-in and payment pages uses addresses, field names and button labels. It can miss an unusual page, so read the card before you allow a step, and prefer single steps on sites with your accounts.
- Text of the window goes to the engine of the agent (with secret masking for cloud engines). Pictures stay on this Mac unless you allow cloud models to see them.
- Tasks from chat channels, automations and workflows cannot use it. Other devices only after you switch it on at the Mac.

## Data sent outside

* Cloud chats: only with a policy that allows it; sensitive content (keys, passwords,
  private keys) is detected and blocked unless you override it; each request is audited.
* Web search: your SearXNG instance first, DuckDuckGo as fallback.
* CVE lookups: vendor PSIRT and NVD APIs.
* Updates: `git fetch` from the repository the app was installed from.
* Node and service health checks call only local or LAN addresses.
* The node install command pins the public key of this Mac's certificate, so the first
  download cannot be swapped on the way; after that the agent trusts only the app's own
  CA. Its code works once, for 2 hours. On Linux the agent runs as its own user
  without rights to change the system.

## Packages

Marketplace packages carry SHA-256 hashes and ed25519 signatures. Unknown or unsigned
packages need an explicit confirmation and show the permissions they request first.

## Reporting a problem

Please open a private security advisory on the repository rather than a public issue.
