# Guided flow: set up, track, optimise

Use this when someone wants Claude to "run Google Ads" for them, whether they're new to it or not. Ask one question at a time, show what you found before asking the next one, and keep every write on the dry run, checksum and approval path. Skip any step that is already done, and say so.

## Stage 1. Access (once)

1. Run `python3 scripts/gads.py doctor`. If it fails, take the user through `gads.py onboarding`:
   - a Google Cloud project with the Google Ads API enabled
   - the OAuth consent screen set to In production
   - a Desktop OAuth client, then `gads.py auth`
2. Ask which account to work on. `doctor` lists the accessible customer IDs; through a manager account use `gads.py accounts`.
3. Check the access level. Explorer can't use Keyword Planner. If keyword research is wanted, apply for Basic after brand verification ([api-access-and-rate-limits.md](api-access-and-rate-limits.md)).
4. Locale. Read the account currency and time zone with `gads.py report <CID> --days 7`. Set these in `~/.google-ads.yaml` or the environment:
   - `phone_country_code` (for example `91`)
   - `default_geo` (for example `2356`)
   - `default_language` (for example `1000`)

## Stage 2. Spend policy (once, before any write)

Ask:

- What is the most you are willing to spend on one campaign per day?
- What is the highest cost per click you'll accept?
- How large can a single budget increase be?

Write the policy:

```bash
python3 scripts/policy.py init --currency INR --max-daily-budget 3000 --max-cpc 120 --max-increase-pct 30 > ~/.google-ads-policy.json
python3 scripts/gads.py policy
```

Read the result back to the user. The policy is a hard ceiling that Claude cannot override. Only the user changes it, by editing the file. Details: [spend-policy.md](spend-policy.md).

## Stage 3. Tracking before traffic

1. Find what counts as a lead (form submit, call, WhatsApp) and which conversion actions exist. Run `gads.py audit <CID>` and read the conversion checks first.
2. Run `python3 scripts/page_check.py <landing page URL>` on every page the ads will point to. Fix what fails, starting from `assets/tracking/` (consent default first, click IDs saved with the lead, conversion fired after the server confirms).
3. Change the website through the user's repository: a branch and a pull request, never a push to the default branch. Re-run `page_check.py` on the preview URL.
4. If leads are qualified later (in a CRM or a sheet), plan offline conversions with `conversions.py` ([offline-conversions.md](offline-conversions.md)).

Don't launch traffic to a page whose conversion tracking fails. Say why: the bidding would learn from nothing.

## Stage 4. Build the first campaign (paused)

1. Ask about the offer, the cities or areas served, the target cost per lead and who to keep out (jobs, students, free seekers, existing-customer logins).
2. Research:
   - `gads.py keyword-planner` for volumes and top-of-page CPC (needs Basic)
   - `gsuite_telemetry.py gsc-organic-moat` for what the site already wins organically
   - `research_vault.py ad-libraries` for competitor ads
3. Size the budget from the CPC range and the target cost per lead. Show the arithmetic and keep it under the policy cap.
4. Write the spec, starting from [../assets/search-campaign.spec.example.json](../assets/search-campaign.spec.example.json). Use exact and phrase match with a CPC ceiling until the account has steady conversions.
5. Build and check:

   ```bash
   python3 scripts/gads.py build-search <CID> --spec runs/spec.json --out runs/build.ops.json
   python3 scripts/research_vault.py lint-rsa runs/build.ops.json
   python3 scripts/gads.py mutate <CID> --ops-file runs/build.ops.json
   ```

6. Explain the plan in plain words, including the policy verdict, and ask for approval. Then apply with `--apply --confirm <checksum>`. The campaign is created paused.

## Stage 5. Launch (its own yes)

Before turning the campaign on, check three things:

- tracking passes
- the ads are approved (`gads.py audit` finds no disapproved ads)
- the user agrees to the daily spend

Then write a one-operation file that sets the campaign's status to ENABLED, run the dry run, and apply with `--allow-enabled` after the yes.

## Stage 6. Track (every week, or on a schedule)

Run `python3 scripts/gads.py report <CID> --days 7` and lead with its flags:

- spend with no conversions
- impression share lost to budget or to rank
- budget under-used
- cost per conversion rising

Compare against the period before. Conversions arrive late, so treat the last two or three days as incomplete.

## Stage 7. Optimise (a loop, one change set at a time)

1. **Search terms:** `gads.py search-terms <CID> --days 14`. Propose negatives and check each one against the active keywords.
2. **Waste:** pause keywords or ad groups that have spent about two times the target cost per lead with no conversion.
3. **Ads:** replace ads with POOR strength, add headlines with proof, and keep `lint-rsa` passing.
4. **Budget:** move budget toward campaigns that lose impression share to budget at an acceptable cost per lead. Stay inside the policy increase cap; larger moves happen over several weeks.
5. **Bidding:** after about 15 or more primary conversions a month, consider Maximize conversions or Target CPA, and say that the learning period costs data.

Each loop is one dry run, one approval and one apply. Afterwards, save the rollback file path. Run `gads.py changes <CID> --days 7` to confirm what happened, including any changes made outside the tool.
