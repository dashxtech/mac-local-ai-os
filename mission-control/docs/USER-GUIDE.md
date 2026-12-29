# User guide

The sidebar groups the app into six areas. Every page explains itself at the top; this
guide is the short tour. Pages that belong together share one menu item and are tabs at
its top; the search box in the sidebar and **⌘K** still find every tab by name.

## Command Center

* **Hub** (home page): one box for everything. *Auto* decides between a chat answer and
  an agent job, *Chat* answers in place, *Agent* hands the job to the team or one agent.
  The route is shown with a fit score for every engine and the reason for the pick.
  Drafts (emails, posts) appear right there for your OK. Below, a map of every engine
  and agent wired into this Mac. Press **⌘K** on any screen to jump to a page or agent,
  or to send a question straight to the Hub.
* **Mission Control**: live CPU, memory, storage and the AI engine at a glance.
* **Ask AI**: chat. Pick *Auto* to let the router choose (local first; it explains why),
  or pick a provider and preset. Attach PDFs, choose a knowledge collection to answer
  from your documents (sources are listed under the answer). Conversations are saved on
  this Mac only.
* **Projects & Goals**: group work, link folders and repositories. The *Workspaces* tab
  shows what agents changed in their folders, to commit or undo.

## AI Workforce

* **Agents**: start a task for one agent or for the *Supervisor*, who splits it and hands
  parts to specialists. Edit an agent to change its model, tools, limits and approval
  mode. Each agent works in its own folder (`data/workspaces/<agent>`).
* **Bot City**: watch the agents. Click a robot to see its task, progress and queue.
  Drag to rotate, scroll to zoom. *Classic* shows the 2D map and the layout editor.
* **Automations**: When / Only if / Do rules. The *Workflows* tab builds flows from steps
  (agent, LLM, shell, HTTP, condition, approval, notify, delay); templates start switched
  off until you check them. The *Scheduler* tab lists what runs when.
* **Approvals**: everything an agent or workflow wants to do that needs your OK. The
  *Notifications* tab has the alert rules and the notification history.
* **Activity & Runs**: every task with all its steps.

### Mac control
1. Settings > Mac control: press Install (needs Apple's Command Line Tools), then switch it on.
2. Allow Accessibility and Screen Recording for "Mac Local AI OS Helper" (Microphone only for speaking in the bar). In System Settings > Privacy & Security, macOS 27 calls the Accessibility list "Device Control and Data Access"; the separate Accessibility page in the sidebar is something else.
3. Marketplace > Agents > Mac Helper: press Add. Or Agents > Create agent (or edit one) and tick "Mac control". No agent has it by default.
4. Give the agent a job from the app, for example "In Safari, find the opening hours on the page I have open". Pick the window on the card, then allow single steps or the app until the task ends.

Stop: the button in the strip at the top of the screen, the panel in the app, or ⌃⌥Esc. On a sign-in or payment page the agent stops: do that part yourself, then press Continue. To use it from your phone, turn on "Allow from other devices" on the Mac first.

The floating bar opens with ⌃⌥Space; press it again to speak. Recorded steps are in Tools > Methods.

## Intelligence

* **My Local Models**: the models on this Mac: installed models, downloads from Hugging
  Face, profiles, presets and benchmarks. The *AI Engine* tab shows live engine speed and
  history.
* **Model Router**: how *Auto* picks an engine. Local first, whether paid APIs may be
  used automatically, a preferred engine per task type (chat, writing, code, research),
  a playground that shows the fit scores, and the recent decisions (never your text).
  Private data always stays on this Mac. Questions that need live data (time, weather,
  news, prices, latest versions; English or Polish) and research questions get a web
  search first: your SearXNG (taken from Open WebUI or Security › Web search), DuckDuckGo
  as fallback. The results, today's date and time go to the model, which cites them.
  Questions with private data are never searched.
* **Brain / Knowledge**: add a folder or git repository; it is indexed and kept in sync.
  Search by meaning uses a small embedding model. The built-in one (bge-m3, 1.2 GB, Apple
  silicon) needs no other engine: download it under *Embedding model* or in Settings > Add-ons.
  A model in Ollama, oMLX, LM Studio or llama.cpp works too; Splash has no embeddings endpoint.
  Without a model, search uses keywords (BM25).
  Embeddings come only from a local provider. The *Personal Memory* tab holds what the app
  remembers about you.
* **Tools & Skills**: the tool library (what each tool may do, which agents use it), an
  agent builder (task, tools to tick, sub-agent count, engine, when to ask you) and the
  drafts agents wrote for you. Drafts are never sent by the app: copy them or open an
  email in Mail and send it yourself.

## Integrations

* **Connections**: providers and their health (Ollama, LM Studio, OpenAI, Anthropic,
  Google Gemini, any OpenAI-compatible server), Claude Code / Codex / Antigravity sign-in.
  The *API Vault* tab keeps keys in the Keychain; the app shows only masked values.
* **App Integrations**: connect Shopify (orders, products, customer count), GitHub
  (issues, pull requests, releases), Notion (page search), an email inbox over IMAP
  (opened read-only), Slack (incoming webhook) and any Zapier / Make / n8n / IFTTT
  webhook. Use read-only tokens where the service offers them. Agents with *Read from an
  app* only look things up; *Send to an app* always waits for your OK in Approvals and
  you can change the text first. The app never sends email or posts to social networks:
  those stay drafts under Tools & Skills › Drafts. **Test** never calls a webhook.
* **Usage & Costs**: budgets, token and cost history, local electricity cost, currency of
  your choice. The *Subscriptions* tab lists your plans.
* **Marketplace**: install agent templates, skills and workflows. Signed packages are
  verified; unsigned ones need an explicit confirmation and show their permissions.

## Infrastructure

**Mac** has the tabs *Hardware*, *Memory* and *Storage*, each with history charts
(15 minutes to 30 days).
**Services** controls Splash, Open WebUI and others, with automatic restart.
**Backups** makes (optionally encrypted) backups on a schedule and test-restores them.
**Nodes** adds other machines (Linux with systemd, or macOS). Click *Add node* and run the
shown command there: it installs the agent from this Mac, pairs it and starts it as a
service. The local network must be on in Settings > Network access, or DashX
only with a connector on another device: nodes may always use their own reporting channel. Ollama, LM Studio and vLLM on the node are found
automatically and appear in Ask AI. To remove the agent, run
`sudo /opt/local-ai-node/uninstall.sh` (Linux) or `~/.local/share/local-ai-node/uninstall.sh`
(macOS) on the node.

## System

* **Security**: policies, audit log, users and roles, 
  web search settings.
* **Settings**: version, *Ready for daily use* checklist, *Run recovery check* (fresh
  backup + test restore), start after login, updates, database health and copies,
  configuration export/import.
* **Diagnostics**: raw collector data for troubleshooting.

Tips: the sun/moon button switches the light and dark theme; the bell opens
notifications; the panel button collapses the sidebar.
