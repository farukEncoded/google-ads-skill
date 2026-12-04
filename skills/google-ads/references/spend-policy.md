# Spend policy and unattended mode

The checksum proves that the plan the user approved is the plan that runs. The spend policy limits what any plan can do. It is checked in code (`scripts/policy.py`) on every `gads.py mutate` dry run and apply. Text in a prompt cannot change it.

## The file

The policy file is looked up in this order:

1. `$GOOGLE_ADS_POLICY_FILE`
2. `policy_file:` in the credential config
3. `~/.google-ads-policy.json`

If the file is missing, the built-in defaults apply: no caps. A file that is named but missing, unreadable, or has unknown keys or invalid values stops every write. The policy fails closed.

```json
{
  "account_currency": "INR",
  "max_daily_budget": 3000,
  "max_budget_increase_pct": 30,
  "max_cpc_bid": 120,
  "max_operations_per_apply": 200,
  "allow_remove": false,
  "unattended_allow": [
    "campaign_criterion.create.negative_keyword",
    "ad_group_criterion.create.negative_keyword",
    "shared_criterion.create.negative_keyword",
    "campaign.update.pause",
    "ad_group.update.pause",
    "ad_group_criterion.update.pause",
    "ad_group_ad.update.pause"
  ]
}
```

| Key | Effect |
| --- | --- |
| `account_currency` | The currency the caps are written in. If the account bills in another currency, every write is refused (`currency_mismatch`). If the currency cannot be read, caps are not trusted (`currency_unknown`). |
| `max_daily_budget` | Caps `amountMicros` on every budget create or update. Total (campaign-length) budgets always need a person. |
| `max_budget_increase_pct` | Caps one budget update against the current amount, which is read from the account first. If the current amount cannot be read, the update is refused. |
| `max_cpc_bid` | Caps every `cpcBidMicros` and `cpcBidCeilingMicros` anywhere in an operation: ad group and keyword bids, Maximize clicks ceilings and portfolio strategies. |
| `max_operations_per_apply` | Caps the size of one apply. |
| `allow_remove` | Set to `false` to block every remove operation. Pausing stays possible. |
| `unattended_allow` | The operation kinds an unattended run may apply (see below). |

`python3 scripts/policy.py init ...` prints a starting file. `python3 scripts/gads.py policy` shows the policy in force and where it came from.

## Operation kinds

Kinds follow the pattern `<resource>.<create|update|remove>[.<qualifier>]`. The qualifier is one of:

- `negative_keyword`: a criterion create with `negative: true` or a shared-set keyword
- `pause`: an update whose only field is `status: PAUSED`
- `enable`: an update that sets `status: ENABLED`

Examples: `campaign_budget.update`, `campaign.update.enable`, `ad_group_ad.create`.

## Unattended mode

Set `GOOGLE_ADS_SKILL_MODE=unattended` in the environment of every scheduled task. In this mode:

- any operation whose kind is not in `unattended_allow` makes the apply fail, including `--allow-enabled`
- `conversions.py upload --send` and `gads.py offline-upload --apply` need `conversions.upload` in `unattended_allow`

A run that finds work it may not apply writes the operations file and its dry-run plan into the repository and opens a pull request or issue for a person.

## What the policy cannot do

The policy runs inside the same machine as the model. A model that ignores the skill's rules could still call the API another way. For a hard boundary, use Google's own permissions:

- **Scheduled runs:** sign in with a Google Ads user that has **Read only** access. The API then refuses every write, whatever the model does.
- **Interactive runs:** a **Standard** user (not Admin), so account access, billing and user management stay with the owner.
- **Account-level budget:** set an account budget (budget order) or a monthly spend limit in Google Ads billing as the last line of defence.
