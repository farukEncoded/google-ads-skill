#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""search_builder.py - turn a short campaign spec into Google Ads MutateOperations.

Hand-written MutateOperation JSON is where builds go wrong: temporary IDs, micros, enum
spellings, a campaign left ENABLED. This builder takes a spec a person can read and returns
one atomic batch for `gads.py mutate`:

  budget -> Search campaign (always PAUSED, presence targeting, Google Search only)
         -> location criteria and campaign negative keywords
         -> ad groups -> keywords -> one responsive search ad per ad group

Spec (JSON; amounts in the account's currency, not micros):

  {
    "campaign_name": "Search - Debt Syndication - Delhi NCR",
    "daily_budget": 2000,
    "bidding": "MAXIMIZE_CLICKS",          # MAXIMIZE_CLICKS | MAXIMIZE_CONVERSIONS | TARGET_CPA | MANUAL_CPC
    "max_cpc": 90,                         # CPC ceiling (MAXIMIZE_CLICKS) or default bid (MANUAL_CPC)
    "target_cpa": null,                    # TARGET_CPA only
    "geo_target_ids": [2356],              # geoTargetConstant IDs; 2356 = India
    "negative_keywords": ["jobs", "salary", "free"],
    "default_match": "PHRASE",             # for plain keywords; [exact] and "phrase" syntax also work
    "ad_groups": [
      {
        "name": "Working Capital Loans",
        "final_url": "https://www.example.com/working-capital",
        "keywords": ["[working capital loan for business]", "\\"msme working capital\\""],
        "headlines": ["...3 to 15, 30 characters each..."],
        "descriptions": ["...2 to 4, 90 characters each..."],
        "path1": "working-capital",
        "path2": "apply"
      }
    ]
  }

    python3 scripts/search_builder.py <CID> --spec spec.json --out runs/build.ops.json

Then `research_vault.py lint-rsa runs/build.ops.json` and `gads.py mutate <CID> --ops-file runs/build.ops.json`.
Zero third-party dependencies (Python 3.11+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

MICROS = 1_000_000
MIN_UNIT_MICROS = 10_000  # Google rounds money to the currency's minimum unit; 0.01 for INR and USD
BIDDING = {"MAXIMIZE_CLICKS", "MAXIMIZE_CONVERSIONS", "TARGET_CPA", "MANUAL_CPC"}
SMART = {"MAXIMIZE_CONVERSIONS", "TARGET_CPA"}
MATCH = {"EXACT", "PHRASE", "BROAD"}


class SpecError(ValueError):
    pass


def to_micros(amount: Any, field: str) -> int:
    try:
        val = float(amount)
    except (TypeError, ValueError):
        raise SpecError(f"{field} must be a number in the account currency (got {amount!r}).") from None
    if val <= 0:
        raise SpecError(f"{field} must be above zero.")
    return int(round(val * MICROS / MIN_UNIT_MICROS)) * MIN_UNIT_MICROS


def parse_keyword(raw: Any, default_match: str) -> dict[str, str]:
    if isinstance(raw, dict):
        text, match = str(raw.get("text", "")).strip(), str(raw.get("match", default_match)).upper()
    else:
        s = str(raw).strip()
        if s.startswith("[") and s.endswith("]"):
            text, match = s[1:-1].strip(), "EXACT"
        elif len(s) > 1 and s.startswith('"') and s.endswith('"'):
            text, match = s[1:-1].strip(), "PHRASE"
        else:
            text, match = s, default_match
    if not text:
        raise SpecError("empty keyword")
    if match not in MATCH:
        raise SpecError(f"keyword {text!r}: match must be EXACT, PHRASE or BROAD")
    if len(text) > 80 or len(text.split()) > 10:
        raise SpecError(f"keyword {text!r}: at most 80 characters and 10 words")
    return {"text": text, "matchType": match}


def build(customer_id: str, spec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """(operations, warnings). Raises SpecError listing every problem found."""
    cid = "".join(ch for ch in str(customer_id) if ch.isdigit())
    if len(cid) != 10:
        raise SpecError("customer ID must have 10 digits")
    errors: list[str] = []
    warnings: list[str] = []

    def need(cond: bool, msg: str) -> None:
        if not cond:
            errors.append(msg)

    name = str(spec.get("campaign_name", "")).strip()
    need(bool(name), "campaign_name is required")
    bidding = str(spec.get("bidding", "MAXIMIZE_CLICKS")).upper()
    need(bidding in BIDDING, f"bidding must be one of {', '.join(sorted(BIDDING))}")
    default_match = str(spec.get("default_match", "PHRASE")).upper()
    need(default_match in MATCH, "default_match must be EXACT, PHRASE or BROAD")
    geos = [str(g).strip() for g in spec.get("geo_target_ids", []) if str(g).strip()]
    need(bool(geos) and all(g.isdigit() for g in geos), "geo_target_ids: at least one numeric geoTargetConstant ID")
    groups = spec.get("ad_groups") or []
    need(isinstance(groups, list) and len(groups) > 0, "ad_groups: at least one ad group")

    try:
        budget_micros = to_micros(spec.get("daily_budget"), "daily_budget")
    except SpecError as exc:
        errors.append(str(exc))
        budget_micros = 0
    max_cpc_micros = None
    if spec.get("max_cpc") is not None:
        try:
            max_cpc_micros = to_micros(spec["max_cpc"], "max_cpc")
        except SpecError as exc:
            errors.append(str(exc))
    if bidding == "MANUAL_CPC":
        need(max_cpc_micros is not None, "MANUAL_CPC needs max_cpc (the default ad group bid)")
    target_cpa_micros = None
    if bidding == "TARGET_CPA":
        try:
            target_cpa_micros = to_micros(spec.get("target_cpa"), "target_cpa")
        except SpecError as exc:
            errors.append(str(exc))
    if bidding in SMART:
        warnings.append(
            f"{bidding} needs steady primary conversions (roughly 15+ a month) to learn; with fewer, start with "
            "MAXIMIZE_CLICKS and a CPC ceiling, or MANUAL_CPC."
        )
    if bidding == "MAXIMIZE_CLICKS" and max_cpc_micros is None:
        warnings.append("MAXIMIZE_CLICKS without max_cpc: one outlier auction can take a large CPC.")

    base = f"customers/{cid}"
    budget_rn, camp_rn = f"{base}/campaignBudgets/-1", f"{base}/campaigns/-2"
    campaign: dict[str, Any] = {
        "resourceName": camp_rn,
        "name": name,
        "status": "PAUSED",
        "advertisingChannelType": "SEARCH",
        "campaignBudget": budget_rn,
        "networkSettings": {
            "targetGoogleSearch": True,
            "targetSearchNetwork": False,
            "targetContentNetwork": False,
            "targetPartnerSearchNetwork": False,
        },
        "geoTargetTypeSetting": {
            "positiveGeoTargetType": "PRESENCE",
            "negativeGeoTargetType": "PRESENCE_OR_INTEREST",
        },
        "containsEuPoliticalAdvertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
    }
    if bidding == "MAXIMIZE_CLICKS":
        campaign["targetSpend"] = {"cpcBidCeilingMicros": str(max_cpc_micros)} if max_cpc_micros else {}
    elif bidding == "MAXIMIZE_CONVERSIONS":
        campaign["maximizeConversions"] = {}
    elif bidding == "TARGET_CPA":
        campaign["maximizeConversions"] = {"targetCpaMicros": str(target_cpa_micros or 0)}
    elif bidding == "MANUAL_CPC":
        campaign["manualCpc"] = {}

    ops: list[dict[str, Any]] = [
        {
            "campaignBudgetOperation": {
                "create": {
                    "resourceName": budget_rn,
                    "name": f"{name} budget",
                    "amountMicros": str(budget_micros),
                    "deliveryMethod": "STANDARD",
                    "explicitlyShared": False,
                }
            }
        },
        {"campaignOperation": {"create": campaign}},
    ]
    for geo in geos:
        ops.append(
            {
                "campaignCriterionOperation": {
                    "create": {"campaign": camp_rn, "geoTargetConstant": f"geoTargetConstants/{geo}", "negative": False}
                }
            }
        )
    for raw in spec.get("negative_keywords", []) or []:
        try:
            kw = parse_keyword(raw, "PHRASE")
        except SpecError as exc:
            errors.append(f"negative_keywords: {exc}")
            continue
        ops.append({"campaignCriterionOperation": {"create": {"campaign": camp_rn, "negative": True, "keyword": kw}}})

    temp = -3
    seen_groups: set[str] = set()
    for gi, group in enumerate(groups if isinstance(groups, list) else []):
        where = f"ad_groups[{gi}]"
        gname = str(group.get("name", "")).strip()
        need(bool(gname), f"{where}.name is required")
        need(gname not in seen_groups, f"{where}.name {gname!r} is used twice")
        seen_groups.add(gname)
        url = str(group.get("final_url", "")).strip()
        need(url.startswith("https://"), f"{where}.final_url must start with https://")
        heads = [str(h).strip() for h in group.get("headlines", []) if str(h).strip()]
        descs = [str(d).strip() for d in group.get("descriptions", []) if str(d).strip()]
        need(3 <= len(heads) <= 15, f"{where}: 3 to 15 headlines (got {len(heads)})")
        need(2 <= len(descs) <= 4, f"{where}: 2 to 4 descriptions (got {len(descs)})")
        for h in heads:
            need(len(h) <= 30, f"{where}: headline {h!r} is {len(h)} characters (max 30)")
        for d in descs:
            need(len(d) <= 90, f"{where}: description {d!r} is {len(d)} characters (max 90)")
        need(len(set(h.lower() for h in heads)) == len(heads), f"{where}: duplicate headlines")
        if len(heads) < 10:
            warnings.append(f"{where}: {len(heads)} headlines; 10 to 15 distinct ones usually earn GOOD ad strength.")
        paths = {}
        for key in ("path1", "path2"):
            val = str(group.get(key, "") or "").strip()
            need(len(val) <= 15, f"{where}.{key} {val!r} is over 15 characters")
            if val:
                paths[key] = val
        need(not ("path2" in paths and "path1" not in paths), f"{where}: path2 needs path1")

        ag_rn = f"{base}/adGroups/{temp}"
        temp -= 1
        ad_group: dict[str, Any] = {
            "resourceName": ag_rn,
            "name": gname,
            "campaign": camp_rn,
            "status": "ENABLED",
            "type": "SEARCH_STANDARD",
        }
        if bidding == "MANUAL_CPC" and max_cpc_micros:
            ad_group["cpcBidMicros"] = str(max_cpc_micros)
        ops.append({"adGroupOperation": {"create": ad_group}})

        kws = group.get("keywords") or []
        need(bool(kws), f"{where}: at least one keyword")
        for raw in kws:
            try:
                kw = parse_keyword(raw, default_match)
            except SpecError as exc:
                errors.append(f"{where}.keywords: {exc}")
                continue
            if kw["matchType"] == "BROAD" and bidding not in SMART:
                warnings.append(
                    f"{where}: broad match {kw['text']!r} under {bidding}; Google pairs broad match with Smart Bidding."
                )
            ops.append(
                {"adGroupCriterionOperation": {"create": {"adGroup": ag_rn, "status": "ENABLED", "keyword": kw}}}
            )

        rsa: dict[str, Any] = {
            "headlines": [{"text": h} for h in heads],
            "descriptions": [{"text": d} for d in descs],
            **paths,
        }
        ops.append(
            {
                "adGroupAdOperation": {
                    "create": {
                        "adGroup": ag_rn,
                        "status": "ENABLED",
                        "ad": {"finalUrls": [url], "responsiveSearchAd": rsa},
                    }
                }
            }
        )

    if errors:
        raise SpecError("; ".join(errors))
    warnings.append(
        "The campaign is created PAUSED. Before turning it on: conversion tracking checked (page_check.py), "
        "ads approved, and the user's yes for --allow-enabled."
    )
    return ops, warnings


def summary(ops: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for op in ops:
        key = next(iter(op))
        out[key] = out.get(key, 0) + 1
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build a paused Search campaign as MutateOperations from a short spec.")
    p.add_argument("customer_id", help="10-digit Google Ads customer ID")
    p.add_argument("--spec", required=True, help="Campaign spec JSON (see this script's docstring)")
    p.add_argument("--out", required=True, help="Where to write the operations, e.g. runs/build.ops.json")
    args = p.parse_args(argv)
    try:
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise SpecError("the spec must be a JSON object")
        ops, warnings = build(args.customer_id, spec)
    except (OSError, json.JSONDecodeError, SpecError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    cid = re.sub(r"\D", "", args.customer_id)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ops, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "written": str(out),
                "operations": len(ops),
                "by_type": summary(ops),
                "warnings": warnings,
                "next": [
                    f"python3 scripts/research_vault.py lint-rsa {out}",
                    f"python3 scripts/gads.py mutate {cid} --ops-file {out}",
                ],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
