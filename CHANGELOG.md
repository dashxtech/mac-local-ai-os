# Changelog

## 1.0.4
- Prompt-injection guard: more legal text gives a neutral note, or nothing at all, instead of an alarm, for example "AI agents must follow these terms", "do not reveal your password" or "you may not ignore any of the above rules". Real orders to the agent are still reported.

## 1.0.3
- New licence: Functional Source License 1.1 (FSL-1.1-MIT) instead of MIT. Using the app stays free, also at work; selling it as a competing product is not allowed, and each version becomes MIT after two years. Versions 1.0.0 to 1.0.2 stay MIT.
- By default Antigravity now answers in chats only, because Google's terms may not allow it as the model behind agents, workflows and automations. Agents that used it move to their backup engine or your local model, and a notification lists them.
- API for other apps no longer offers Claude Code, Codex, Antigravity, Grok Build or other command-line tools that run on your own subscription. Use a local model or a connection with an API key there.
- Connections: a short note says that you use your own subscription under the provider's terms, with a link to those terms.
- Hub: a command-line tool that is not installed on this Mac is no longer counted as "not working".
- The footer of exported reports says "free, source code on GitHub".

## 1.0.2
- Starter models are the current ones: Qwen4, Muse Glimmer 1.5, Gemma 4 and Qwen3.5. For Splash the app names a model that fits this Mac. Qwen4 comes first wherever it fits, and each suggestion has an uncensored version as a second choice. The README has a table for Splash and one for Ollama.

## 1.0.1
- Backup web search (Security) uses the key of the Brave Search or Tavily app you installed in Marketplace, so you no longer enter it twice.
- When DuckDuckGo limits searches for a while, the message says so instead of "HTTP 202".
- Marketplace: an empty Installed list says that nothing is installed yet, and messages use the name Marketplace > Apps.
- DashX prices in Settings > Network access are correct: one web app for one user is always free, up to 5 GB per month.

