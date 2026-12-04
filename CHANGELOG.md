# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [1.2.0] - 2026-12-04 (fork: farukEncoded/google-ads-skill)

Based on an audit of 1.1.0: [docs/fork-audit.md](docs/fork-audit.md).

### Added

- **Spend policy** (`scripts/policy.py`, `~/.google-ads-policy.json` or `$GOOGLE_ADS_POLICY_FILE`). It is checked on every `mutate` dry run and apply. It caps the daily budget, CPC bids (anywhere in an operation), the size of a budget increase (the current amount is read first) and the operations per apply. It can also block remove operations. Caps are written in the account's currency and refused if the account bills in another one. A bad or missing named policy fails closed. The dry-run plan carries the verdict in `plan.policy`. `gads.py policy` and `policy.py show|init` show or create the policy.
- **Unattended mode** (`GOOGLE_ADS_SKILL_MODE=unattended`) for scheduled runs. Only operation kinds listed in `unattended_allow` can be applied; by default those are negative keywords and pauses. Offline conversion uploads need `conversions.upload` in that list.
- **Rollback snapshot.** Before an apply that updates anything, the current values of every updated field are read and saved as `<ops file>.rollback.json`, ready for the same dry run and approval. `--no-rollback-snapshot` skips it.
- **`gads.py report`.** Spend, clicks, CTR, CPC, conversions, cost per conversion, impression share lost to budget and rank, and budget pacing per campaign, in the account's currency, against the previous period, with flags.
- **`gads.py build-search` / `search_builder.py`.** Turns a short spec into one atomic, paused Search campaign build (budget, campaign, locations, negatives, ad groups, keywords, RSAs) with local validation. Example: `assets/search-campaign.spec.example.json`.
- **Locale settings.** `phone_country_code`, `default_geo` and `default_language`, set in the config or as `GOOGLE_ADS_*` variables.
- **Durable state for cloud runs.** `GOOGLE_ADS_AUDIT_LOG`. Relative paths resolve from the repository root, or from `GOOGLE_ADS_WORKSPACE`.
- **New references:** `guided-flow.md` (set up, track, optimise), `spend-policy.md` and `run-in-claude-cloud.md` (environments, network access, scheduled-task prompts).

### Changed

- Turning a campaign on with an update now needs `--allow-enabled`, the same as creating one enabled.
- `gads.py offline-upload --apply` now needs `--confirm <checksum>` from its dry run.
- Money fields no longer claim USD. `top_of_page_cpc_low/high`, `recommended_max_cpc_cap` and `cost` are in the account's currency, and outputs carry `currency`. Keyword Planner output is now `{currency, geo_target_constants, language_constant, results}`.
- **Phone numbers:** numbers without a `+` use the configured country code. Before, any 10-digit number became `+1`, so Indian mobiles were hashed as US numbers. The North American default stays when no country code is set.
- The legacy offline upload no longer defaults to `USD` and a value of 150. A value needs an explicit currency.
- The access-token cache is tied to the OAuth client and refresh token that minted it.
- Plan lines label negative keywords as negative.
- File-mode assertions in the tests are skipped on Windows, which has no POSIX modes.

## [1.1.0] - 2026-11-30

### Added

- Multi-model builds by default. `triad_router.py` detects Claude Code, Codex, Gemini CLI and Antigravity (`models`), gives research, site and tracking work, and ads changes to different model families, and assigns each stage a reviewer from another family. `handoff --run` starts the assigned model headless with its sandbox and approvals on; a missing or failing model falls back to the base model (exit 10). In multi mode every gate needs an approved review from a different family.
- `GOOGLE_ADS_SKILL_MODELS` and `--models` limit which models are used; `none` forces the base model alone.

### Changed

- `plan` defaults to `--mode auto` (multi-model when two or more families are available, otherwise the base model). `triad` remains an alias of `multi`.
- GitHub Actions bumped to checkout v7.0.1, setup-python v7.1.0 and ruff-action v4.1.0; Dependabot now groups action updates into one weekly pull request.

## [1.0.0] - 2026-11-29

First release as `google-ads-skill` (previously `ad-ex-machina`).

### Added

- Agent Skills layout in `skills/google-ads/`, a Claude Code plugin marketplace, a Gemini CLI extension manifest, `npx skills add` support, and `install.sh` for clones.
- `gads.py auth`: browser sign-in with a loopback redirect and PKCE that saves the refresh token to `~/.google-ads.yaml` with mode 0600. One token covers Google Ads, read-only Search Console and GA4, and the Data Manager API.
- Propose and confirm for every write: `gads.py mutate` validates with Google and prints a plan and checksum, applies only with `--apply --confirm <checksum>`, and refuses to create an enabled campaign without `--allow-enabled`.
- A local audit log of every dry run and change, with Google request IDs, at `~/.local/state/google-ads-skill/audit.jsonl`.
- `gads.py changes` for the last 30 days of change history.
- Audit checks for broad match outside Smart Bidding, RSA coverage, AI Max status and search terms, Performance Max asset group strength, recommendation auto-apply, call-only ads before their February 2027 shutdown, and offline upload health. Each check runs on its own and cites a Google source.
- `page_check.py`: a landing-page tracking checker for the Google tag, consent-mode order, conversion setup and timing, click-ID capture, call tracking and tag loading, with private-address blocking.
- `conversions.py`: offline conversion uploads through the Data Manager API, with local checks, hashing, consent handling, validate-only by default, a request ledger and status lookups.
- Copyable tracking code in `assets/tracking/` for plain HTML and the Next.js App Router, plus a lead schema for CRMs.
- `lint-rsa` accepts one spec, a list of specs or a mutate file, with good and bad example ads.
- Five tutorials in `docs/tutorials/`.
- CI on Python 3.11 to 3.14 with pinned actions, Dependabot, issue and pull request templates, and a release workflow that attaches `google-ads-<version>.zip` for the Claude apps.

### Changed

- Developer tokens are no longer required or sent. Google retired them on 2026-09-09; access now follows the Google Cloud project of the OAuth client.
- Setup follows Google's Cloud Console access flow (Test, Explorer, Basic, Standard), including Explorer's Keyword Planner restriction.
- The Google Ads API version is pinned to v26, with a fallback when a pinned version is sunset.
- Retries follow Google's rules: transient errors and short rate limits are retried, a spent daily quota is not, and a live write is never retried after a network error.
- Search terms and other third-party text come back marked as untrusted data.
- GA4 funnel event names are flags, and an event the property never records is reported as `not_tracked` instead of zero.
- Review gates default to solo mode and use plain names.
- Python 3.11 is the minimum version.

### Removed

- The Basic access application template, which targeted a Google form retired on 2026-09-09.
- Manual language targeting from the example campaign, which Google no longer supports on Search campaigns.
- Agency-specific examples and unsourced claims about vendor standards.
