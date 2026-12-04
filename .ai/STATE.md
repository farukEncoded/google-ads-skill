# State — google-ads-skill (fork)
Updated: 2026-12-04 by claude-desktop/opus-5.5
Active: none
## Goal
Guided, guarded Google Ads skill for Claude (set up, track, optimise) that is safe to run in a client's Claude cloud, including scheduled runs.
## Status
- done: audit of upstream 1.1.0 (docs/fork-audit.md)
- done: 1.2.0 spend policy, unattended mode, rollback snapshot, report, build-search, locale fixes, cloud guide (T-001)
- not done: live test against a Google Ads test account; nothing has called the real API yet
## Next
1. Live smoke test on a Google Ads test account (doctor, report, build-search, mutate dry run, apply, rollback)
2. Confirm in a claude.ai/code session that *.googleapis.com is reachable on the default network level
3. Cut a v1.2.0 release (release.yml builds the skill zip)
4. Offer the guardrail and locale fixes upstream as small PRs
5. Ideas: call assets/sitelinks in build-search, GTM/GA4 conversion setup helpers, account-timezone dates in report
## Blockers / open questions
- Which Google Ads user role the client grants for scheduled runs (Read only recommended)
## Key paths & commands
- Skill: skills/google-ads/ (SKILL.md, scripts/, references/)
- Tests: python3 -m unittest discover -s tests ; lint: uvx ruff check . && uvx ruff format --check .
- Remotes: origin = farukEncoded fork, upstream = FranciscoContreras
