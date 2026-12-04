"""Tests for the fork's additions: spend policy, unattended mode, rollback snapshot, locale, report and builder.

All HTTP is mocked. Nothing here reads credentials or reaches Google.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402
import policy  # noqa: E402
import search_builder  # noqa: E402

REAL_MINT = gads.mint_access_token
CID = "1234567890"
BUDGET = f"customers/{CID}/campaignBudgets/111"
CAMPAIGN = f"customers/{CID}/campaigns/222"


def budget_update(micros: int) -> dict[str, Any]:
    return {
        "campaignBudgetOperation": {
            "update": {"resourceName": BUDGET, "amountMicros": str(micros)},
            "updateMask": "amountMicros",
        }
    }


def campaign_status(status: str) -> dict[str, Any]:
    return {"campaignOperation": {"update": {"resourceName": CAMPAIGN, "status": status}, "updateMask": "status"}}


def negative(text: str) -> dict[str, Any]:
    return {
        "campaignCriterionOperation": {
            "create": {"campaign": CAMPAIGN, "negative": True, "keyword": {"text": text, "matchType": "PHRASE"}}
        }
    }


class _Env(unittest.TestCase):
    """Isolated home, policy file and audit log; no rate limiter, no token minting, no sleeping."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.log_path = self.tmp / "audit.jsonl"
        self.policy_path = self.tmp / "policy.json"
        env = {
            "GOOGLE_ADS_POLICY_FILE": str(self.policy_path),
            "GOOGLE_ADS_SKILL_MODE": "",
            "GOOGLE_ADS_PHONE_COUNTRY_CODE": "",
        }
        p_env = mock.patch.dict(os.environ, env)
        p_env.start()
        self.addCleanup(p_env.stop)
        gads.AUDIT_LOG_OVERRIDE = str(self.log_path)
        self.addCleanup(setattr, gads, "AUDIT_LOG_OVERRIDE", None)
        saved_locale = dict(gads.LOCALE)
        self.addCleanup(lambda: (gads.LOCALE.clear(), gads.LOCALE.update(saved_locale)))
        gads.LOCALE.clear()
        for p in (
            mock.patch.object(gads, "acquire_rate_slot", lambda *_a, **_k: 0.0),
            mock.patch.object(gads, "mint_access_token", lambda *_a, **_k: "fake-access"),
            mock.patch.object(gads.time, "sleep", lambda *_a, **_k: None),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.write_policy({})

    def write_policy(self, data: dict[str, Any]) -> None:
        self.policy_path.write_text(json.dumps(data), encoding="utf-8")

    def records(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        return [json.loads(x) for x in self.log_path.read_text(encoding="utf-8").splitlines() if x]


class PolicyFileTests(_Env):
    def test_unknown_key_and_bad_values_fail_closed(self) -> None:
        with self.assertRaises(policy.PolicyError):
            policy.validate_policy({"max_daily_budgte": 100}, "t")
        with self.assertRaises(policy.PolicyError):
            policy.validate_policy({"max_daily_budget": -5}, "t")
        with self.assertRaises(policy.PolicyError):
            policy.validate_policy({"max_cpc_bid": True}, "t")
        with self.assertRaises(policy.PolicyError):
            policy.validate_policy({"account_currency": "RUPEES"}, "t")
        self.assertEqual(policy.validate_policy({"account_currency": "inr"}, "t")["account_currency"], "INR")

    def test_named_policy_file_must_exist_and_default_is_permissive(self) -> None:
        self.policy_path.unlink()
        with self.assertRaises(policy.PolicyError):
            policy.load_policy()
        with (
            mock.patch.dict(os.environ, {"GOOGLE_ADS_POLICY_FILE": ""}),
            mock.patch.object(policy.Path, "home", return_value=self.tmp),
        ):
            pol = policy.load_policy()
        self.assertIsNone(pol["max_daily_budget"])
        self.assertIn("built-in defaults", pol["_source"])

    def test_relative_paths_resolve_from_the_repository_root(self) -> None:
        repo = self.tmp / "repo"
        skill = repo / ".claude" / "skills" / "google-ads"
        (repo / ".git").mkdir(parents=True)
        skill.mkdir(parents=True)
        old = Path.cwd()
        os.chdir(skill)
        self.addCleanup(os.chdir, old)
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_WORKSPACE": ""}):
            got = policy.workspace_path("ads/policy.json").resolve()
            self.assertEqual(got, (repo / "ads" / "policy.json").resolve())
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_WORKSPACE": str(self.tmp)}):
            self.assertEqual(policy.workspace_path("ads/x.json"), self.tmp / "ads" / "x.json")
        absolute = str(self.tmp / "abs.json")
        self.assertEqual(policy.workspace_path(absolute), Path(absolute))

    def test_unreadable_json_is_an_error(self) -> None:
        self.policy_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(policy.PolicyError):
            policy.load_policy()


class OperationKindTests(unittest.TestCase):
    def test_kinds(self) -> None:
        self.assertEqual(policy.operation_kind(negative("free")), "campaign_criterion.create.negative_keyword")
        self.assertEqual(policy.operation_kind(campaign_status("PAUSED")), "campaign.update.pause")
        self.assertEqual(policy.operation_kind(campaign_status("ENABLED")), "campaign.update.enable")
        self.assertEqual(policy.operation_kind(budget_update(5)), "campaign_budget.update")
        shared = {"sharedCriterionOperation": {"create": {"keyword": {"text": "x", "matchType": "EXACT"}}}}
        self.assertEqual(policy.operation_kind(shared), "shared_criterion.create.negative_keyword")
        positive = {"adGroupCriterionOperation": {"create": {"keyword": {"text": "x", "matchType": "EXACT"}}}}
        self.assertEqual(policy.operation_kind(positive), "ad_group_criterion.create")

    def test_pause_with_other_fields_is_not_a_plain_pause(self) -> None:
        op = {
            "campaignOperation": {
                "update": {"resourceName": CAMPAIGN, "status": "PAUSED", "name": "x"},
                "updateMask": "status,name",
            }
        }
        self.assertEqual(policy.operation_kind(op), "campaign.update")


class PolicyCheckTests(unittest.TestCase):
    def pol(self, **kw: Any) -> dict[str, Any]:
        return policy.validate_policy(kw, "t")

    def rules(self, ops: list[dict[str, Any]], pol: dict[str, Any], **kw: Any) -> list[str]:
        kw.setdefault("is_unattended", False)
        return [v["rule"] for v in policy.check(ops, pol, **kw)]

    def test_budget_cap(self) -> None:
        pol = self.pol(max_daily_budget=3000)
        create = {"campaignBudgetOperation": {"create": {"amountMicros": str(3500 * 1_000_000)}}}
        self.assertEqual(self.rules([create], pol), ["max_daily_budget"])
        ok = {"campaignBudgetOperation": {"create": {"amountMicros": str(3000 * 1_000_000)}}}
        self.assertEqual(self.rules([ok], pol), [])

    def test_increase_cap_uses_current_amount_and_fails_closed(self) -> None:
        pol = self.pol(max_budget_increase_pct=30)
        cur = {BUDGET: 1000 * 1_000_000}
        self.assertEqual(self.rules([budget_update(1300 * 1_000_000)], pol, current_budget_micros=cur), [])
        self.assertEqual(
            self.rules([budget_update(1400 * 1_000_000)], pol, current_budget_micros=cur), ["max_budget_increase_pct"]
        )
        self.assertEqual(self.rules([budget_update(10)], pol), ["budget_increase_unknown"])
        self.assertEqual(self.rules([budget_update(500 * 1_000_000)], pol, current_budget_micros=cur), [])

    def test_bid_cap_finds_nested_bids(self) -> None:
        pol = self.pol(max_cpc_bid=80)
        camp = {"campaignOperation": {"create": {"targetSpend": {"cpcBidCeilingMicros": str(95 * 1_000_000)}}}}
        group = {"adGroupOperation": {"create": {"cpcBidMicros": str(50 * 1_000_000)}}}
        self.assertEqual(self.rules([camp, group], pol), ["max_cpc_bid"])

    def test_remove_ops_and_op_count(self) -> None:
        pol = self.pol(allow_remove=False, max_operations_per_apply=2)
        rm = {"campaignOperation": {"remove": CAMPAIGN}}
        self.assertEqual(sorted(self.rules([rm, rm, rm], pol)), ["max_operations_per_apply"] + ["remove_blocked"] * 3)

    def test_currency_mismatch_and_unknown(self) -> None:
        pol = self.pol(account_currency="INR", max_daily_budget=3000)
        self.assertEqual(self.rules([], pol, account_currency="USD"), ["currency_mismatch"])
        self.assertEqual(self.rules([], pol, account_currency="inr"), [])
        self.assertEqual(self.rules([], pol), ["currency_unknown"])

    def test_unattended_allows_only_listed_kinds(self) -> None:
        pol = self.pol()
        ops = [negative("jobs"), campaign_status("PAUSED"), campaign_status("ENABLED"), budget_update(5)]
        rules = self.rules(ops, pol, is_unattended=True)
        self.assertEqual(rules, ["unattended_not_allowed", "unattended_not_allowed"])


class MutateWithPolicyTests(_Env):
    def responses(self) -> dict[str, Any]:
        return {"mutateOperationResponses": [{"campaignBudgetResult": {"resourceName": BUDGET}}]}

    def test_apply_refused_when_budget_over_cap_and_dry_run_shows_it(self) -> None:
        self.write_policy({"max_daily_budget": 3000})
        ops = [{"campaignBudgetOperation": {"create": {"name": "B", "amountMicros": str(9000 * 1_000_000)}}}]
        with mock.patch.object(gads, "api_call", return_value={}):
            dry = gads.run_mutate({}, "v26", CID, ops)
        self.assertEqual(dry["plan"]["policy"]["violations"][0]["rule"], "max_daily_budget")
        with mock.patch.object(gads, "api_call") as api, self.assertRaises(gads.ConfigError) as ctx:
            gads.run_mutate({}, "v26", CID, ops, apply=True, confirm=dry["checksum"])
        api.assert_not_called()
        self.assertIn("spend policy", str(ctx.exception))
        self.assertEqual(self.records()[-1]["outcome"], "refused_policy")

    def test_turning_a_campaign_on_needs_allow_enabled(self) -> None:
        ops = [campaign_status("ENABLED")]
        checksum = gads.build_plan(CID, ops)["checksum"]
        with mock.patch.object(gads, "api_call") as api, self.assertRaises(gads.ConfigError):
            gads.run_mutate({}, "v26", CID, ops, apply=True, confirm=checksum, snapshot=False)
        api.assert_not_called()
        with mock.patch.object(gads, "api_call", return_value=self.responses()):
            out = gads.run_mutate({}, "v26", CID, ops, apply=True, confirm=checksum, allow_enabled=True, snapshot=False)
        self.assertEqual(out["mode"], "APPLIED_LIVE")

    def test_unattended_blocks_spend_changes_but_allows_negatives(self) -> None:
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_SKILL_MODE": "unattended"}):
            ops = [campaign_status("ENABLED")]
            checksum = gads.build_plan(CID, ops)["checksum"]
            with mock.patch.object(gads, "api_call") as api, self.assertRaises(gads.ConfigError):
                gads.run_mutate({}, "v26", CID, ops, apply=True, confirm=checksum, allow_enabled=True, snapshot=False)
            api.assert_not_called()
            neg = [negative("salary")]
            with mock.patch.object(gads, "api_call", return_value=self.responses()):
                out = gads.run_mutate({}, "v26", CID, neg, apply=True, confirm=gads.build_plan(CID, neg)["checksum"])
            self.assertEqual(out["mode"], "APPLIED_LIVE")
            self.assertEqual(out["plan"]["policy"]["mode"], "unattended")

    def test_increase_cap_reads_the_current_budget(self) -> None:
        self.write_policy({"max_budget_increase_pct": 20})
        ops = [budget_update(2000 * 1_000_000)]
        rows = [{"campaignBudget": {"resourceName": BUDGET, "amountMicros": str(1000 * 1_000_000)}}]
        with (
            mock.patch.object(gads, "search_stream", return_value=rows),
            mock.patch.object(gads, "api_call", return_value={}),
        ):
            dry = gads.run_mutate({}, "v26", CID, ops)
        detail = dry["plan"]["policy"]["violations"][0]["detail"]
        self.assertIn("+100%", detail)

    def test_apply_saves_rollback_with_previous_values(self) -> None:
        ops_file = self.tmp / "ops.json"
        ops = [
            budget_update(1500 * 1_000_000),
            {
                "campaignOperation": {
                    "update": {"resourceName": CAMPAIGN, "targetSpend": {"cpcBidCeilingMicros": "70000000"}},
                    "updateMask": "targetSpend.cpcBidCeilingMicros",
                }
            },
        ]
        ops_file.write_text(json.dumps(ops), encoding="utf-8")
        seen_queries: list[str] = []

        def fake_search(_cfg: Any, _v: str, _cid: str, query: str, **_k: Any) -> list[dict[str, Any]]:
            seen_queries.append(query)
            if "FROM campaign_budget" in query:
                return [{"campaignBudget": {"resourceName": BUDGET, "amountMicros": "1000000000"}}]
            return [{"campaign": {"resourceName": CAMPAIGN, "targetSpend": {"cpcBidCeilingMicros": "50000000"}}}]

        checksum = gads.build_plan(CID, ops)["checksum"]
        with (
            mock.patch.object(gads, "search_stream", fake_search),
            mock.patch.object(gads, "api_call", return_value=self.responses()),
        ):
            out = gads.run_mutate({}, "v26", CID, ops, ops_file=str(ops_file), apply=True, confirm=checksum)
        self.assertTrue(any("campaign.target_spend.cpc_bid_ceiling_micros" in q for q in seen_queries))
        rollback = json.loads(gads.rollback_path(ops_file).read_text(encoding="utf-8"))
        self.assertEqual(rollback[0]["campaignBudgetOperation"]["update"]["amountMicros"], "1000000000")
        self.assertEqual(rollback[1]["campaignOperation"]["update"]["targetSpend"]["cpcBidCeilingMicros"], "50000000")
        self.assertEqual(rollback[1]["campaignOperation"]["updateMask"], "targetSpend.cpcBidCeilingMicros")
        self.assertEqual(out["rollback"]["operations"], 2)

    def test_failed_snapshot_refuses_apply(self) -> None:
        ops = [budget_update(10)]
        checksum = gads.build_plan(CID, ops)["checksum"]
        with (
            mock.patch.object(gads, "search_stream", side_effect=gads.ApiError(500, "boom")),
            mock.patch.object(gads, "api_call") as api,
            self.assertRaises(gads.ConfigError),
        ):
            gads.run_mutate({}, "v26", CID, ops, apply=True, confirm=checksum)
        api.assert_not_called()


class LocaleTests(_Env):
    def test_indian_numbers_with_country_code(self) -> None:
        for raw in ("98183 09115", "098183-09115", "+91 98183 09115", "919818309115", "0091 9818309115"):
            self.assertEqual(gads.normalize_phone_e164(raw, "91"), "+919818309115", raw)
        self.assertEqual(gads.normalize_phone_e164("9123456789", "91"), "+919123456789")

    def test_country_code_from_environment_and_us_default_kept(self) -> None:
        self.assertEqual(gads.normalize_phone_e164("(415) 555-0199"), "+14155550199")
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_PHONE_COUNTRY_CODE": "91"}):
            gads.apply_locale({})
            self.assertEqual(gads.normalize_phone_e164("9818309115"), "+919818309115")

    def test_config_file_sets_locale(self) -> None:
        cfg_path = self.tmp / "cfg.yaml"
        cfg_path.write_text("client_id: a\nphone_country_code: 91\ndefault_geo: 2356\n", encoding="utf-8")
        gads.load_config(cfg_path)
        self.assertEqual(gads.LOCALE["phone_country_code"], "91")
        self.assertEqual(gads.LOCALE["default_geo"], "2356")

    def test_offline_value_needs_currency(self) -> None:
        lead = {"conversion_action_id": "1", "conversion_date_time": "2026-12-01 10:00:00+05:30", "value": 100}
        with mock.patch.object(gads, "api_call", return_value={}), self.assertRaises(gads.ConfigError):
            gads.upload_offline_conversions({}, "v26", CID, [lead])
        lead["currency"] = "inr"
        with mock.patch.object(gads, "api_call", return_value={}) as api:
            gads.upload_offline_conversions({}, "v26", CID, [lead])
        sent = api.call_args.args[3]["conversions"][0]
        self.assertEqual(sent["currencyCode"], "INR")

    def test_offline_upload_apply_needs_confirm(self) -> None:
        leads = self.tmp / "leads.json"
        leads.write_text(json.dumps([{"conversion_action_id": "1", "conversion_date_time": "x"}]), encoding="utf-8")
        with (
            mock.patch.object(gads, "load_config", return_value={}),
            mock.patch.object(gads, "api_call") as api,
            mock.patch("sys.stderr"),
        ):
            code = gads.main(
                ["--audit-log", str(self.log_path), "offline-upload", CID, "--leads-file", str(leads), "--apply"]
            )
        self.assertEqual(code, 2)
        api.assert_not_called()
        self.assertEqual(self.records()[-1]["outcome"], "refused")


class StateTests(_Env):
    def test_audit_log_env_var(self) -> None:
        gads.AUDIT_LOG_OVERRIDE = None
        target = self.tmp / "ops" / "audit.jsonl"
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_AUDIT_LOG": str(target)}):
            self.assertEqual(gads.audit_log_path(), target)

    def test_token_cache_is_keyed_to_the_credential(self) -> None:
        cache = self.tmp / "tok.json"
        cache.write_text(json.dumps({"key": "other", "access_token": "stale", "expires_at": 9e12}), encoding="utf-8")

        class Resp:
            def __enter__(self) -> Resp:
                return self

            def __exit__(self, *_a: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps({"access_token": "fresh", "expires_in": 3600}).encode()

        cfg = {"client_id": "c", "client_secret": "s", "refresh_token": "r"}
        with (
            mock.patch.object(gads, "TOKEN_CACHE", cache),
            mock.patch.object(gads.urllib.request, "urlopen", lambda *_a, **_k: Resp()),
        ):
            self.assertEqual(REAL_MINT(cfg), "fresh")
            self.assertEqual(REAL_MINT(cfg), "fresh")  # now cached under this credential's key


class ReportTests(_Env):
    def test_report_totals_flags_and_previous_period(self) -> None:
        def row(cost: int, clicks: int, conv: float, lost_budget: float = 0.0) -> dict[str, Any]:
            return {
                "campaign": {"id": "1", "name": "Search", "status": "ENABLED", "advertisingChannelType": "SEARCH"},
                "campaignBudget": {"amountMicros": str(1000 * 1_000_000)},
                "metrics": {
                    "costMicros": str(cost * 1_000_000),
                    "impressions": "1000",
                    "clicks": str(clicks),
                    "conversions": conv,
                    "searchBudgetLostImpressionShare": lost_budget,
                },
            }

        calls = iter([[row(7000, 100, 5, 0.3)], [row(7000, 100, 10)]])
        with (
            mock.patch.object(gads, "account_info", return_value={"currency_code": "INR", "name": "A"}),
            mock.patch.object(gads, "search_stream", lambda *_a, **_k: next(calls)),
        ):
            rep = gads.build_report({}, "v26", CID, 7)
        self.assertEqual(rep["currency"], "INR")
        camp = rep["campaigns"][0]
        self.assertEqual(camp["cost_per_conversion"], 1400.0)
        self.assertEqual(camp["budget_used_pct"], 100.0)
        joined = " ".join(camp["flags"])
        self.assertIn("budget", joined)
        self.assertIn("cost per conversion up 100%", joined)
        self.assertEqual(rep["previous_totals"]["conversions"], 10)


class BuilderTests(unittest.TestCase):
    def spec(self, **kw: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "campaign_name": "Search - Working Capital",
            "daily_budget": 1999.996,
            "bidding": "MAXIMIZE_CLICKS",
            "max_cpc": 85,
            "geo_target_ids": [2356],
            "negative_keywords": ["jobs", "[salary]"],
            "ad_groups": [
                {
                    "name": "Working Capital",
                    "final_url": "https://www.example.com/wc",
                    "keywords": ["[working capital loan]", '"msme loan"', "business loan advisor"],
                    "headlines": [f"Headline number {i}" for i in range(1, 11)],
                    "descriptions": ["Talk to former bank credit officers.", "Clear terms. No upfront fees."],
                    "path1": "loans",
                    "path2": "apply",
                }
            ],
        }
        base.update(kw)
        return base

    def test_build_is_paused_with_micros_and_temp_ids(self) -> None:
        ops, warnings = search_builder.build(CID, self.spec())
        budget = ops[0]["campaignBudgetOperation"]["create"]
        self.assertEqual(budget["amountMicros"], "2000000000")
        camp = ops[1]["campaignOperation"]["create"]
        self.assertEqual(camp["status"], "PAUSED")
        self.assertEqual(camp["targetSpend"]["cpcBidCeilingMicros"], "85000000")
        kinds = [policy.operation_kind(o) for o in ops]
        self.assertEqual(kinds.count("campaign_criterion.create.negative_keyword"), 2)
        kws = [o["adGroupCriterionOperation"]["create"]["keyword"] for o in ops if "adGroupCriterionOperation" in o]
        self.assertEqual([k["matchType"] for k in kws], ["EXACT", "PHRASE", "PHRASE"])
        self.assertEqual(gads.build_plan(CID, ops)["warnings"], [])
        self.assertTrue(any("PAUSED" in w for w in warnings))

    def test_errors_are_collected(self) -> None:
        bad = self.spec(daily_budget=0, geo_target_ids=[])
        bad["ad_groups"][0]["headlines"] = ["x" * 31, "a", "b"]
        bad["ad_groups"][0]["final_url"] = "http://insecure.example.com"
        with self.assertRaises(search_builder.SpecError) as ctx:
            search_builder.build(CID, bad)
        msg = str(ctx.exception)
        for part in ("daily_budget", "geo_target_ids", "max 30", "https://"):
            self.assertIn(part, msg)

    def test_broad_without_smart_bidding_warns_and_manual_needs_bid(self) -> None:
        spec = self.spec(default_match="BROAD")
        _ops, warnings = search_builder.build(CID, spec)
        self.assertTrue(any("broad match" in w for w in warnings))
        with self.assertRaises(search_builder.SpecError):
            search_builder.build(CID, self.spec(bidding="MANUAL_CPC", max_cpc=None))

    def test_cli_writes_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec_path, out = Path(tmp) / "spec.json", Path(tmp) / "runs" / "b.ops.json"
            spec_path.write_text(json.dumps(self.spec()), encoding="utf-8")
            with mock.patch("sys.stdout"):
                code = search_builder.main([CID, "--spec", str(spec_path), "--out", str(out)])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
