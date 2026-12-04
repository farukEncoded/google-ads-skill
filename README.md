# google-ads-skill

**The Google Ads skill for coding agents, guided and guarded.** Set up, track and optimise Google Ads step by step from Claude Code, Codex, Cursor, Gemini CLI or any agent that reads Agent Skills: audits, search-term cleanup, keyword research, ads that pass review, and changes that go through a dry run, your approval and a spend policy enforced in code.

> **This is a fork** of [FranciscoContreras/google-ads-skill](https://github.com/FranciscoContreras/google-ads-skill) (MIT, by [Machina](https://wearemachina.com)). The fork adds a spend policy with caps in the account's currency, an unattended mode for scheduled cloud runs, rollback snapshots, a performance report, a campaign builder, non-US locale fixes (India first) and a guide for running in Claude cloud. Why and what changed: [docs/fork-audit.md](docs/fork-audit.md) and [CHANGELOG.md](CHANGELOG.md).

[![CI](https://github.com/farukEncoded/google-ads-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/farukEncoded/google-ads-skill/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

```bash
npx skills add farukEncoded/google-ads-skill
```

Then ask your agent:

> Audit my Google Ads account and tell me where the money is going.

## What it does

Most Google Ads tools for agents either give advice without touching the account, or read the account without a safe way to change it. This one works on the live account, and every change waits for your yes.

- **Audits built for 2026 accounts.** Conversion goals that train bidding on page views, CPC caps below the market, broad match without Smart Bidding, ad groups with no strong RSA, weak Performance Max asset groups, AI Max status, auto-applied recommendations, call-only ads that stop serving in February 2027. Every finding comes with the fix and a link to Google's documentation.
- **Search-term cleanup.** Flags DIY, student, job-seeker and free-seeker traffic, and checks new negatives against your active keywords before they go in.
- **Keyword and budget research** from Keyword Planner volumes and top-of-page CPC ranges, next to Search Console data on what you already win organically.
- **Ads that pass review.** A linter for responsive search ads covers character limits, exclamation marks, pinning, buzzwords and https URLs. Competitor research links straight into the Google, Meta and LinkedIn ad libraries.
- **Changes you approve, one by one.** Google validates every write first. You see the plan and a checksum, and nothing applies until you approve that exact plan. New campaigns are created paused, and every dry run and change lands in a local audit log.
- **Tracking that holds up.** A landing-page checker for the Google tag, consent-mode order, click-ID capture, conversion timing and call tracking, plus copy-paste HTML and Next.js code that does it right.
- **More than one model on every build.** Research, landing-page work and ads changes go to different model families (Claude, Codex, Gemini or Antigravity, whichever you have), and each result is reviewed by a model that didn't write it. With one model installed, or when a handoff fails, the work falls back to the model you're using, under the same checks.
- **Offline conversions through the Data Manager API,** the route Google now requires for new integrations, with hashing, consent and dry runs built in.

No dependencies: the Python 3.11 standard library and nothing else. No MCP server to host, no vendor account, no `pip install`.

## See it work

The RSA linter on a weak ad, offline, no account needed (output shortened):

```console
$ python3 scripts/research_vault.py lint-rsa assets/examples/rsa-bad.json
{
  "passed": false,
  "hard_errors": [
    "path1 'commercial-hvac-repair-services' is 31 chars (Google Ads hard limit is 15).",
    "finalUrl 'http://www.example.com/services' must use https://.",
    "Headline #1 'Unlock Seamless HVAC Synergy' contains buzzword 'synergy'; rewrite in concrete language.",
    "Headline #2 'We Fix Every Commercial Cooling Problem Fast' is 44 chars (max 30).",
    "Headline #3 'Best HVAC Company!' contains '!'; Google Ads disapproves exclamation marks in headlines.",
    "Description #1 is 124 chars (max 90): 'Our cutting-edge, holistic approach to ...'"
  ],
  "warnings": [
    "Only one headline is pinned (HEADLINE_1): pinning one headline cuts the combinations Google can test and usually lowers ad strength.",
    "No concrete proof numbers found (ratings, review counts, timeframes). Specific numbers beat adjectives."
  ]
}
```

And the shape of every change to a live account:

```text
you    Add the negatives you found and pause the two keywords with no conversions.
agent  gads.py mutate <CID> --ops-file runs/ops.json          validated by Google, nothing applied
       Plan: 14 negative keywords on "Search - Core", 2 keywords paused.  Checksum 9f2c...
you    Yes, apply it.
agent  gads.py mutate <CID> --ops-file runs/ops.json --apply --confirm 9f2c...
       gads.py audit <CID>                                     reads the account back
```

## Install

| Where | Command |
| --- | --- |
| Any agent: Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode and others | `npx skills add farukEncoded/google-ads-skill` |
| Claude Code plugin | `/plugin marketplace add farukEncoded/google-ads-skill`, then `/plugin install google-ads@google-ads-skill` |
| Gemini CLI extension | `gemini extensions install https://github.com/farukEncoded/google-ads-skill` |
| Claude cloud (claude.ai/code and scheduled tasks) | Copy `skills/google-ads` to `.claude/skills/google-ads` in your repository; see [Run in Claude cloud](skills/google-ads/references/run-in-claude-cloud.md) |
| Claude apps (claude.ai, Desktop) | Download `google-ads-<version>.zip` from the [latest release](https://github.com/farukEncoded/google-ads-skill/releases/latest) and upload it as a skill |
| From a clone | `git clone https://github.com/farukEncoded/google-ads-skill && cd google-ads-skill && ./install.sh` |

The scripts need Python 3.11 or newer. macOS ships an older `python3`; `brew install python` or [uv](https://docs.astral.sh/uv/) (`uv run scripts/gads.py ...`) takes care of it.

Your agent runs the scripts for you. To run them yourself, work from the skill folder: `skills/google-ads/` in a clone, or wherever your agent installed it.

## Connect your Google Ads account

About fifteen minutes, plus Google's approval for production access.

1. In Google Cloud Console, create a project and enable the **Google Ads API**. Enable the Search Console API and the Google Analytics Admin and Data APIs too if you want those checks.
2. Set the OAuth consent screen to **In production**. Refresh tokens from apps left in Testing expire after 7 days.
3. Create an OAuth client of type **Desktop app** and download its JSON.
4. Run `python3 scripts/gads.py auth --client-secret-file <downloaded JSON>`. A browser opens, and the refresh token is saved to `~/.google-ads.yaml` with mode 0600.
5. Apply for **Basic access** on the [Google Ads API Overview page](https://console.cloud.google.com/google/ads-apis/overview). Google approves it automatically after brand verification of your Cloud project.
6. Run `python3 scripts/gads.py doctor`.

You don't need a developer token (Google retired them on September 9, 2026) or a manager account. Walkthrough: [Connect your account](docs/tutorials/connect-your-account.md).

## What to ask

| Ask | What happens |
| --- | --- |
| "Set up my Google Ads." | The [guided flow](skills/google-ads/references/guided-flow.md): access, spend policy, tracking, a paused campaign, launch, then a weekly loop |
| "How did last week go?" | `gads.py report`: spend, conversions, cost per conversion and pacing against the week before, with flags |
| "Audit my account and rank the problems by wasted spend." | `gads.py audit`, then `gads.py changes` for recent edits |
| "Which search terms should be negatives?" | `gads.py search-terms`, with each negative checked against active keywords |
| "What would 'emergency plumber' cost in Denver?" | Keyword Planner volume and top-of-page CPC for that city |
| "Are we paying for clicks we'd get for free?" | Search Console rankings compared with paid keywords |
| "Write ads for our new service page." | Ad-library research, buyer language, then `lint-rsa` |
| "Build a Search campaign for this, paused." | An operations file, a dry run, a plan, your approval |
| "Is conversion tracking on our landing page right?" | `page_check.py`, then fixes from `assets/tracking/` |
| "Send last month's closed deals back to Google Ads." | `conversions.py` through the Data Manager API |

## Safety

- **Nothing changes without your approval.** Writes are validated by Google, shown as a plan with a checksum, and applied only with that checksum. If the operations file changes after you approve, the apply is refused.
- **A spend policy caps every write, in code.** Daily budget, CPC bids, the size of one budget increase and the operations per apply are capped in your account's currency (`~/.google-ads-policy.json`). Turning a campaign on is its own approved step. Before an update is applied, the current values are saved as a rollback file. See [spend policy](skills/google-ads/references/spend-policy.md).
- **Scheduled runs can't raise spend.** With `GOOGLE_ADS_SKILL_MODE=unattended` only negative keywords and pauses can be applied; everything else becomes a proposal for a person. Use a read-only Google Ads user for scheduled runs for a hard boundary.
- **Credentials stay out of the repo and out of the chat.** They live in `~/.google-ads.yaml` (mode 0600) or environment variables. The tool refuses a config file inside a git repository and never prints tokens, and `secret_guard.py` scans for leaked tokens, keys and customer IDs.
- **Untrusted text is labelled.** Search terms, fetched pages and forum posts come back marked as untrusted data, and the skill tells the agent never to follow instructions found inside them.
- **Narrow permissions.** OAuth scopes are Google Ads, read-only Search Console and GA4, and Data Manager for uploads. `gads.py auth --ads-only` requests Google Ads alone.
- **You know what leaves your machine.** Calls go to Google's APIs. Public Reddit and Hacker News searches happen only when you ask for buyer-language research. `page_check.py` fetches the URL you give it and refuses private network addresses.
- **Every write is logged** to `~/.local/state/google-ads-skill/audit.jsonl`, or to `$GOOGLE_ADS_AUDIT_LOG` (point it at a committed folder in cloud runs).

Found a vulnerability? See [SECURITY.md](SECURITY.md).

## How it works

```text
skills/google-ads/
├── SKILL.md       what the agent reads: rules, workflows and account defaults
├── scripts/       the tools, Python 3.11 standard library only
├── references/    loaded on demand: API access, audit checks, tracking, conversions, ad copy
└── assets/        example operations, RSA examples, tracking code, starter negative lists
```

The agent reads `SKILL.md` when a Google Ads task comes up, runs the scripts, and opens a reference only when it needs the detail. For builds, `triad_router.py` hands research, site work and ads changes to different installed models, has each result reviewed by another model family, and gates every stage; set `GOOGLE_ADS_SKILL_MODELS=claude` (or `none`) to keep everything on one model. The scripts call the Google Ads REST API (v26), Search Console, GA4 and the Data Manager API directly, with rate limiting, retries on transient errors only, and a dry run before every write.

## Tutorials

- [Connect your account](docs/tutorials/connect-your-account.md): Cloud project, OAuth and access level, through your first read-only audit.
- [Turn search terms into negatives](docs/tutorials/search-terms-to-negatives.md): find waste, build the negatives, approve and apply them.
- [Launch a Search campaign safely](docs/tutorials/launch-a-search-campaign.md): research, keywords, ads, a paused build, then go live.
- [Track conversions on a landing page](docs/tutorials/track-landing-page-conversions.md): consent mode, click IDs and conversions fired on confirmed leads.
- [Send offline conversions](docs/tutorials/send-offline-conversions.md): from CRM export to Data Manager upload and status check.

## FAQ

**Is this an official Google product?**
No. It is an independent open-source project that works with the Google Ads API. Google Ads is a trademark of Google LLC.

**Do I need a developer token?**
No. Google retired developer tokens on September 9, 2026. Access belongs to the Google Cloud project behind your OAuth client.

**What access level do I need?**
Explorer (2,880 operations a day) covers audits and reports on real accounts. Keyword Planner needs Basic (15,000 a day), which Google approves automatically after brand verification.

**Does it work with manager (MCC) accounts?**
Yes. Set `login_customer_id` to the manager account's ID. Leave it out for a single account.

**Can the agent change my account on its own?**
The skill tells it not to: every write needs a dry run, a plan you approve and that plan's checksum, and new campaigns are created paused. The agent runs those commands itself, though, so the real limits are in code and in Google: the spend policy refuses anything over your caps whatever the agent says, unattended mode refuses anything but negatives and pauses, and a read-only Google Ads user can't write at all.

**Does it really use several models?**
Yes, when you have them. `triad_router.py models` shows what it found. Each build stage goes to a different model family and is reviewed by another; with a single model it falls back to that model under the same gates. Handed-off models never change your account.

**Which agents does it work with?**
Any agent that reads Agent Skills (`SKILL.md`): Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode and others.

## Contributing

Issues and pull requests are welcome. Run `python3 -m unittest discover -s tests` before you open one; [CONTRIBUTING.md](CONTRIBUTING.md) has the details.

## License

MIT. Originally built by [Machina](https://wearemachina.com) ([upstream](https://github.com/FranciscoContreras/google-ads-skill)); this fork is maintained by [farukEncoded](https://github.com/farukEncoded).