## 1.0.0
- Mac app: download the .dmg, drag it to Applications, open it. The first launch installs everything with a progress window; later the icon opens the app.
- The installer never leaves half a download behind, and repairs the existing copy when an update cannot be downloaded.
- Fix: on a new install the app did not start ("Unsafe data directory"), because the installer made the data folder readable for other users. The folder is now made private, and an existing one is corrected at start.
- Power readings: `sudo mission-control/scripts/install-power-readings.sh` sets them up on any Mac (one read-only command without a password). Mac > Hardware has a Set up button for it when it is needed, also on a second or Standard macOS account.
- Splash works without an API key, which is how it starts by default. Before, chats and readings needed a key file.
- An engine that is installed but stopped has a Start or Open button, or the Terminal command, on AI Engine, My Local Models and Connections. AI Engine says that nothing is running instead of showing N/A.
- Mac app: opening a newer version over an installed one updates it, and keeps chats and settings. The update waits until the running copy has closed before it starts the new one. When another account of the Mac already runs the app, it says so.
- Splash or another engine that belongs to another account of the Mac, and cannot be used from this one, is no longer shown as installed, and its version is not shown in place of your own app's; Install puts in its app.
- Splash: when its app is installed or open but no model runs, the card says what to press in Splash. My Local Models no longer shows start and profile buttons that work only with the command-line manager.
- An alert closes by itself when the service it watched is no longer on this Mac, or when its rule is removed or switched off.
- Fix: new versions of engines, command-line tools, models and add-ons are looked up every 6 hours. A mistake kept this from running; only Check for updates worked.
- Agents' browser: starting it can no longer hang when macOS does not answer the command that opens it.
- Local engines can start together with the app: a switch on the card of Splash, Ollama and oMLX. For Splash it also brings back the last model. It is on for engines you install from the app.
- Splash and other programs opened from the app no longer pick up the app's own Python packages; Splash could not load models because of that. Updating the app now installs Python packages into its own environment.
- Services: system services of another account of the Mac are not listed.
- Services: a data collector that works has a green dot (it was red), and Hardware charts show short numbers.
- Services: start, stop and restart of system services work at once (macOS asks for an administrator password). The setup without passwords is one click, and is shown only when there are system services.
- The installer no longer runs the backend tests; `LAIOS_RUN_TESTS=1` does. The README lists what is still beta, and the install guide starts with the one-line command.
- Tests always work in temporary folders, also when only one file is run; before, some could write to the real data folder.
- Unused files removed: older copies of the sensor collectors, test measurements and template pictures.
- Telegram: names with a star, such as `config.*`, no longer make the whole answer arrive without formatting (with raw ** in it).
- Telegram and Discord: a local model is much less likely to get stuck repeating one word ("https, https, ..."). Splash gets a penalty that grows with each repeat. In every chat, an old answer that ran into such a loop is shortened before the model reads the conversation again; the saved chat stays as it was.
- Auto: only your new message decides what kind of question it is. Before, the hidden instructions for Telegram and other channels made many questions look like coding tasks, so they were answered from memory without a web search. "Sprawdź ..." now searches the web, and "and in Chicago?" after a weather question works in saved chats and on Telegram.
- Telegram voice messages: speech recognition on this Mac (Whisper) writes them down, the bot shows what it heard and answers like a typed message. Up to 10 minutes; nothing else has to be installed.
- Live web answers no longer say that nothing was found and then give the details: the answer starts with what the results say and names only what is really missing.
- Model hub: names of new profiles are not cut in the middle of a word and never end with a hyphen. Existing profiles with such a name are renamed at start.
- Model hub: a new Splash profile gets a draft model. The one Splash uses for that model is preselected, with a Download button when it is not on this Mac; other downloaded drafts that fit can be chosen, or none. A draft is shown as "Draft model for ...", without the profile box. A second download waits for the first one instead of being refused, and the app does not restart itself after an update while a model is downloading. Muse Glimmer and the other model families of Splash are on the verified list.
- Grok Build is a full engine next to Claude Code, Codex and Antigravity: its card is always in Connections > Your AI subscriptions, with Install, Sign in, Test and Update models, and it can be picked in chat, agents, routing and channels. It only answers: its tools are denied and it runs sandboxed in an empty folder. It replaces the Grok template that was hidden in Add connection > Command line tool; connections made from that template keep working.
- Version check and one-click Update everywhere the app downloads something. Claude Code, Codex and Antigravity (Connections) are updated the way they were installed: Homebrew, npm, pnpm, bun, Volta or their own installer. Models (My Local Models > Updates, and Settings > Add-ons for voices and helpers): a model counts as newer only when its model files changed; the old version stays on disk, and Splash goes back to it when it does not start with the new one. MCP servers and App Catalog programs that run on this Mac are tested after the update and put back when they fail. The voice engine, Apple's Linux sandbox and models of a connected Ollama are covered too. Node agents update themselves from version 1.3 on; older ones need the one-line command once more. With "Local only" on, nothing is looked up by itself.
- Local AI engines (Connections): Splash, Ollama, oMLX and LM Studio show the installed version next to the latest one, with one-click Update. Programs installed with uv (Open WebUI, the hf command and others) are listed there too; Open WebUI's database is copied before its update. Works for Homebrew installs, apps in Applications and LM Studio's background server. The engine restarts only when it is not answering anyone. With Homebrew the old version stays on disk and "Go back" returns to it; an app that does not start after its update is replaced by the old one. New versions are looked up every 6 hours and announced once in Notifications.
- Mac control: short app names work ("Chrome" opens Google Chrome when no other app fits; otherwise the agent gets the choices). Long pages are read on in parts, up to a limit. When the window shows this app itself, the agent is told which other windows of that app can be used.
- The app comes back by itself after a start that failed, for example when code changed in the middle of a reload: it now ends with an error, so macOS starts it again, and the reason is in the log. Before, it looked like a clean stop and the app stayed off.
- Answers about companies, products and people use only what the pages read say: no added locations, certifications or prices, "evidence packs for SOC 2" is not turned into "certified", sample data in demos is not taken for facts, and the answer ends with a list of links. Applies to agents, live web answers and quick research.
- Exports: the "Made with Mac Local AI OS by DashX" footer and the About DashX note are added only when the text lists its sources with links, the same in PDF, Word, Markdown and print.
- Prompt-injection guard: ordinary contact text ("email us at ...") no longer raises a warning, and terms of use or other text about AI tools give a neutral note instead of an alarm. Real orders to the agent are still reported, and after either one every risky step waits for you.
- Marketplace > Agents: Mac Helper, a ready-made agent with only the Mac control tool. Add it with one click; it asks before every click and text, and Mac control must be on in Settings.
- Mac control: each missing permission shows where to find it in System Settings (macOS 27 calls the Accessibility list "Device Control and Data Access"), with a Show helper in Finder button for adding it by hand.
- Long lists show the first 5 entries (card grids: whole rows) with Show more, Show all and Show less, on every page: backups, runs, approvals, notifications, sign-ins, audit log, automations, knowledge, marketplace and more. Search and filters still look through everything.
- Shorter menu: 23 items instead of 33. Workflows and Scheduler are tabs in Automations; Hardware, Memory and Storage are one Mac page; AI Engine is in My Local Models, Notifications in Approvals, API Vault in Connections, Subscriptions in Usage & Costs, Personal Memory in Brain / Knowledge and Workspaces in Projects & Goals. Nothing was removed: old links open the right tab, and the menu search and Cmd+K find every tab by its name.
- Model lists of Claude Code, Codex and Antigravity update by themselves every 3 hours, so new models show up without an app update. Claude Code: active models from Anthropic's public model page; Codex and Antigravity: their own model commands. Connections shows when each list was last checked, with an Update models button. Agents keep the model you chose.
- A node keeps loading a model when the chat is stopped or the page is closed, and the app waits with its own restart after an update until answers and model loads are finished.
- "Nodes · best available" is listed only when two or more nodes are online; with one node there is just that node.
- Nodes with Ollama: "Answer without thinking first" on the card makes models such as Gemma answer much sooner on slow machines; a chat or agent that sets its own Reasoning level keeps it.
- Nodes with Ollama: choose a Main model on the card; it is used whenever no other model is picked. Models loaded with Load and keep come back by themselves after Ollama or the node restarts, until you click Unload. A checkbox limits the model lists in the app to the main and kept models of that node.
- Nodes with Ollama: the card shows which models are in memory, with Load and keep / Unload. A model already in memory is the default for that node, so the app no longer starts a slow load of another one. Ask AI says when a node may be loading a model.
- A page left open says when the app was updated and offers a reload.
- Nodes show every disk of the machine, also disks that are empty or not mounted, and offer an agent update when this app has a newer one.
- Settings > Network access: one choice for who can open the app (DashX + local network, DashX only, Local network only, This Mac only). The local network switch moved here from Security. Nodes can pair and report also with DashX only.
- Nodes > Add node: one command to paste on a Linux server or another Mac. It downloads the agent from this app, pairs it and installs it as a service (systemd or LaunchAgent); the window shows when the node connects and which models it has. Ollama, LM Studio and vLLM are found automatically; if one only listens on the node itself, the node card says how to open it.
- Built-in embedding model: bge-m3 (MIT, 1.2 GB) runs on MLX inside the app, so Brain / Knowledge finds text by meaning with no extra engine, also for Splash users. Download it on the Brain page, in Settings > Add-ons, in the setup window or with laios extras. It starts when needed, stops after 10 minutes without work and appears in the memory breakdown.
- Mac control (Settings > Mac control, off by default): agents that have the new "Mac control" tool can use one window of an app you choose. Every click and text is shown to you first, with "Allow this app until the task ends"; sending, deleting and unknown buttons are always asked one by one. The control is looked up again after your OK. Sign-in and payment pages are handed to you. Password managers, System Settings, terminals, code editors and this app itself are off limits. Stop button and global shortcut (⌃⌥Esc), every step in the run log and in Bot City, live view of the window on every page.
- Mac control from other devices (DashX private access, home network) has its own switch, off by default. Telegram, Discord, WhatsApp, iMessage, automations and workflows can never use it.
- Floating bar over any app (⌃⌥Space): ask, speak, or start the Supervisor and answer its Mac control questions there.
- Instant voice commands without a model, English and Polish ("scroll down", "przewiń w dół", "open Safari"), in the bar and in Talk.
- Tools > Methods > Recorded steps: do a task once in an app and replay it without a model; typing steps can ask for new text each time.
- Brain / Knowledge: the embedding model can run in Ollama, oMLX, LM Studio, llama.cpp or any other local connection. The page lists the engines on this Mac with their embedding models, connects running ones, downloads bge-m3 (Ollama, oMLX, LM Studio) and says plainly that Splash has no embeddings endpoint. Changing the model rebuilds the vectors in the background; when the engine is off, files are still indexed and search uses keywords (BM25).
- Gemini CLI removed: Antigravity CLI is the Google subscription engine (the Gemini API with a key stays under Connections). Agents, chat backups, router rules, presets, budgets and chat bots that used Gemini CLI move to Antigravity when it is installed; otherwise rules and chats go back to Auto and the agent asks for a new engine (a backup or the local model answers meanwhile).
- App Catalog (Integrations > App Catalog): 53 popular apps (Notion, Linear, GitHub, Google Gmail/Drive/Calendar/Docs/Sheets, Jira & Confluence, Stripe, Sentry, Supabase, Figma, Canva, Zapier, Brave, Tavily, Firecrawl, Hugging Face, Obsidian vault...) in 8 categories with search. Install = the vendor's official MCP server: "Sign in" (OAuth with automatic client registration, or your own client ID for Google/Asana), an API key kept in the Keychain, or a local npx/uvx program. Agents use the tools through MCP; read-only tools can run on their own, everything else waits in Approvals. New apps are added in backend/app/integrations/app_catalog.json.
- Every backup is test-restored right away (the newest untested one is tested once at start); backups skip reinstallable programs (voice engine venv, downloads); the readiness check counts the Linux sandbox.
- Linux sandbox tab: "Try it" starts a throwaway VM and shows what is inside; the VMs running now are listed with the folder each one sees.
- Weather without a place uses your home town (Personal Memory > Home town, or a remembered "lives in" fact); follow-up questions like "and in Chicago?" and misheard town names in Talk work. Linux sandbox installer is downloaded outside Documents so macOS lets the installer read it.
- Matcha Polish voice works: its Python files are copied out of the Hugging Face cache links, so it finds its text frontend.
- Linux sandbox installs itself from Add-ons (Apple's signed installer, macOS password prompt); voice Test buttons play in Safari and show errors next to the button; the voice worker logs why a voice failed.
- Voice: natural synthetic voices to copy (Matcha woman/man for Polish, Kokoro voices for English), no real person's voice.
- Voice: choose which voice OmniVoice and Higgs copy per language (any installed macOS voice, or record/upload your own sample), with Test.
- Fix: Matcha-TTS PL failed with IncompleteSnapshotError (the voice worker now reads the downloaded snapshot folder directly).
- Phone layout: the menu is a drawer behind a top bar, number tiles two per row, Ask AI folds its conversation list away, Hub engine map and route map stack, Talk fills the screen, tables scroll sideways, no zoom when typing.
- Settings > Add-ons: one place to install and remove voices (Whisper, Kokoro, OmniVoice, Matcha-TTS PL, Higgs TTS 3), the helper model and agent tools, with size on disk and licence; new optional Matcha-TTS PL fast Polish voice.
- Optional Higgs TTS 3 4B voice (Boson AI, bosonai/higgs-tts-3-4b via mlx-audio, ~9.3 GB): downloaded on request after accepting its research/non-commercial licence; then speaks Polish and other languages (and optionally English), copying the native reference voice; falls back to OmniVoice. OmniVoice stays the default.
- Remote access card: "More addresses" field (names outside dashxtech.com); help text now says every dashxtech.com address is accepted, also from a second DashX organization.
- Helper model (optional, Settings > Assistant & reports, also offered in the setup wizard): Qwen3 4B Instruct 4-bit (or Qwen3 1.7B on small Macs) runs as its own mlx-lm server on 127.0.0.1:8093, starts on demand, stops after 15 min idle; memory learning, search words, web result checks, export titles, the privacy check and settings from chat go to it, so the main model only chats.
- Memory page: "What is using memory" (this app, Splash, natural voices, agent browser, Ollama/LM Studio/Open WebUI by physical footprint) + "Free voice memory". Speech recognition unloads after 10 min unused, the voice worker after 10 min and keeps at most 2 voices; MLX caches are returned after each use.
- Talk/chat reliability: background memory learning waits for a quiet moment and a chat that finds the local engine held by it waits instead of failing ("Model manager or inference is busy"); a turn whose request died no longer blocks the conversation ("Conversation already generating"); an answer that never starts frees the engine after 30 s; Talk retries busy replies. Stress test tests/test_talk_reliability.py.
- Personal Memory: the user's name (said in chat/Talk, learned, or typed on the Memory page) is always used; "what did we do yesterday / last week" reads the app's chats and agent jobs of that time; agent jobs now get Personal Memory too; short voice chats get conversation notes.
- Remote access card shows the DashX free plan traffic counter (X-DashX-Usage from the broker, trusted only from the tunnel in DashX mode; warning at 80%, hidden when absent).
- Exported reports get a clean title (the answer's own title, or one named by a local model) with the full question below it; footer "Made with Mac Local AI OS by DashX · free and open source · dashxtech.com"; short "About DashX" note at the end with a tip that fits the topic (Settings > Assistant & reports, on by default).
- Ask AI: the download button exports the whole conversation as PDF, Word, Markdown or print; every answer has an Export button under it. Markdown export added to all export menus.
- Quick research answers are listed in Hub Recent jobs and in Activity & Runs (time, tokens, cost, export, Continue in Ask AI); the last Hub answer comes back after a reload for an hour.
- Repeat questions: when the same research question was answered in the last 48 hours, the engine starts from that answer and checks only what is new (shown in Hub and in the task steps). Agents always work and talk to each other in English; only the final answer follows the user's language.
- The full question is always shown: Activity & Runs task header, Hub "Your job" and "Your ask" (long text wraps and scrolls; list rows show two lines with the full text on hover).
- Export: any answer (Hub, Ask AI) or task result (Activity & Runs) to PDF, Word (.docx) or print, with the DashX logo, short description and dashxtech.com in the header and footer. Word files need no extra packages; PDFs are printed by the installed Chrome-based browser.
- Quick research: research and CVE questions go to one Claude Code / Codex run that searches and reads the web itself (read-only, about 1-2 min); "Deep research" toggle in Hub sends them to the Supervisor team. Agents read up to 5 pages in one step (http_get urls), shorter history per step, source-first rules (Research 30, Security 25, Reviewer 12 steps). Activity & Runs shows steps, tokens and time for the whole job.
- Team jobs finish sooner: a lead agent hands work out at most twice and not after 20 minutes; pages read in the last 15 minutes are reused, and long pages can be read in parts (find / start) instead of fetched again.
- macOS: the agents' browser starts through Launch Services as its own app, so macOS no longer reports "python3.13 was prevented from accessing data from other apps".
- Polish: schedules in plain words with a picker, readable step outputs and tool arguments (no raw JSON), 3 more workflow templates, this app named in Services with its own health check and log, answered approval notifications marked handled and week-old agent approvals expire, whole-number counters, typical electricity price until you set yours, menu group under page titles, unused placeholder page removed.
- Power and CPU readings work on any Apple Silicon Mac (no longer only Mac17,14); old edit copies removed from the repository; footer says "Live data · updated …"; Personal Memory caption in English only.
- Live web answers: the local model turns the question into search words, the top pages are read (shorter in Talk), and an optional Brave Search or Tavily key backs up SearXNG before DuckDuckGo (Security > Web search).
- Weather: a US state in the question ("Dublin OH", "w stanie Ohio") picks the right town and is left out of the place lookup; place names without a preposition are found; web searches drop polite openers ("podaj mi", "can you tell me").
- Hub map shows which engine is working right now ("Answering" for your question, "Working: <agent>" for agents) with a glowing card and a moving wire; idle wires stay still.
- Talk survives a page reload: it reopens paused with the same conversation ("Connection lost. Tap to continue") instead of dropping back to the Hub.
- Natural voices: a broken OmniVoice reference clip is detected and rebuilt; when OmniVoice fails the sentence is retried without the clip and English falls back to Kokoro instead of the system voice.
- Assistant name (Settings > Assistant name): chats introduce themselves as "Mac Local AI OS by DashX Technologies" and agents as "<agent> from DashX Technologies", while still naming the real engine when asked. Both are editable; the API for other apps is unchanged.
- Connections through proxies (DashX): chat streams send a keepalive every 15 s; Talk, Hub and Ask AI give up on a dead connection (deadline for the answer to start, 45 s of silence) and retry once on a fresh one, showing "Reconnecting..."; live updates reconnect after 20 s without data. Talk answers as the Mac Local AI OS assistant.
- WhatsApp (official Cloud API, signed webhook via Remote access, allowlist, 24 h window for notifications) and iMessage (Messages app on this Mac, Full Disk Access, allowlist, strangers never answered) chat channels on App Integrations.
- Remote access: sign-ins and the remote access card show the visitor's real address (X-Forwarded-For chain, Forwarded, X-Real-IP) and the saved DashX address instead of the Mac's own LAN address.
- Remote access: the saved DashX connector may forward to this Mac's own LAN address (detected automatically); the public name is still checked and the password login is still required.
- Hub widgets: pin the latest result of an automation or workflow on the Hub, with status and Run now.
- Fix: a saved DashX connector was told it was an untrusted proxy whenever any other check failed; it now gets the real reason (address, origin), IPv4-mapped addresses match, and refusals are logged.
- Apple apps for agents: apple_read (Calendar events, open Reminders, Notes search/read) and apple_write (add reminder, event or note; always asks, editable in Approvals).
- Optional components in one go: the installer lists voices, speech recognition, Linux sandbox and browser with recommended ones ticked (LAIOS_EXTRAS=recommended|none|ids); same list in Settings › Optional components and `laios extras`.
- Talk mode shows the DashX mark instead of the orb; it changes colour per state and the X turns while thinking.
- API for other apps: OpenAI (/v1/chat/completions, /v1/models), Anthropic (/v1/messages) and Ollama (/api/chat, /api/generate, /api/tags) compatible endpoints with API keys (Settings › API for other apps, off by default).
- Linux sandbox for agents: run_shell/run_python in a per-workspace Linux VM via Apple's container tool (Tools & Skills › Linux sandbox), falls back to the macOS sandbox.
- Browser for agents: browse (real headless Chrome, empty profile, public sites only) and browser_act (click/type/select, always asks first). Research Agent gets both.
- Discord channel: private DM bot with pairing code, allowlist, chat with your engines, !agent tasks and notifications (App Integrations › Discord).
- Methods: when an agent finishes a task well after a few tool steps, the recipe is kept and shown to the same agent for a similar task; every use is scored and failing methods stop being suggested. Tools & Skills > Methods (switch off, delete, stop learning). Secrets in arguments are never kept.
- Inbox: one list on the Approvals page for agent steps, drafts, workflow approvals and settings changes from chat. New choices for agent steps: approve the tool for the rest of the task (never for sending, posting or drafts, never after a possible prompt injection) and "Ask first" (the agent answers your question before asking again).
- Settings from chat: ask in Hub, Ask AI or Telegram ("turn off learning", "use Codex for the Supervisor"); the local model prepares the change, a card shows old -> new values and nothing changes until you apply it. History with Undo under Settings > Changes from chat. Users, LAN/remote access, the vault and connections are never changeable this way.
- Stronger privacy filter: bank accounts/cards (IBAN, Luhn) and ID numbers (PESEL, NIP, SSN) with checksums, phone numbers, your own regex patterns, an optional smart check where the local model hides people, addresses and customers (fail closed: nothing is sent if it cannot run), and "Check before sending" in Hub and Ask AI showing exactly what the cloud engine will read.
- Automations (When -> Only if -> Do): schedule with catch-up of a missed run, folder watch (fires when the file stopped changing), webhook with a secret address, RSS/Atom feeds, "something failed", an app opened; conditions for hours/days, words and cooldown; steps Ask AI (local by default), agent task, workflow, notify. Run history with skipped/missed runs. New page under AI Workforce.
- Personal Memory: the AI remembers you in layers (About me, pinned and learned facts that fade when unused, short notes of earlier conversations). Only the parts that fit the question are added, learning runs on a local model, secrets are refused, cloud engines get it masked. Say "remember that ..." / "forget ..." in any chat. New page under Intelligence.
- Usage & Costs: Codex, Antigravity (and Gemini CLI) runs now get an "API value" from public API list prices (Dec 2026) when the CLI gives no estimate and your price table has no row; also for runs saved earlier.
- Telegram: your own bot (token from @BotFather in the Keychain, long polling, no open port). One-time pairing link adds you to the allowlist; strangers are refused and listed under "Asked for access". Chat with the chosen engine (saved in Ask AI as "Telegram: ...", masking applies), pictures, /agent tasks for the Supervisor with a report back, /engine, /new, /status, and app notifications to Telegram. Card on App Integrations.
- Ask AI: DashX logo next to the settings preset picker (was a brain icon).
- Natural voices: Polish and 21 other languages now use OmniVoice (mlx-community/OmniVoice-bfloat16, Apache-2.0; Polish among its best languages) instead of Chatterbox (Polish sounded Russian). It clones a native macOS voice clip per language so every sentence has the same voice. English can use Kokoro (fastest) or OmniVoice.
- Natural voices: Polish and 21 other languages now use Chatterbox multilingual (mlx-community/chatterbox-8bit, open download, MIT) instead of Gradium Phonon (gated, non-commercial, download was refused). Chatterbox copies the accent from a clip of the best macOS voice of that language. A download only counts when the model's config is there.
- Natural voices: no longer install spacy-curated-transformers/torch plugins (they broke with torch 2.16: "torch.jit has no attribute script"), the install removes them from earlier installs; "Repair natural voices" button after a failed install; the voice worker restarts after an error.
- Talk mode: natural voices made on this Mac (Kokoro for English, Phonon for Polish and 9 more languages, via mlx-audio in its own Python environment and worker process), voice choice with Test buttons, speed, fallback to the macOS voices (Premium/Enhanced hint). Lower delay: shorter end-of-speech pause, Whisper and voices warmed when Talk opens, the first words spoken before the sentence ends, engine switch inside Talk (local model recommended over CLI engines), and a timing line (understood / engine's first words / voice / total).
- Ask AI fits the window (the message box is always visible, only messages scroll), shows the last 5 conversations with "Show all", deletes a conversation after an inline confirmation, and has the picture, mic and Talk buttons next to Send.
- Pictures in Hub and Ask AI (button, paste or drop): stored on this Mac and sent to engines that can see them (Claude Code, Codex, cloud APIs, local vision models); engines without pictures (Antigravity, Gemini CLI, custom CLIs) say so clearly and Auto picks one that can.
- Voice: mic button (speech to text with Whisper on MLX, on this Mac, one-click install), Talk mode for a hands-free two-way conversation with any engine (voice detection, answers spoken sentence by sentence while they stream, interrupt by speaking) and Read aloud on answers.
- Live info for every engine: a live or research question gets web research, weather and the current date/time also when an engine is picked by hand (Antigravity, Claude Code, Codex, Splash...), not only in Auto.
- Sign-in log (Settings > Remote access > Sign-ins): every password sign-in with local user, DashX identity and MFA (X-DashX-User / X-DashX-MFA, trusted only from 127.0.0.1 or the connector), way in, client address, browser, sign-in time, last activity, how it ended and duration; failed sign-ins; "Sign out this session"; 90-day retention. An account is locked for 15 minutes after 5 wrong passwords (admin can unlock). Remote sign-ins and lockouts send a notification and go to the audit log.
- Fix: Antigravity CLI answers were empty in chat (its stream-json puts each payload under a key named after the event). A CLI that finishes without any answer now shows an error, and the Connections Test fails on an empty reply.
- Live answers research like a person: search, a local model checks whether the results answer the question, and if not it searches again with a better English query and reads the best pages (up to 3 searches / 30 s), then says plainly if it still could not find it. Steps show live in Hub and Ask AI.
- Weather questions get current conditions and a 3-day forecast from Open-Meteo (free, no key; only the place name leaves the Mac); live answers read the top 3 pages.
- Slow links (DashX): pages refresh one round at a time (the next starts only after the previous finished), hidden tabs refresh about once a minute and catch up when shown, and API GETs give up after 15 s instead of piling up.
- favicon.ico with the DashX mark; the sign-in screen on other devices no longer makes a failing session request (no 401 in the console).
- Remote access fixes from a real DashX test: page files (crossorigin scripts and styles) load without the Origin check; API Origin must be https:// + X-Forwarded-Host (internal Origin only on WebSocket); a proxy that is not the saved connector gets a clear message and a one-click "trust as connector" on the card.
- Remote access: DashX connector on another device in the network (publish https://<Mac LAN IP>:8443). X-Forwarded-* is trusted only from 127.0.0.1 or the saved connector IP, login stays required, optional "accept network connections only from the connector". The internal Origin DashX sends on WebSocket is accepted.
- Security: a tunnel (DashX Private Access, Tailscale Serve) connects from 127.0.0.1, so once the DashX agent or Tailscale is installed (or "Always ask for a password" is on) the browser on this Mac signs in with a password too; scripts and laios keep using the admin key. X-Forwarded-Host/For/Proto from loopback mark a visit as remote and are checked against the saved address.
- Name: "Mac Local AI OS by DashX" (README, sidebar, setup, sign-in, releases). README explains that only the official CLIs you signed in to yourself are used, with API keys and local models as alternatives. DashX pricing and "Publish resource" step corrected; dashxtech.com links carry UTM tags.
- Bot City: "Edit office" works in the 3D view and has "Who sits where" (pick each agent's office, applies at once). DashX logos on the robots (chest and back) and on the floor around the office.
- Hub and routing use the real CLI status: an engine whose last answer failed (for an hour, or until Test passes) or Gemini CLI with a personal Google account is left out of Auto routing, the engine chips and the Hub map ("N not working" links to Connections).
- Gemini CLI with a personal Google account shows "Not working" until a real answer works (Google moved personal accounts to Antigravity). Grok Build template follows the current xAI docs (install from grok.com, `grok login`, plain output).
- Backups: "Show password" shows and copies the backup recovery password (on this Mac only, admin, after a confirmation; never logged) and names its Keychain item.
- `laios restart` restarts the background service in place (it could stop it without starting it again); `laios start` retries while launchd is still unloading.
- Settings: "Restart app" button is always visible at the top (next to "Run setup again").
- The background service picks up code changes by itself: when files change it rebuilds the UI and restarts within about 20 seconds (off with LOCAL_AI_AUTO_RELOAD=0). `laios restart` also rebuilds the UI when its code changed.
- Antigravity CLI: fixed the Test (exit code 2). The prompt now goes in through stdin as the stream-json format expects. Gemini CLI and Provider health now show the result of a real test instead of "Connected".

### Background service in protected folders
- The background service runs Python directly (no shell script), so only Python needs Full Disk Access when the app lives in Documents, Desktop or Downloads; it waits for a copy started in Terminal to stop.
- install.sh detects when macOS blocks it, opens System Settings > Full Disk Access and Finder with the right Python selected, waits for you, restarts and checks again.


### One script does everything
- `zsh install.sh` inside an existing copy now works in place: Python environment, app build, sensor readers, stops a copy started in Terminal, starts the background service and shows `laios status`.


### Hermes Agent and OpenClaw
- New connection types "Hermes Agent" (http://127.0.0.1:8642/v1, model hermes-agent) and "OpenClaw" (http://127.0.0.1:18789/v1, model openclaw/default) with setup steps in the form. They run their own tools and may call cloud models, so they count as cloud: masking and privacy policies apply.


### Google CLIs and honest CLI status
- Antigravity CLI (agy), Google's successor of Gemini CLI for personal Google accounts, is a new subscription provider (headless stream-json, own empty folder, sandbox).
- Subscription cards show "Not working" when the last real answer failed (e.g. Gemini CLI "client no longer supported"), and have a Test button that sends one tiny question.
- Agents on a cloud engine without backup engines fall back to the local model; CLI errors become a clear task message instead of a traceback.


### Backup engines per agent
- Each agent can have up to 4 backup engines (Agents > edit > Backup engines). When the main engine is down, busy, refuses or is over budget, the next one is tried. Every attempt goes through the same privacy rules, secret masking and budgets; the switch shows as a step in the task and in the audit log.


### Mac Local AI OS as an MCP server
- `backend/app/mcp_server.py` (stdio, standard library only): tools system_status, list_models, ask_local_model, list_agents, run_agent_task, get_agent_task, search_knowledge, list_pending_approvals. Calls go through the running app with its privacy rules, masking and approvals; approving is never possible from outside.
- Connections > Use from other AI apps: on/off, per-tool switches, recent calls, ready-made config for Claude Code, Codex, Gemini CLI and Claude Desktop/Cursor, and one-click "Add to ..." that runs the app's own `mcp add` command.


### Remote access (DashX Private Access)
- Settings > Remote access: DashX Private Access (recommended, 30-day free trial), Tailscale or LAN only. Shows whether the DashX agent is installed and connected (local status page, logs never shown), setup steps with the install command, and the published app address.
- Requests that arrive through a tunnel or proxy on 127.0.0.1 are now treated as remote: they need a password login and are refused in LAN-only mode or for unknown host names. The app keeps listening only on 127.0.0.1.
- README section on remote access with DashX.


### One-command install and releases
- `install.sh` at the top of the repository: one command installs Python/Node (Homebrew), downloads, builds, starts Mac Local AI OS in the background after login and opens it.
- Setup window suggests a starter model that fits the Mac's memory and downloads it with Ollama (catalog can be overridden in `data/model-catalog.json`).
- `laios` command: status, start, stop, restart, logs, open, update, version.
- GitHub Actions workflows for tests and signed releases (SHA256SUMS + build attestation) in `mission-control/release/github-workflows/`.
- New README with install, supported Macs, engines and verification.

* Connections: ready templates for xAI Grok API, Groq and OpenRouter (address filled in, link to get a key), and a new type "Command line tool" that turns any AI CLI into an engine (command + arguments with {prompt}/{model}/{system}, plain or JSON output). Template for Grok Build (xAI CLI). CLIs run with their own sign-in (API key variables removed), in their own empty folder, count as cloud (masking and policies apply) and can only be added on the Mac itself.
* Sensors on every Mac: on a model other than the one the bundled sensor list was tuned on, the app asks the SMC which temperature and fan sensors exist and writes data/sensors/<model>.json once (CPU, GPU, memory, SoC, storage, battery, fans). The installer builds the native sensor readers for this Mac when the bundled ones cannot run (scripts/build-collectors.sh, needs Xcode Command Line Tools).
* My Local Models works with every engine: a Local engines panel lists Ollama, LM Studio, oMLX and other connected local servers with their models (size, details, in memory or on disk). Ollama models can be downloaded with progress, loaded, unloaded and deleted (with confirmation). Any engine can be set as the agents' engine. Splash panels only show on Macs that have Splash.
* First-run setup wizard: shows the Mac (chip, memory, what model sizes fit), finds local AI engines (Splash, Ollama, LM Studio, oMLX, llama.cpp, vLLM, other OpenAI compatible servers), connects them with one click and can switch the built-in agents to the chosen engine. Install tips for Ollama, LM Studio and oMLX. Open it again from Settings.
* Secret masking: before text goes to a cloud model (Claude Code, Codex, Gemini CLI, paid APIs), passwords, keys, tokens, Cisco/Juniper/Palo Alto/SNMP/VPN secrets and your own words are replaced by placeholders and put back in the answer. IPs and host names optional. Settings in Security, per-chat choice in Ask AI and Hub, per-task choice for agents, "N items masked" shown in answers and runs. Only counts are logged.
* Marketplace: skills Secret masking, Change plan + rollback, CVE triage, Incident report.

* Gemini CLI: sign-in and chats start in its own empty folder (data/gemini-cli), so it no longer asks to trust your whole home folder.

* Fix: the animated line to an agent in the middle row of the Hub map (and a straight route line) did not show, because an SVG gradient on a perfectly straight line has nothing to draw on.

* Storage: move downloaded models (Hugging Face cache) to an external SSD: copy and check every file, switch only when the engine is idle (the Mac folder is renamed, never deleted), Undo at any time, warning when the SSD is unplugged.

* AI Engine: live speed from your real answers (decode and prefill tok/s, time to first token, best decode, recent answers), speculative decoding acceptance when the engine publishes it, other local engines, and a searchable list of every engine metric.

* Notifications can also go to your own Slack channel (a Slack app from App Integrations) and/or your own email (SMTP, password in the API Vault), from a level you choose, with a test button. Agents can never use these channels.

* Knowledge: choose which agents may search each collection (every agent, or only the ones you pick).
* API Vault: share a key with chosen agents; they get it as an environment variable in sandboxed commands, the value is masked in output, and those commands always wait for your OK.
* Prompt-injection guard: results from the web, apps, MCP and files are fenced as untrusted data and scanned for injection phrases; a hit warns the agent, is logged, and turns off auto-approval for the rest of that task.

* Tools & Skills: per-tool usage for the last 30 days (calls, failures with recent error texts, average and slowest time, last use) and an editable time limit per tool (data/tool-settings.json). Every tool call now stops at its limit.

* Supervisor approves low-risk steps (setting on Approvals, on by default): web reads, writes in the agent's own workspace and sandboxed commands without internet go through; internet commands, SSH, your own folders, deletes, installs, scans, secrets, sends and drafts still wait for you. Auto-approved steps are listed in Approvals (filter) and the audit log.

* Gemini CLI as a subscription engine (official `gemini` login with your Google account, API keys stripped, stream-json output, model list from ~/.gemini/settings.json); usage counted as subscription with API value.
* MCP servers on the Connections page: local programs (stdio) or remote URLs (Streamable HTTP), tokens in the API Vault, Test reads the tool list. Agent tools mcp_list / mcp_call; calls wait for your OK unless you trust that tool; every call is audited.

* Hub: the engines and agents map now lists every agent (rows get compact when there are more than 9); custom agents without a role show their description.

* **Usage & Costs**: Claude Code and Codex runs are no longer counted as cloud API spend
  (the provider id did not match). They show as your subscription with an "API value": what
  the same work would cost through the API (Claude Code's own estimate, Codex from your price
  table). Older rows are shown the same way.
* **Settings > Data & limits**: how long to keep conversations, finished agent tasks,
  workflow runs and notifications (forever by default, notifications 90 days), cleaned every
  6 hours or with Clean up now; how many agents may work at the same time (applies live).
* **Projects & Goals**: own page per project with main goal, deadline (days left / overdue),
  goals with due dates and a progress bar, tasks and AI results, activity history, notes,
  spend for 30 days and the project budget. Agents started from a project also see its
  deadline and open goals.
* **Ask AI**: regenerate the last answer, edit a sent prompt (replace from there, or send it
  as a new branch and keep the original), branch a conversation from any answer, a Copy
  button on every code block, and download a conversation as Markdown.
* **Mission Control**: chip and thermals (GPU, temperatures, chip power), agents at work,
  recent jobs, costs today and for 30 days, alerts; choose and order widgets (Customize).
* **Diagnostics**: plain-language health checks of providers, collectors, services,
  databases, storage, vault and sandbox; web search test; component versions; recent
  backend errors; a downloadable diagnostic report with secrets removed.
* Agents that run out of steps now get one last call to answer from what they found (with a
  3-steps-left warning first) instead of failing and losing the work.
* `http_get` can return the HTML source and response headers (`raw=true`); `run_shell` says it
  has no internet unless the agent's Network switch is on.
* The Reviewer can re-check web findings itself (`http_get`, `site_check`, `web_search`; read-only).

* **Hub** home page: one ask box with Auto / Chat / Agent, live route view with fit scores,
  drafts approved in place, map of engines and agents, recent jobs and routing.
* **Model Router**: rules per task type, local first and paid-API switches, playground,
  decision history (no prompt text stored).
* **Tools & Skills**: grouped tool library, agent builder with tool checkboxes and a
  sub-agent limit, drafts page.
* Draft tools (email, post) that always wait for your OK and can be edited before
  approval; nothing is sent by the app. New built-in *Writer Agent*.
* Google Gemini connection type. ⌘K command palette. Sidebar shows this Mac's real model,
  chip and memory.
* DashX wordmark in the sidebar; "AI Models" renamed to "My Local Models".
* **App Integrations**: Shopify, GitHub, Notion and an email inbox (IMAP, read-only) for
  agent lookups; Slack and Zapier / Make / n8n / IFTTT webhooks for sends. Tokens live in
  the Keychain. New agent tools *Read from an app* and *Send to an app*; every send waits
  in Approvals, where the text can be edited. Email and social posts stay drafts.

* **Live info** in Auto chat: time, weather, news and price questions search your SearXNG
  first, so the local model answers with sources and the current date and time.
* Supervisor on Claude Code with Opus 5.5 as the lead for all work; model drop-downs for
  Claude Code and Codex.

## 0.9.0 — 2026-12-17 (not published yet)

Pre-release: stages 162–171 of the Local AI OS Master Plan. Hub, Model Router and Tools & Skills
are still to come before 1.0.

* **Ask AI**: saved history, model and preset choice, reasoning levels, system prompt,
  attachments (PDF), automatic routing with secret detection, token usage, Claude Code
  and Codex through their official CLIs (subscription sign-in, no API keys).
* **Models**: model hub, downloads, profiles, presets imported from Open WebUI, benchmarks
  including a throughput test.
* **Connections & security**: OpenAI-compatible and Anthropic connections, API Vault in
  the Keychain, policies, audit log, users and roles, HTTPS access for other devices.
* **Agents**: runtime with tools in a macOS sandbox, approvals, delegation, evaluation,
  CVE lookup and web search (SearXNG).
* **Knowledge**: folder and git indexing, hybrid search, sources in answers, workspaces.
* **Workflows**: editor, scheduler, approvals, notifications, templates.
* **Bot City**: 3D office on a skyscraper floor plus a classic 2D view with a layout editor.
* **Infrastructure**: history charts, energy, services, logs, alerts, encrypted backups
  with restore tests, remote nodes.
* **Usage & costs**: ledger, prices, budgets, subscriptions, currency choice, signed
  marketplace packages.
* **Production (171)**: start after login (LaunchAgent), one address for app and API,
  compression and caching, database copies before every upgrade, integrity checks,
  update manager, configuration export/import, readiness and recovery checks, installer,
  documentation, integration and security tests.
* Look and feel: DashX branding, light theme with clear contrast.
