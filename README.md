# Mac Local AI OS by DashX

A private AI workspace that runs on your own Mac. Chat with local models, run a team of
AI agents, automate work with workflows, search your own documents, and watch the
hardware, all from one app in the browser. Nothing leaves the Mac unless you allow it.

Built by [DashX](https://dashxtech.com/?utm_source=github&utm_medium=readme&utm_campaign=mac-local-ai-os) for Apple silicon (developed on a Mac Studio M5 Max with 128 GB).

![Hub: one ask box, the engines and the agents at work](mission-control/docs/images/hub.png)

## Tell your Mac what to do

Say it or type it, and an agent does it in the real apps on your Mac:

> "Open Chrome and find me a new computer on eBay."

The agent opens the app, reads what is in the window, types, clicks and scrolls by itself, step by
step, then tells you what it found. It works with a local AI model, so what is in the
window does not have to go to any cloud AI.

* **By text:** give the job to the **Mac Helper** agent in the app.
* **By voice:** press ⌃⌥Space in any app to open a small floating bar, choose **Agent**, press
  ⌃⌥Space again and speak, and once more to send. Your speech is recognized on the Mac. Short commands such as "scroll down", "new tab"
  or "open Safari" run at once, without a model, in English and Polish.

**You stay in control:**

* **Off by default.** You turn it on in Settings, and only agents you allow can use it.
* **It asks first.** You pick the window, and a card asks for your OK before the agent clicks or types. You can
  allow single steps, or that app until the task ends. Sending, deleting and publishing are always asked separately.
* **Stop at any time** with the Stop button or ⌃⌥Esc.
* **It does not sign in or pay.** On a sign-in or payment page it stops and hands over to you. It can miss
  an unusual page, so read the card before you allow a step.
* **Some apps are off limits:** password managers, System Settings, terminals and code editors.

To set it up, open **Settings > Mac control**, then add **Mac Helper** in **Marketplace > Agents**.
Steps: [User guide](mission-control/docs/USER-GUIDE.md#mac-control). Safety rules:
[Security model](mission-control/docs/SECURITY.md#mac-control).

## Install

You need an Apple silicon Mac with macOS 14 or newer, about 5 GB of free disk space plus room
for models, and an internet connection.

1. **[Download for Mac](https://github.com/dashxtech/mac-local-ai-os/releases/latest/download/Mac-Local-AI-OS.dmg)**
   (small: no AI models inside, you pick one later).
2. Open it and drag **Mac Local AI OS** onto **Applications**.
3. Open **Mac Local AI OS** from Applications.

On the first launch the app sets everything up, with a progress window (about 5 to 15 minutes).
A new Mac asks once to install Apple's Command Line Tools: click **Install**. Python (with uv),
Node.js and the Hugging Face command `hf` go into your own user folder, without Homebrew and
without your password. Then <http://127.0.0.1:8090> opens in your browser. The app keeps running
in the background and starts after every login; its icon simply opens it.

**Prefer Terminal?** This does the same and also works on Intel Macs. Run it again any time to
update or repair:

```sh
curl -fsSL https://raw.githubusercontent.com/dashxtech/mac-local-ai-os/main/install.sh | zsh
```

On the first start a short **setup window** finds the AI engines already on your Mac
(Ollama, LM Studio, oMLX, llama.cpp, vLLM, Splash), suggests a starter model that fits
your memory and downloads it for you, and checks your Claude Code, Codex, Antigravity and Grok Build CLI
sign-ins. You can open it again from **Settings > Run setup again**.

**Splash** is the fastest choice on an M3 or newer with macOS 26.4 or later. Pick the model in the
Splash window:

| Your Mac's memory | Suggested model (Splash) | Uncensored version | Download |
|---|---|---|---|
| 16 GB | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q2_K_XL` | `SC117/Qwen4-35B-A3B-abliterated-UD-GGUF:UD-Q2_K_XL` | 28 GB |
| 24–48 GB | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M` | `SC117/Qwen4-35B-A3B-abliterated-UD-GGUF:UD-Q4_K_M` | 35 GB |
| 64 GB or more | `mlx-community/Qwen4-35B-A3B-8bit` | `spellbreak/Qwen4-35B-A3B-uncensored-MLX-8bit` | 60 GB |

The files are larger than the memory they need: Splash reads parts of the model from the SSD.
Also good: `meta-models/Muse-Glimmer-1.5-30B-GGUF:INT4-Q4_K` for coding and agents (32 GB or more).

**Ollama** works on every Mac, and the setup window downloads the model for you:

| Your Mac's memory | Suggested model (Ollama) | Uncensored version |
|---|---|---|
| 8 GB | `qwen3.5:4b` | `huihui_ai/qwen3.5-abliterated:4B` |
| 16 GB | `qwen3.5:9b` | `huihui_ai/qwen3.5-abliterated:9b` |
| 24 GB | `gemma4:12b` | `huihui_ai/qwen3.5-abliterated:9b` |
| 32 GB | `muse-glimmer-1.5:30b` | `huihui_ai/qwen3.5-abliterated:27b` |
| 36 GB or more | `qwen4:35b-a3b` | `huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M` |

Uncensored versions are made by the community, not by us or the original authors. They refuse less and
have weaker safety filters, so check what they write; you are responsible for how you use them.

## What it does

| Area | Highlights |
|---|---|
| **Hub** | One ask box: simple questions go to chat, real work (code, websites, security, research) goes to the agent team. Live routing map. |
| **Ask AI** | Chat with local models, presets, reasoning levels, attachments, regenerate, edit and branch conversations. Claude Code, Codex, Antigravity and Grok Build CLI if you have installed and signed in to them yourself (see [AI providers and their terms](#ai-providers-and-their-terms)), API keys, or local models only. |
| **AI engines** | Works with Ollama, LM Studio, oMLX, llama.cpp, vLLM, Splash and any OpenAI-compatible server. Download, load, unload and remove Ollama models from the app. Cloud: OpenAI, Anthropic, Gemini, xAI Grok, Groq, OpenRouter, and any command-line AI tool (Grok CLI template included). |
| **Secret masking** | Passwords, keys, tokens, SNMP communities and your own company terms are replaced with placeholders before text goes to a cloud model, and restored in the answer. Per-request switch: default, full (also IPs and host names) or off. |
| **Agents** | 8 built-in agents (Supervisor, Developer, Reviewer, Security, Network, Research, SysAdmin, Writer), 41 more ready-made ones in the Marketplace, plus your own; tools in a macOS sandbox, approvals for risky actions, delegation, MCP servers as tools. |
| **Mac control** | Tell an agent by voice or text what to do in the apps on your Mac: it opens them, types, clicks and scrolls. Off by default, asks before it clicks or types. See [Tell your Mac what to do](#tell-your-mac-what-to-do). |
| **Memory & voice** | Remembers who you are and what you did ("what did we do yesterday?"), on this Mac only. Talk mode with local speech recognition and natural voices. An optional small helper model (Qwen3 4B, about 3 GB) does the background work so your main model only chats. |
| **MCP server** | Claude Code, Codex, Claude Desktop or Cursor can ask your local models, give tasks to your agents and search your knowledge base (Connections > Use from other AI apps, one click to add). |
| **Bot City** | A 3D office on a skyscraper floor where you see every agent working, meeting and walking between rooms. |
| **Chat channels** | Talk to your engines and agents from Telegram, Discord, WhatsApp or iMessage, only from accounts you allow. |
| **Workflows** | Visual workflows with schedules, approvals, conditions, shell/HTTP/LLM steps and notifications (Slack, email). |
| **Knowledge** | Index folders and git repositories; hybrid search (BM25 + local embeddings); answers with sources. |
| **Security** | API Vault in the macOS Keychain, policies (local-only mode, sensitive data detection), audit log, users and roles, HTTPS for other devices on your network. |
| **Infrastructure** | CPU/GPU/memory/temperatures/power history (sensors detected by themselves; power needs a one-time setup), services, logs, alerts, encrypted backups, remote nodes, diagnostics. |
| **Usage & Costs** | Token and cost accounting, budgets, subscriptions, electricity cost of local models, signed marketplace packages. |

## Screenshots

**Bot City**: watch the agents work and meet.

![Bot City, a 3D office with the agents](mission-control/docs/images/bot-city.jpg)

| | |
|---|---|
| **Connections**: local engines and the subscriptions you already have ![Connections](mission-control/docs/images/connections.png) | **Engines**: install them with one click ![Local AI engines](mission-control/docs/images/engines.png) |
| **Hardware**: load, temperatures, power and electricity cost ![Hardware history](mission-control/docs/images/hardware.png) | **Usage & Costs**: tokens, local share, and what the same work would cost through an API ![Usage and costs](mission-control/docs/images/costs.png) |

**What the agents deliver**: [Compare Splash and Ollama](mission-control/docs/examples/compare-splash-and-ollama.md),
a report by the Supervisor, Research and Reviewer agents, with sources and a list of what they could not confirm.

**Marketplace**: apps, agents and skills.

![Marketplace](mission-control/docs/images/marketplace.png)

## Which Macs

| Mac | Support |
|---|---|
| Apple silicon (M1–M5, any model) | Full support. |
| Intel Mac | Not tested. It should run, but local models are slow and MLX engines (oMLX, Splash) do not work. Ollama, API keys and the official cloud CLIs work. |
| Linux, Windows | Not supported (the app uses the macOS Keychain, sandbox and launchd). |

## What is still beta

Chat, agents, knowledge and local models are the most tested parts. The parts below are newer
or tested on few setups, so expect rough edges and please report them:

* chat channels: Discord, WhatsApp and iMessage,
* **Marketplace > Apps**: most of the 56 apps have not been tried one by one.

## AI providers and their terms

Mac Local AI OS never signs you in to any AI provider and never reads or stores their tokens.
It runs the official CLIs (Claude Code, Codex, Antigravity, Grok Build) that you installed and
signed in to yourself, unmodified. You use your own subscription, for yourself, under each
provider's terms and limits:
[Anthropic](https://code.claude.com/docs/en/legal-and-compliance),
[OpenAI](https://openai.com/policies/row-terms-of-use/),
[Google Antigravity](https://antigravity.google/terms),
[xAI](https://x.ai/legal/terms-of-service).

* Do not share one subscription between people. For heavy or 24/7 automation use an API key or a local model.
* Use Antigravity for chats, and another engine for agents, workflows and automations.
* None of these CLIs is available through the **API for other apps**.

Mac Local AI OS is not affiliated with or endorsed by Anthropic, OpenAI, Google or xAI.

You do not need any of them: the app works with local models only (Splash/MLX, Ollama,
LM Studio, any OpenAI-compatible server), and with API keys for OpenAI, Anthropic, Google
Gemini, xAI, Groq or OpenRouter, billed by the provider for what you use. If a provider
changes its rules, switch that agent to another engine; agents can also fall back to a
backup engine by themselves.

## Remote access with DashX Private Access

Use Mac Local AI OS from your laptop or phone anywhere, without opening ports and
without exposing the app to the internet. The recommended way is
[DashX Private Access](https://dashxtech.com/?utm_source=github&utm_medium=readme&utm_campaign=mac-local-ai-os). **One web app for one
user is always free**, during the 30-day trial and later on a free account, with MFA and up to 5 GB of
traffic per month. For more users or apps: Starter plan ($19/month) plus Private Access at $3.99 per user
per month. DashX is optional; Tailscale and LAN-only work too:

1. Create a DashX account and, in the console, open **Admin → Deploy Agent** to get your
   install token. Install the agent on the Mac:
   `curl -fsSL "https://eu.dashxtech.com/dashx-api/agent/install.sh?token=YOUR_INSTALL_TOKEN" | sudo bash`
   (use `us.dashxtech.com` for the US region). It only connects outwards.
2. Open **Secure Access → Private Access → Publish resource**, choose a web app, pick this Mac
   as the connector and enter `http://127.0.0.1:8090`. Turn on MFA. You get an address
   like `https://yourorg-app-laios.access.eu.dashxtech.com`.
3. Optional: publish your AI engine API (for example Splash on `127.0.0.1:8000` or Ollama
   on `127.0.0.1:11434`) as a TCP resource and reach it with DashX Connect.
4. In Mac Local AI OS open **Settings > Network access**, choose **DashX only** or
   **DashX + local network** and save the address. The card shows whether the agent is connected.

The app itself keeps listening only on `127.0.0.1`. A tunnel (DashX, Tailscale) connects to
it from the Mac itself, so once the DashX agent or Tailscale is installed the app asks for a
user name and password on the Mac too (create an admin user on the Security page first).
Scripts and the `laios` command keep working with the admin key. Tailscale Serve (`tailscale serve --bg 8090`) and
LAN-only are available as alternatives on the same card.

**DashX connector on another device.** If you would rather not install the DashX agent on
this Mac, another device in the same network (a small server, another computer) can be the
connector: give the Mac a fixed IP (DHCP reservation),
publish a web app in DashX with scheme `https`, host = the Mac's LAN IP, port `8443` and that
device as the connector, then enter the connector's IP in **Settings > Network access**. Only
that device may mark visits as coming through DashX (`X-Forwarded-*`), visitors still sign
in with a password, and with **DashX only** the Mac accepts network connections just from the connector and from
your paired nodes (which can only report). **DashX + local network** lets other devices in too. The hop
from the connector to the Mac runs over your network, protected by the app's HTTPS.

## The `laios` command

| Command | What it does |
|---|---|
| `laios status` | Is it running, which engines and models are ready, what needs attention. |
| `laios start` / `stop` / `restart` | Control the background service. |
| `laios logs` | Follow the log. |
| `laios open` | Open the app in your browser. |
| `laios update` | Download the newest version and restart. |
| `laios version` | Show the installed version. |

## Verify a release

The Mac app (`Mac-Local-AI-OS.dmg`) is signed with DashX's Apple Developer ID and notarized by
Apple; macOS checks both when you open it. Its SHA-256 is in the release notes. To check it yourself:

```sh
shasum -a 256 Mac-Local-AI-OS.dmg
spctl -a -t open --context context:primary-signature -v Mac-Local-AI-OS.dmg
```

The source archive of every release is packed by GitHub Actions from the tagged commit, with a
`SHA256SUMS` file and a signed build attestation:

```sh
shasum -a 256 -c SHA256SUMS
gh attestation verify mac-local-ai-os-*.tar.gz --repo dashxtech/mac-local-ai-os
```

## Manual install

```sh
git clone https://github.com/dashxtech/mac-local-ai-os.git "Mac Local AI OS"
cd "Mac Local AI OS"
zsh mission-control/scripts/install.sh
zsh mission-control/scripts/run-backend.sh
```

Then open <http://127.0.0.1:8090>. On the Mac itself you are signed in automatically.
To start it by itself after login, open **Settings > Startup** and press **Turn on**.
CPU and GPU power readings need one extra step with `sudo`, see
[Power readings](mission-control/docs/INSTALL.md#5-power-readings-optional).
Full details: [docs/INSTALL.md](mission-control/docs/INSTALL.md).

## Documentation

* [Installation and updates](mission-control/docs/INSTALL.md)
* [User guide](mission-control/docs/USER-GUIDE.md)
* [Architecture](mission-control/docs/ARCHITECTURE.md)
* [Security model](mission-control/docs/SECURITY.md)
* [Troubleshooting](mission-control/docs/TROUBLESHOOTING.md)
* [Changelog](CHANGELOG.md)

## Privacy in one paragraph

All data stays in the install folder (`mission-control/data`) and secrets stay in
`~/.config/local-ai` and the macOS Keychain, never in the repository. Cloud models are
used only when you add them and your policy allows it; secrets are masked before they
leave the Mac and every cloud request is written to the audit log. Claude Code, Codex,
Antigravity CLI and other command-line AI tools run through their official apps with your own
sign-in: Mac Local AI OS never reads their sessions or works around plan limits.

## License

[Functional Source License 1.1 with MIT future licence](LICENSE) (FSL-1.1-MIT). In short:

* **Free to use**, at home and at work. You can read the code, change it and share it, and set it up for
  your clients as a paid service.
* **Not allowed:** offering it, or a changed copy, to others as a commercial product or service that
  competes with Mac Local AI OS.
* **Each version becomes MIT** two years after its release.

The LICENSE file is what counts; this is only a summary. Versions 1.0.0 to 1.0.2 were released under
the MIT licence and stay under it. Models, engines and add-ons you download have their own licences.

Made by [DashX](https://dashxtech.com/?utm_source=github&utm_medium=readme&utm_campaign=mac-local-ai-os).
