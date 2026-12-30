> **Example output.** The agents of Mac Local AI OS wrote this report on 2026-12-30 from the request
> "Compare Splash and Ollama": the Supervisor planned it, Research collected the facts and Reviewer checked them.
> It is published as they wrote it, so check important facts yourself.

# Splash (Inco AI) vs Ollama: Comparison Report

**Goal:** Identify which "Splash" is comparable to Ollama and compare the two, in English.
**Process:** The Research agent compiled the comparison. The Reviewer then re-checked the claims against the sources. Its corrections are applied below. Data as of 2026-12-29/30 (UTC).

## 1. Which "Splash"?
- **Selected: Splash by Inco AI** (https://github.com/incoai/splash). This is an open-source local LLM inference engine for Apple silicon, announced 2026-09-17.
- **Not comparable:**
  - Splash the event-marketing platform (splashthat.com).
  - Splash the Python headless browser for scraping.
  - **splash.computer**, a separate tool for running coding agents side by side with git worktrees. It is *not* Inco AI's product.

## 2. Comparison table

| Dimension | Splash (Inco AI) | Ollama |
|---|---|---|
| Purpose | Local engine for Apple silicon, "built around the model rather than around a model zoo". Aimed at coding agents. | General-purpose open-model runtime, run locally or in the cloud. |
| Platforms | macOS only: **Apple M3 or newer, macOS 26.4 or later**. | macOS (including Apple Silicon), Windows, Linux. |
| Model formats | GGUF and MLX, plus AWQ, GPTQ, AutoRound, FP8, MXFP4, MXFP8, NVFP4, BF16, F16 and oQh v2. Model coverage is curated. It auto-downloads a matching DFlash2 draft model on first run. | Import of GGUF files (no quantization during import) and Safetensors directories. Has an **MLX runner**. |
| Interfaces | Desktop app (DMG), CLI (`splash serve`), web UI (127.0.0.1:8000). OpenAI- and Anthropic-compatible APIs. Launchers for opencode, claude, codex, hermes and pi. LM Studio Bionic setup guide. | Desktop installers (macOS, Windows), CLI and server, native API. **OpenAI-compatible API**. **Anthropic Messages API (subset)** at `/v1/messages`, including Claude Code support. |
| License / price | Apache-2.0, free. Commercial tiers: not stated. | MIT, local use is free. Cloud plans: Pay-as-you-go $0 (pay per token), Pro $20/mo ($200/yr), Max $100/mo, Team $500/mo, Enterprise custom. |
| Acceleration | Per-model Metal kernels and ANE (used for prefill; can be turned off with `--disable-ane`). Speculative decoding (DFlash2), continuous batching, prefix-cache reuse. No CUDA, ROCm or Vulkan. | NVIDIA CUDA (CC 5.0+, driver 550+; 570+ for CC 5.0/5.2 and for Windows CC 6.0/6.1), Vulkan, MLX on macOS. ROCm v7, Metal and CPU fallback were reported by Research, but the Reviewer could not re-verify them (see section 5). |
| Privacy | Runs locally. Models are reused after the first download. Telemetry policy: not found. | Local by default. Cloud: "Prompt or response data is never logged or trained on". Hosted primarily in the US, with possible routing to Europe. Local telemetry: not verified. |
| Installation | `Splash.dmg` or `brew install incoai/tap/splash`. | One-line scripts (`install.sh` / `install.ps1`), DMG or EXE installers, Docker, package managers. |
| Maturity | Latest **1.9.3** (2026-12-28, adds Mistral 5 Nano). Repo created 2026-09-18. 5,328 stars, 597 forks, 441 open issues. | Latest **v0.40.26**. Repo created 2023-06; about 191.9K stars. Very large ecosystem. |

## 3. Performance: read with caution
- **Inco AI launch claim:** about 3x Ollama and about 2x oMLX decode speed, on a 48 GB M5 Pro.
  - These are **vendor-run** numbers.
  - They **predate** Ollama making MLX the default (v0.40.0, 2026-09-25, according to ModelFit) and adding DFlash2.
- **One user** report (note.com): 34.2 → 92.0 tok/s (about 2.7x) after switching from Ollama to Splash. Setup: Mac mini M5 Pro, 48 GB, about 17 GB Q4_K_M GGUF model. This is a single case, not a trend.
- **Splash 1.9.3 vendor figures** for Mistral 5 Nano on an M5 Max with 36 GB:
  - up to 4,187 tok/s for prefill
  - about 225 tok/s for coding
  - about 253 tok/s for reasoning
- **No independent benchmark against Ollama v0.40+ (MLX + DFlash2) was found.**

## 4. Strengths, weaknesses, recommendation
**Splash**
- Strengths:
  - Deep Apple-silicon optimization.
  - Strong fit for coding agents, with built-in launchers.
  - Wide range of supported formats.
  - Apache-2.0 license and fast release pace.
- Weaknesses:
  - Requires an M3 or newer Mac on macOS 26.4 or later. M1/M2 Macs, Windows and Linux are excluded.
  - Curated model list.
  - About 3 months old, with a small ecosystem.

**Ollama**
- Strengths:
  - Cross-platform with broad GPU support.
  - Mature and widely integrated.
  - MIT license.
  - Optional cloud.
  - Now also offers MLX and an Anthropic API.
- Weaknesses:
  - The Anthropic API is partial. Unsupported: `cache_control`, `tool_choice`, `count_tokens`, batches, citations, PDF blocks.
  - GPU setup on Linux (AMD/Vulkan) can be complex.

**Choose Splash** if you have an M3 or newer Mac on macOS 26.4+, run local coding agents, and the models you need are supported. Benchmark it yourself against current Ollama first.
**Choose Ollama** for Windows or Linux, NVIDIA or AMD GPUs, M1/M2 Macs, broad model choice, ecosystem maturity, or optional cloud access.

## 5. Still unclear
- The Reviewer could not re-verify these because of truncated pages. The values above come from the Research agent's reading:
  - the Ollama v0.40.26 release date (2026-12-24)
  - the exact repo counts (191,890 stars, 20,012 forks, 5,422 issues)
  - the ROCm v7, Metal and CPU fallback details
- The claim that Ollama made MLX the default in v0.40.0 and added DFlash2 comes from ModelFit, not from Ollama's own release notes.
- Telemetry policies of both projects (no dedicated privacy pages were checked).
- The end of the ModelFit article was not read.

## 6. Next steps (optional)
- Run your own benchmark on your Mac: same model and quantization, Splash 1.9.3 vs Ollama v0.40.26 with MLX.
- Confirm the unverified items above.

## Sources
- https://github.com/incoai/splash
- https://raw.githubusercontent.com/incoai/splash/main/README.md
- https://raw.githubusercontent.com/incoai/splash/main/LICENSE
- https://api.github.com/repos/incoai/splash
- https://github.com/incoai/splash/releases.atom
- https://inco.ai/blog/splash/
- https://splash.computer/
- https://raw.githubusercontent.com/ollama/ollama/main/README.md
- https://raw.githubusercontent.com/ollama/ollama/main/LICENSE
- https://api.github.com/repos/ollama/ollama
- https://api.github.com/repos/ollama/ollama/releases/latest
- https://ollama.com/pricing
- https://docs.ollama.com/gpu.md
- https://docs.ollama.com/import.md
- https://docs.ollama.com/openai.md
- https://docs.ollama.com/api/anthropic-compatibility.md
- https://modelfit.io/blog/splash-vs-ollama-vs-omlx-mac/
- https://note.com/yayuyo7351/n/n3e62f940b665?hl=en
- https://splashthat.com/ (search snippet only)
- https://www.webscrapingapi.com/python-headless-browser (search snippet only)

---
Made with Mac Local AI OS by DashX · free, source code on GitHub · https://dashxtech.com
