# Frontier Scout

Finds new AI model IDs in what the labs publish themselves: app builds, SDKs, source code, API specs and docs. It also watches the OpenRouter and LiteLLM catalogs and Vertex AI quota IDs, and labels those alerts as third-party. Python 3.14 standard library only, no logins.

## Official Sources

| Lab | Software and source code | Docs and feeds |
| --- | --- | --- |
| **Anthropic** | Claude Code builds (including staged ones), Claude desktop app, `@anthropic-ai/sdk`, `anthropic` (PyPI), Claude Agent SDK, SDK repo | Model docs, release notes, sitemap |
| **OpenAI** | Codex source, Codex desktop app, `openai` (npm and PyPI), SDK repo, `openapi.yaml` | Model docs, API changelog, news RSS, Hugging Face |
| **Google** | Antigravity desktop app and CLI, `google-antigravity`, `@google/genai`, `google-genai` (PyPI), Gemini CLI and SDK repos | Gemini API docs and changelog, Google blog, Hugging Face |
| **Meta** | `github.com/meta-llama` | Muse model docs, Hugging Face |
| **xAI (Grok)** | Grok CLI builds (including alpha and staged ones), `xai-sdk` (PyPI), SDK and `grok-build` repos | Model docs, release notes, Hugging Face |
| **Moonshot (Kimi)** | Kimi Code (including canary builds) and its repo | Model docs, API pricing, platform changelog, Hugging Face |
| **DeepSeek** | | Model docs, update log, Hugging Face |
| **Qwen** | Qwen Code (including nightly builds) | Model docs, Hugging Face |
| **Mistral** | | Model docs, Hugging Face |

Every full scan checks the OpenAI API changelog, OpenAI news RSS, Claude release notes, Grok release notes and Kimi platform changelog independently. Each feed starts with a quiet baseline. The tracker can discover an ID in a post before an SDK update, and a later edit can confirm availability even when the ID stays the same. The RSS reader checks titles and descriptions and ignores link slugs.

## Third-Party Lists

- **OpenRouter:** listings with price and context size, including stealth and preview listings.
- **LiteLLM:** model IDs from third-party providers. Fireworks spellings such as `kimi-k3p2-flash` map to `kimi-k3.2-flash`. New Fireworks serving tiers such as `-flex`, `-us` and `-spot` for known models appear on the dashboard only. They do not trigger Discord or Slack alerts. Names under `/models/` keep their full endings. Pro and Flash stay distinct.
- **Vertex AI quotas:** new model names in Google Cloud's quota list, where names such as `gemini-4-neon-2-qcd` can show up before launch. Google only shows this list after a login, so the tracker reads the public copy kept by [ModelPulse](https://github.com/statswire/modelpulse). A copy older than 24 hours counts as a failed check. Only known model families are reported, because the list also holds test entries and random strings. A quota ID does not prove that a model will launch.

A third-party listing is a lead. It cannot establish a launch date or availability. The first sighting alerts immediately. For recognized families, the tracker skips IDs already seen in another catalog, the lab's own sources or its Hugging Face repositories. If multiple catalogs report the same ID in one scan, OpenRouter takes priority for its pricing and context details. An official sighting can still alert later.

The tracker remembers IDs missing from partial catalog and Hugging Face responses so they don't trigger new alerts when they reappear. Hugging Face counts include previously seen repositories. The `check` command accepts both model IDs and full repository names such as `openai/gpt-oss-safeguard-20b`.

## Reading alerts

| Label | Evidence | What you can say |
| --- | --- | --- |
| 🟡 Early signal | A third-party listing or quota ID | “This ID appeared on LiteLLM.” |
| 🟠 Official discovery | A lab build, SDK, repository, documentation page or news item | “The lab mentioned this ID.” |
| 🟢 Confirmed release | The lab explicitly states availability for the exact model | Quote the linked statement, including any limits on access. |

The tracker checks newly discovered official IDs again on later scans. Illustrative statements like “Today we released GPT-9” and “GPT-9 is now available to all ChatGPT users” can trigger one green alert with the statement and link. Private previews, rumors and future plans do not qualify. Pricing pages, deprecation lists and related model names cannot trigger green. The matcher is deliberately narrow and may miss other wording. Orange can therefore include models that have already shipped. A green alert records what the lab said when checked. It doesn't establish a launch date or guarantee access for your account.

Follow-up alerts show earlier sources and UTC timestamps from the saved event log for the same lab and model. The tracker normalizes reseller aliases and keeps separate variants distinct. The timeline uses observation times, which can differ from publication times.

