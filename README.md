# Frontier AI Model & Staged Release Tracker — Tracker by imYash973

A zero-dependency Python 3 tracker modeled after top AI release & leak monitors (**LuminaBench**, **TestingCatalog**, and multi-lab endpoint trackers), branded **Tracker by imYash973**.

## What It Tracks (7 Live Signal Feeds, Zero API Keys Required)

| Lab / Source | Signal Endpoints | What It Catches Early |
| --- | --- | --- |
| **Anthropic (Claude)** | `downloads.claude.ai/claude-code-releases/{latest,stable,<next>/manifest.json}`, npm `@anthropic-ai/claude-code` (`next`), parallel HTTP-range + zstd binary diff, `@anthropic-ai/sdk` types, `anthropic.com/sitemap.xml` | Staged Claude Code builds (e.g., `2.1.353 → 2.1.354`) containing unreleased model IDs (`claude-opus-5-6`), embedded prompting guides (`prompting-claude-opus-5-6.md`), flags, and brand-new Anthropic news/research URLs |
| **OpenAI** | `openai/codex` `models-manager/models.json`, npm `@openai/codex` (`latest`/`alpha`), `openai` SDK types, `openai/openai-openapi` `openapi.yaml` | New GPT/Codex slugs, official OpenAPI model enums, alpha CLI builds |
| **Google (DeepMind)** | `google-gemini/gemini-cli` `models.ts`, npm `@google/gemini-cli` (`latest`/`preview`/`nightly`), `@google/genai`, HuggingFace `google`, DeepMind blog RSS | New Gemini/Gemma constants, open-weight drops, DeepMind posts |
| **Meta** | HuggingFace `meta-llama` & `facebook`, GitHub `meta-llama` org repos, OpenRouter/LiteLLM `meta/*` | New Llama & FAIR checkpoints, GitHub drops, hosted `meta/muse-*` models |
| **Frontier Open Weights** | HuggingFace `deepseek-ai`, `Qwen`, `mistralai` | DeepSeek, Qwen, and Mistral open-weight releases |
| **OpenRouter** | `/api/v1/models` (+ pricing & automatic **Stealth / Preview** model detector) | Live cross-lab drops across all major labs + stealth entries (`~google/...`, `:beta`, `preview`) |
| **LiteLLM** | `model_prices_and_context_window.json` | 7,600+ Direct API, AWS Bedrock, Google Vertex AI, and Azure AI model entries |

## Quick Start

```bash
# 1. Run a full multi-lab scan & regenerate dashboard.html
python3 tracker.py scan

# 2. Check live status across all 7 feeds
python3 tracker.py status

# 3. Diff any two Claude Code builds & export a shareable imYash973 alert card
python3 tracker.py claude-diff 2.1.353 2.1.354 --save

# 4. Export a Lumina-style shareable X/Discord card from any logged alert
python3 tracker.py card --index -1

# 5. Run 24/7 with Discord / Slack webhooks
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
python3 tracker.py watch --interval 300 --deep-claude
```

---
*Tracker by imYash973*
