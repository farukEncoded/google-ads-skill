# Run in Claude cloud (Claude Code on the web and scheduled tasks)

This guide sets the skill up so an advertiser can run their Google Ads from Claude at claude.ai/code, both by talking to it and on a schedule.

## 1. The ops repository

Use a private GitHub repository for the ads work. It can be the website's own repository. It holds:

```text
.claude/skills/google-ads/   this skill, copied from skills/google-ads (cloud sessions load .claude/skills from the repo)
ads/policy.json              the spend policy (reviewed like code)
ads/specs/                   campaign specs
ads/runs/                    operation files, dry-run plans, rollback files
ads/reports/                 weekly reports written by scheduled runs
ads/audit.jsonl              the audit log (committed, so it survives the session)
```

There are two ways to load the skill in a cloud session:

1. **Copy the skill into the repository** under `.claude/skills/google-ads/`. To update it, copy the newer version and commit.
2. **Add the plugin to the claude.ai account** (claude.ai/customize/plugins). Plugins installed only on a laptop don't carry over to cloud sessions.

Don't commit credentials. `secret_guard.py` blocks credential files inside a git tree, and the credentials live in the environment (below).

## 2. The cloud environment

At claude.ai/code, open the environment settings.

- **Network access:** the default *Limited* level with package managers allowed covers `*.googleapis.com`. If calls fail with a network error, add these under *Allowed domains*:
  - `googleads.googleapis.com`
  - `oauth2.googleapis.com`
  - `datamanager.googleapis.com`
  - `searchconsole.googleapis.com`
  - `analyticsdata.googleapis.com`
  - `analyticsadmin.googleapis.com`
- **Environment variables** (one `KEY=value` per line):

  ```text
  GOOGLE_ADS_CLIENT_ID=...
  GOOGLE_ADS_CLIENT_SECRET=...
  GOOGLE_ADS_REFRESH_TOKEN=...
  GOOGLE_ADS_LOGIN_CUSTOMER_ID=        (only through a manager account)
  GOOGLE_ADS_POLICY_FILE=ads/policy.json
  GOOGLE_ADS_AUDIT_LOG=ads/audit.jsonl
  GOOGLE_ADS_PHONE_COUNTRY_CODE=91
  GOOGLE_ADS_DEFAULT_GEO=2356
  ```

  Anyone who can use the environment can read these values. Keep the environment to the advertiser's own people.

  Relative paths in `GOOGLE_ADS_POLICY_FILE` and `GOOGLE_ADS_AUDIT_LOG` resolve against the repository root, found by walking up from the current directory to the folder that holds `.git`. With the skill installed as a plugin outside the repository, set `GOOGLE_ADS_WORKSPACE` to the repository's absolute path, or run the scripts from the repository root, for example `python3 .claude/skills/google-ads/scripts/gads.py report <CID>`.

- **Create the refresh token once, on a laptop:** `python3 scripts/gads.py auth --client-secret-file ...`. Then copy the three values from `~/.google-ads.yaml` into the environment. Set the OAuth consent screen to *In production*; while it is in Testing, tokens expire after 7 days.
- **Two environments:**
  - *Ads (interactive)*: the token of a Google Ads user with Standard access.
  - *Ads (scheduled)*: the token of a **Read only** user, plus `GOOGLE_ADS_SKILL_MODE=unattended`.

  Scheduled runs then cannot change spend even if something goes wrong.

## 3. Interactive use

Open a session on the ops repository in the *Ads (interactive)* environment and ask, for example, "Set up my Google Ads" or "How did last week go?". The skill follows [guided-flow.md](guided-flow.md). Each change is a dry run, a plan in plain words, the user's yes, then the apply. Commit the operations file, the rollback file and the audit log after each apply.

## 4. Scheduled tasks

Create these at claude.ai/code/routines (or with `/schedule`) on the ops repository and the *Ads (scheduled)* environment. Runs can be hourly at most and start from the default branch. Pick an odd minute such as 9:07.

**Daily check (every day 9:07 IST):**

> Use the google-ads skill. Run `gads.py report <CID> --days 1` and `--days 7`. If any campaign is flagged (spend with no conversions, cost per conversion up 30%+, budget-limited, disapproved ads in `gads.py audit`), write `ads/reports/<date>-daily.md` with the numbers and what you propose, open a pull request titled "Ads check <date>", and stop. Do not apply any change.

**Weekly optimisation proposal (Mondays 9:37 IST):**

> Use the google-ads skill. Run the weekly report, the audit and `search-terms --days 14`. Write proposed negatives, pauses and ad fixes as operation files in `ads/runs/<date>/`. Run the dry run of each and save the plan output next to it, then write `ads/reports/<date>-weekly.md` that explains each proposal with numbers. Open a pull request. Do not apply anything; a person applies approved files in an interactive session.

**Optional, if the policy allows it:** a nightly upload of qualified leads with `conversions.py upload --send`. This needs `conversions.upload` in `unattended_allow` and a token that can write.

A person then reviews the pull request. The approved operation files are applied in an interactive session through the normal dry run and approval.

## 5. Checklist

- [ ] Policy committed at `ads/policy.json`, with caps agreed with the advertiser
- [ ] Interactive and scheduled environments separate; the scheduled one is read only and unattended
- [ ] Network access reaches the Google APIs (`gads.py doctor` works in a cloud session)
- [ ] Audit log path set and committed after each session
- [ ] Account-level spend limit set in Google Ads billing as the last safeguard
