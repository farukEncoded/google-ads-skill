# Audit of google-ads-skill 1.1.0 (fork base)

Audited on 2026-12-04, at upstream commit `7015870`
([FranciscoContreras/google-ads-skill](https://github.com/FranciscoContreras/google-ads-skill)).
The audit covered every script, the tests, the manifests, the docs and CI.

## What it is

The skill drives Google Ads from any coding agent through Python scripts that use only the standard library.

| Script | Purpose |
| --- | --- |
| `gads.py` | Calls the Google Ads REST API directly: GAQL reads, audits, search terms, Keyword Planner, mutate, change history. |
| `conversions.py` | Sends offline conversions through the Data Manager API. |
| `page_check.py` | Checks landing-page tracking. |
| `gsuite_telemetry.py` | Reads Search Console and GA4. |
| `research_vault.py` | Builds ad-library links, mines forum language and lints RSAs. |
| `triad_router.py` | Gates work between models. |
| `secret_guard.py` | Scans for leaked credentials. |
| `self_improve.py` | Records lessons from real accounts. |

The scripts have no MCP server and no dependencies. They are packaged as a Claude Code plugin, a Gemini extension and an Agent Skill.

## Verdict

The base is solid and worth building on. The engineering is careful:

- Retries follow Google's rules, and a network error during a live write is never retried.
- Writes go through a dry run plus checksum, and new campaigns are created PAUSED.
- An audit log is kept, credentials are refused inside a git tree, and third-party text is marked untrusted.
- Rate limiting persists across runs.
- The test suite is offline: 171 tests.

It is not yet safe to run unattended, and it assumes a US account. Both matter for running it in a client's cloud.

## Test and tooling results

- `python -m unittest discover -s tests`: 171 tests, 170 pass. The one failure (`test_config_write_is_0600_and_created_from_example`) only happens on Windows, which has no POSIX file modes. Linux CI and Claude cloud run Linux.
- `secret_guard.py .`: clean.
- The repository is 4 days old, has 6 commits and 1 star, and has one author.

## Findings

Ordered by severity.

### Critical for unattended or cloud use

1. **No spend limits.** `mutate --apply` accepts any budget, bid or status change once the checksum matches. The model runs both the dry run and the apply, so in a scheduled cloud run (no approval prompts) the only safeguard is the model's own judgement. Nothing caps the daily budget, limits the size of a budget increase, or blocks enabling a campaign through an `update`. `--allow-enabled` only covers campaign `create`.
2. **No unattended mode.** Nothing separates "a person is approving in chat" from "a scheduled run with nobody watching".
3. **The audit log and rate-limit state are lost in the cloud.** They are written to `~/.local/state` and `~/.cache`, which disappear when the cloud session ends. Only a CLI flag can move the audit log; no environment variable does.

### Wrong for non-US accounts (this fork's first client is in India)

4. **Phone numbers are normalised as US numbers.** `normalize_phone_e164` turns any 10-digit number into `+1…`. An Indian mobile such as `98xxxxxxxx` becomes a US number, so enhanced-conversion and Data Manager phone matches silently fail. This affects `gads.py offline-upload` and `conversions.py`.
5. **Money is labelled USD.** Keyword Planner and search-term output use keys like `top_of_page_cpc_low_usd` and `cost_usd` whatever the account currency is. An INR account reads as USD. The mutate plan prints budgets as `amount=…/day` with no currency.
6. **US defaults.** Keyword Planner defaults to geo `2840` (US). The legacy offline upload defaults to `currency: USD` and `value: 150`. Report dates use the machine's local date rather than the account's time zone.

### Gaps in the guided experience

7. **No performance report.** Tracking means writing raw GAQL through `query`. There is no command for spend, conversions, CPA and budget pacing by campaign.
8. **Campaign builds are hand-written MutateOperation JSON.** This is error-prone: temporary IDs, micros, enums. There is an example file but no builder that takes a short spec.
9. **No rollback.** Updates do not record the previous values, so a bad change cannot be undone by a command.
10. **No guidance for running in Claude cloud.** Nothing covers credentials as environment secrets, enabling the plugin for a repository, or the prompts for scheduled tasks.

### Minor

11. The access-token cache is a single file that is not keyed by OAuth client, so switching between configs can reuse the wrong token until it expires.
12. `gads.py offline-upload --apply` and `conversions.py upload --send` write live data with no checksum confirmation, unlike `mutate`.
13. `triad_router.py` sends work to other CLIs (`claude --permission-mode acceptEdits`, `gemini --approval-mode auto_edit`, `codex --sandbox workspace-write`). The rule "never apply live writes" is a prompt instruction, not a technical block. In the client's cloud only Claude is present, so it runs solo, but spend limits enforced in code (finding 1) are the real fix.
14. The 0600 file-mode test fails on Windows (see above).

## What this fork changes

See CHANGELOG `[1.2.0]`.

- **Spend policy** (`policy.json`), enforced in code on every dry run and apply:
  - INR (or any currency) caps on daily budgets
  - a maximum percentage increase per budget change
  - a maximum number of operations per apply
  - remove operations and enabling campaigns are blocked unless the policy allows them
- **Unattended mode** (`GOOGLE_ADS_SKILL_MODE=unattended`): the only writes allowed are the safe ones named in the policy (by default, adding negative keywords and pausing).
- **Locale settings**: phone country code, account currency in output, default geo and language.
- **Durable audit log**: `GOOGLE_ADS_AUDIT_LOG` and `GOOGLE_ADS_STATE_DIR` can point at a committed ops folder.
- **Rollback snapshot**: the previous values of updated budgets and campaigns are saved before an apply.
- **`report` command**: spend, clicks, conversions, CPA and budget pacing per campaign, in the account's currency.
- **`build-search` command**: turns a short campaign spec into paused MutateOperations.
- **Guided flow** in SKILL.md (set up, track, optimise) and a Claude cloud guide (`skills/google-ads/references/run-in-claude-cloud.md`).
