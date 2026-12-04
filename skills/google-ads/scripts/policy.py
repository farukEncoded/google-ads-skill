#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""policy.py - the spend policy every Google Ads write is checked against.

The dry run and checksum path proves that the plan the user saw is the plan that runs.
It does not limit what the plan does. This module does that, in code, so a model cannot
talk its way past it:

  * caps in the account's own currency: daily budget, CPC bids, budget increase per change
  * a maximum number of operations per apply
  * remove operations blocked unless the policy allows them
  * unattended mode (GOOGLE_ADS_SKILL_MODE=unattended, for scheduled cloud runs): only the
    operation kinds listed in `unattended_allow` may be applied; by default that is adding
    negative keywords and pausing. Nothing that can raise spend runs without a person.

The policy file is JSON: $GOOGLE_ADS_POLICY_FILE, else `policy_file` in the credential
config, else ~/.google-ads-policy.json. With no file the built-in defaults apply: no caps
in attended mode, the default allow-list in unattended mode. A file that cannot be read or
that carries unknown keys or bad values is an error: the policy fails closed.

    python3 scripts/policy.py show          print the policy in force and where it came from
    python3 scripts/policy.py init --currency INR --max-daily-budget 3000 --max-cpc 80 > ~/.google-ads-policy.json

Zero third-party dependencies (Python 3.11+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

ENV_POLICY = "GOOGLE_ADS_POLICY_FILE"
ENV_MODE = "GOOGLE_ADS_SKILL_MODE"
MICROS = 1_000_000

DEFAULT_UNATTENDED_ALLOW = [
    "campaign_criterion.create.negative_keyword",
    "ad_group_criterion.create.negative_keyword",
    "shared_criterion.create.negative_keyword",
    "campaign.update.pause",
    "ad_group.update.pause",
    "ad_group_criterion.update.pause",
    "ad_group_ad.update.pause",
]

DEFAULTS: dict[str, Any] = {
    "account_currency": None,  # ISO 4217 code the caps are written in; a different account currency is refused
    "max_daily_budget": None,  # cap on any campaign budget amount, in account currency units
    "max_budget_increase_pct": None,  # cap on one budget update, as a percentage of the current amount
    "max_cpc_bid": None,  # cap on cpcBidMicros and cpcBidCeilingMicros anywhere in an operation
    "max_operations_per_apply": None,  # cap on the operations in one apply
    "allow_remove": True,  # false blocks every remove operation
    "unattended_allow": DEFAULT_UNATTENDED_ALLOW,  # operation kinds an unattended run may apply
}
NUMERIC_KEYS = ("max_daily_budget", "max_budget_increase_pct", "max_cpc_bid", "max_operations_per_apply")
BID_KEYS = ("cpcBidMicros", "cpcBidCeilingMicros")


class PolicyError(RuntimeError):
    pass


def unattended() -> bool:
    return os.environ.get(ENV_MODE, "").strip().lower() == "unattended"


def mode_name() -> str:
    return "unattended" if unattended() else "attended"


def workspace_root() -> Path:
    """$GOOGLE_ADS_WORKSPACE, else the Git work tree around the current directory, else the current directory."""
    env = os.environ.get("GOOGLE_ADS_WORKSPACE", "").strip()
    if env:
        return Path(env).expanduser()
    here = Path.cwd().resolve()
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    return here


def workspace_path(value: str) -> Path:
    """A path from the environment or config. Relative paths are taken from the workspace (repository) root, so
    `ads/policy.json` means the same file whether a script runs from the repo root or from the skill folder."""
    p = Path(value).expanduser()
    return p if p.is_absolute() else workspace_root() / p


def policy_path(cfg: dict[str, str] | None = None) -> Path:
    env = os.environ.get(ENV_POLICY, "").strip()
    if env:
        return workspace_path(env)
    if cfg and cfg.get("policy_file"):
        return workspace_path(cfg["policy_file"])
    return Path.home() / ".google-ads-policy.json"


def validate_policy(raw: Any, source: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PolicyError(f"{source}: the policy must be a JSON object.")
    unknown = sorted(set(raw) - set(DEFAULTS) - {"$comment", "notes"})
    if unknown:
        raise PolicyError(f"{source}: unknown policy key(s) {', '.join(unknown)}. Known: {', '.join(DEFAULTS)}.")
    pol = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    for key in NUMERIC_KEYS:
        val = pol[key]
        if val is None:
            continue
        if isinstance(val, bool) or not isinstance(val, int | float) or val <= 0:
            raise PolicyError(f"{source}: {key} must be a positive number or null (got {val!r}).")
    cur = pol["account_currency"]
    if cur is not None and (not isinstance(cur, str) or not re.fullmatch(r"[A-Za-z]{3}", cur)):
        raise PolicyError(f"{source}: account_currency must be a 3-letter ISO 4217 code such as INR.")
    if cur:
        pol["account_currency"] = cur.upper()
    if not isinstance(pol["allow_remove"], bool):
        raise PolicyError(f"{source}: allow_remove must be true or false.")
    allow = pol["unattended_allow"]
    if not isinstance(allow, list) or not all(isinstance(a, str) for a in allow):
        raise PolicyError(f"{source}: unattended_allow must be a list of operation kinds.")
    return pol


def load_policy(cfg: dict[str, str] | None = None) -> dict[str, Any]:
    """The policy in force, with `_source` naming where it came from."""
    path = policy_path(cfg)
    if not path.exists():
        explicit = bool(os.environ.get(ENV_POLICY, "").strip() or (cfg or {}).get("policy_file"))
        if explicit:
            raise PolicyError(f"The policy file {path} does not exist (named by {ENV_POLICY} or policy_file).")
        return {**DEFAULTS, "_source": "built-in defaults (no caps; unattended runs use the default allow-list)"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"Cannot read the policy file {path}: {exc}") from None
    return {**validate_policy(raw, str(path)), "_source": str(path)}


# ---------------------------------------------------------------- operation kinds


def split_operation(op: dict[str, Any]) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    """(resource, op_type, body, wrapper) from {"campaignOperation": {"update": {...}, "updateMask": "..."}}."""
    for key, value in op.items():
        if key.endswith("Operation") and isinstance(value, dict):
            resource = re.sub(r"(?<!^)(?=[A-Z])", "_", key[: -len("Operation")]).lower()
            for op_type in ("create", "update", "remove"):
                if op_type in value:
                    body = value[op_type] if isinstance(value[op_type], dict) else {}
                    return resource, op_type, body, value
    return "unknown", "unknown", {}, {}


def leaf_paths(body: dict[str, Any], prefix: str = "") -> list[str]:
    paths: list[str] = []
    for key, val in body.items():
        if not prefix and key == "resourceName":
            continue
        path = f"{prefix}{key}"
        if isinstance(val, dict) and val:
            paths.extend(leaf_paths(val, path + "."))
        else:
            paths.append(path)
    return paths


def update_mask(wrapper: dict[str, Any], body: dict[str, Any]) -> list[str]:
    mask = wrapper.get("updateMask")
    if isinstance(mask, str) and mask.strip():
        return [p.strip() for p in mask.split(",") if p.strip()]
    return leaf_paths(body)


def operation_kind(op: dict[str, Any]) -> str:
    """A stable name for what an operation does, e.g. `campaign.update.pause` or `ad_group.create`."""
    resource, op_type, body, wrapper = split_operation(op)
    if op_type == "create" and isinstance(body.get("keyword"), dict):
        if body.get("negative") is True or resource == "shared_criterion":
            return f"{resource}.create.negative_keyword"
    if op_type == "update":
        mask = set(update_mask(wrapper, body))
        if body.get("status") == "PAUSED" and mask == {"status"}:
            return f"{resource}.update.pause"
        if body.get("status") == "ENABLED" and "status" in mask:
            return f"{resource}.update.enable"
    return f"{resource}.{op_type}"


def _walk_bids(node: Any, found: list[tuple[str, int]], path: str = "") -> None:
    if isinstance(node, dict):
        for key, val in node.items():
            here = f"{path}.{key}" if path else key
            if key in BID_KEYS:
                try:
                    found.append((here, int(val)))
                except (TypeError, ValueError):
                    pass
            else:
                _walk_bids(val, found, here)
    elif isinstance(node, list):
        for item in node:
            _walk_bids(item, found, path)


def needs_current_budgets(operations: list[dict[str, Any]], pol: dict[str, Any]) -> list[str]:
    """Resource names of budgets whose current amount the increase cap needs."""
    if not pol.get("max_budget_increase_pct"):
        return []
    names = []
    for op in operations:
        resource, op_type, body, _ = split_operation(op)
        if resource == "campaign_budget" and op_type == "update" and body.get("amountMicros") is not None:
            names.append(str(body.get("resourceName", "")))
    return [n for n in names if n]


def check(
    operations: list[dict[str, Any]],
    pol: dict[str, Any],
    *,
    is_unattended: bool | None = None,
    account_currency: str | None = None,
    current_budget_micros: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Every rule the operations break. An empty list means the policy allows them."""
    is_unattended = unattended() if is_unattended is None else is_unattended
    current = current_budget_micros or {}
    out: list[dict[str, Any]] = []

    def hit(idx: int | None, rule: str, detail: str) -> None:
        out.append({"op": idx, "rule": rule, "detail": detail})

    want_cur = pol.get("account_currency")
    if want_cur and account_currency and want_cur != account_currency.upper():
        hit(
            None,
            "currency_mismatch",
            f"The policy caps are in {want_cur} but the account bills in {account_currency.upper()}.",
        )
    elif want_cur and not account_currency and (pol.get("max_daily_budget") or pol.get("max_cpc_bid")):
        hit(None, "currency_unknown", f"Could not confirm the account currency is {want_cur}; caps not trusted.")

    cap_ops = pol.get("max_operations_per_apply")
    if cap_ops and len(operations) > cap_ops:
        hit(None, "max_operations_per_apply", f"{len(operations)} operations; the policy allows {int(cap_ops)}.")

    cur_label = want_cur or account_currency or "account currency"
    budget_cap = pol.get("max_daily_budget")
    bid_cap = pol.get("max_cpc_bid")
    pct_cap = pol.get("max_budget_increase_pct")
    allow = set(pol.get("unattended_allow") or [])

    for idx, op in enumerate(operations):
        resource, op_type, body, _ = split_operation(op)
        kind = operation_kind(op)
        if is_unattended and kind not in allow:
            hit(idx, "unattended_not_allowed", f"{kind} is not in unattended_allow; a person must approve it.")
        if op_type == "remove" and not pol.get("allow_remove", True):
            hit(idx, "remove_blocked", f"remove {resource} is blocked by the policy (allow_remove: false).")
        if resource == "campaign_budget" and op_type in ("create", "update") and body.get("amountMicros") is not None:
            amount = int(body["amountMicros"])
            if budget_cap and amount > budget_cap * MICROS:
                hit(
                    idx,
                    "max_daily_budget",
                    f"budget {amount / MICROS:g} {cur_label}/day is above the cap of {budget_cap:g}.",
                )
            if pct_cap and op_type == "update":
                name = str(body.get("resourceName", ""))
                before = current.get(name)
                if not before:
                    hit(
                        idx,
                        "budget_increase_unknown",
                        f"current amount of {name} unknown; the increase cap fails closed.",
                    )
                elif amount > before * (1 + pct_cap / 100):
                    pct = (amount - before) / before * 100
                    hit(
                        idx,
                        "max_budget_increase_pct",
                        f"{name}: {before / MICROS:g} -> {amount / MICROS:g} {cur_label} is +{pct:.0f}%; "
                        f"the cap is +{pct_cap:g}% per change.",
                    )
        if body.get("totalAmountMicros") is not None and budget_cap:
            hit(
                idx, "total_budget_review", "total (campaign-length) budgets are outside the daily cap; needs a person."
            )
        if bid_cap:
            bids: list[tuple[str, int]] = []
            _walk_bids(body, bids)
            for path, micros in bids:
                if micros > bid_cap * MICROS:
                    hit(
                        idx, "max_cpc_bid", f"{path} = {micros / MICROS:g} {cur_label} is above the cap of {bid_cap:g}."
                    )
    return out


def describe(pol: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": mode_name(),
        "source": pol.get("_source"),
        "caps": {k: pol.get(k) for k in ("account_currency", *NUMERIC_KEYS, "allow_remove")},
        "unattended_allow": pol.get("unattended_allow"),
    }


def unattended_permits(kind: str, pol: dict[str, Any]) -> bool:
    return not unattended() or kind in set(pol.get("unattended_allow") or [])


# ---------------------------------------------------------------- CLI


def cmd_show(_args: argparse.Namespace) -> int:
    try:
        pol = load_policy()
    except PolicyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(describe(pol), indent=2))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    pol: dict[str, Any] = {
        "account_currency": args.currency.upper() if args.currency else None,
        "max_daily_budget": args.max_daily_budget,
        "max_budget_increase_pct": args.max_increase_pct,
        "max_cpc_bid": args.max_cpc,
        "max_operations_per_apply": args.max_ops,
        "allow_remove": not args.block_remove,
        "unattended_allow": DEFAULT_UNATTENDED_ALLOW,
    }
    validate_policy(pol, "init")
    print(json.dumps(pol, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Show or create the spend policy that every Google Ads write is checked against."
    )
    sub = p.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("show", help="Print the policy in force, the mode and where the policy came from")
    sp.set_defaults(func=cmd_show)
    si = sub.add_parser("init", help="Print a policy file to stdout (redirect it to ~/.google-ads-policy.json)")
    si.add_argument("--currency", help="Account currency, e.g. INR")
    si.add_argument("--max-daily-budget", type=float, help="Cap on any campaign daily budget")
    si.add_argument("--max-increase-pct", type=float, default=30.0, help="Cap per budget increase (default: 30)")
    si.add_argument("--max-cpc", type=float, help="Cap on CPC bids and CPC ceilings")
    si.add_argument("--max-ops", type=int, default=200, help="Cap on operations per apply (default: 200)")
    si.add_argument("--block-remove", action="store_true", help="Block every remove operation")
    si.set_defaults(func=cmd_init)
    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
