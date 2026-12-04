# Decisions
Active: D-001 fork upstream skill · D-002 spend policy in code · D-003 unattended allow-list · D-004 skill copied into repo for cloud

## D-001 Build on FranciscoContreras/google-ads-skill as a fork — active
2026-12-04 · claude-desktop/opus-5.5 · task: T-001
Decision: fork instead of writing from scratch. Why: stdlib-only, dry-run + checksum writes, 171 offline tests, current with the 2026 API changes. Rejected: official googleads/google-ads-mcp (no campaign writes yet), hosted connectors (not open, data leaves the client).

## D-002 Spend limits live in code (policy.py), not in the prompt — active
2026-12-04 · claude-desktop/opus-5.5 · depends on: D-001 · task: T-001
Decision: every mutate dry run and apply is checked against a JSON policy (caps in account currency); violations refuse the apply; named policy that is missing or invalid fails closed. Why: the model runs both dry run and apply, so a prompt rule is not a limit. Rejected: an MCP server with server-side caps (more infra for one advertiser; can come later).

## D-003 Unattended runs may only apply an allow-list (negatives, pauses) — active
2026-12-04 · claude-desktop/opus-5.5 · depends on: D-002 · task: T-001
Decision: GOOGLE_ADS_SKILL_MODE=unattended restricts applies to unattended_allow; docs recommend a Read only Google Ads user for scheduled runs as the hard boundary. Why: scheduled cloud runs have no approval prompts.

## D-004 For Claude cloud, copy the skill into the ops repo's .claude/skills — active
2026-12-04 · claude-desktop/opus-5.5 · task: T-001
Decision: recommend .claude/skills/google-ads in the repo (or the claude.ai plugin), credentials as environment variables. Why: cloud sessions load .claude/skills from the repo; extraKnownMarketplaces in repo settings are not loaded in Anthropic-hosted environments; network secrets don't fit the OAuth refresh flow.