Existing documented IDs get a quiet first availability check. Older alerts keep their original labels. Tracker health and routine build notices use their own formatting.

## Internal signals

Expand **🔵 Internal signals** above the alert feed. Compiled programs sometimes store unrelated strings side by side. The dashboard separates adjacent model names, highlights possible reasoning settings and leaves uncertain suffixes visible. **Inspect text** shows the original match and surrounding text for each build. Search works on names, versions and excerpts.

The dashboard groups readings by lab and shows matches across apps first. Each app retains up to 30 distinct successfully scanned versions from the first signal onward. A version counts once even if rescanned. “Latest included” refers to that app's latest recorded version. Shared code can produce the same fragment in multiple apps. These observations never create model IDs or trigger Discord or Slack alerts.

## Notifications

GitHub Actions runs a scan every 30 minutes. GitHub's own schedule is unreliable, so `timer.yml` waits 30 minutes in the `every-30-minutes` environment, starts a scan, and queues itself again. Each scan restarts the timer if it has stopped. Discord and Slack get model finds and lab news that names a model. Routine build notices stay on the dashboard.

Discord also gets a warning when a check fails three scans in a row or a whole scan crashes, and a message when it works again. Single failures are only logged.

The tracker saves the baseline, new event log entries and pending notifications together. Each successful webhook request advances a small queue offset. If a scan is interrupted, the next run in the same workspace finishes pending file updates and retries outstanding notifications. A request that reached the service but lost its response may still arrive twice. Run one scan or watch process at a time per state directory.

GitHub Actions uses `ci_scan.py` to push the scan results and a record of each outgoing webhook batch before posting it. For Slack queues of three or more alerts, Actions groups up to ten short alerts per request to reduce Git pushes. Local delivery keeps one Slack message per alert. If a checkpoint push fails, delivery stops. If a runner disappears during delivery, the next run keeps the uncertain batch in `state/review_unconfirmed_<channel>_<run-id>.json`, logs a warning and continues with the remaining queue. Check the destination before resending an uncertain batch. The runner may have stopped either before or after the service accepted it.

If a webhook rejects a single alert with HTTP 400, 413 or 422, the tracker saves it for inspection in `state/rejected_discord.jsonl` or `state/rejected_slack.jsonl` and continues with later alerts. It splits rejected Discord and Slack batches to isolate the affected alert. Network, rate limit and authentication failures leave messages queued for the next scan.

## How It Stays Accurate

- **Every version is read.** If five builds ship between two runs, all five are scanned. A staged build is scanned again when published, even if the version number stays the same.
- **Downloads are verified** against the publisher's checksum where one exists (Claude Code, Grok CLI, npm, PyPI, Antigravity).
- **Test files are skipped.** Labs put fake models such as `gpt-99-sol` in them.
- **Official sightings are checked against the lab's docs and news.** A missing match only describes the pages checked. A model ID in an SDK or staged build may never ship.
- **A failed scan is never saved as "no models".** Failed versions stay eligible for retry even after newer builds are scanned. A forbidden or missing download is retried while the release is listed. If it temporarily disappears from the registry, the tracker remembers it for retry when it returns. Staged probe errors are reported separately and public builds still run.
- **Unclear names never raise an alert.** The dashboard groups ambiguous text from compiled apps under **🔵 Internal signals**.

## Quick Start

```bash
python3 tracker.py scan                               # first run saves a baseline, later runs report new IDs
python3 tracker.py status                             # health of every source
python3 tracker.py check gemini-4-neon                # where an ID was seen, and whether it is announced
python3 tracker.py replay genai_npm 3.11.1 3.12.0     # compare two published versions
python3 tracker.py claude-diff 2.1.353 2.1.354 --save # same for Claude Code, plus a shareable card
python3 tracker.py card --index -1                    # export a card from any logged alert
python3 tracker.py card --index 0                     # first valid event in the full log
python3 -m unittest discover tests                    # offline tests

# Run 24/7 with Discord / Slack webhooks
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
python3 tracker.py watch --interval 300
```

## What It Cannot See

- Names that exist only on a lab's servers, such as `gemini-4-carbon-ultra-b`, or behind a login. Vertex AI quotas are the exception, and only while ModelPulse keeps publishing them.
- A change that was added to a GitHub repo and reverted between two runs.

---
*Frontier Scout by [@imYash973](https://x.com/imYash973)*
