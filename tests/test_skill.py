"""Offline deterministic test suite for google-ads-skill.

Runs with zero third-party dependencies (Python 3.11+ stdlib `unittest`):

    python3 -m unittest discover -s tests -v

Covers:
  1. No credential or PII leakage across the repository (`secret_guard.py`) and detection accuracy.
  2. Google Ads error classifier, rate-bucket math, Enhanced Conversion normalization, access-model rules.
  3. Ad library dossier builder and the RSA linter (single spec, list, mutate file, examples).
  4. Review gates (`triad_router.py`) blocking unverified destination URLs.
  5. Self-improvement ledger scrubbing and XDG paths (`self_improve.py`).
  6. `gads.py auth` URL/PKCE construction and config writes (never run live).
  7. GA4 funnel `not_tracked` handling.
  8. Packaging: SKILL.md frontmatter, manifests, `--help` for every script.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SKILL_DIR = REPO_ROOT / "skills" / "google-ads"
SCRIPTS_DIR = SKILL_DIR / "scripts"
ASSETS_DIR = SKILL_DIR / "assets"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402
import gsuite_telemetry  # noqa: E402
import research_vault  # noqa: E402
import secret_guard  # noqa: E402
import self_improve  # noqa: E402
import triad_router  # noqa: E402

ATOMIC_EXAMPLE = ASSETS_DIR / "atomic-campaign-build.example.json"


class SecretGuardTests(unittest.TestCase):
    def test_repository_is_clean_of_secrets(self) -> None:
        findings = secret_guard.scan_paths([REPO_ROOT], strict_cids=True)
        self.assertEqual(findings, [], f"Repository failed secret_guard scan: {findings}")

    def test_secret_guard_catches_real_token_shapes(self) -> None:
        # Constructed dynamically so neither secret_guard nor push protection flags this test file
        sample = "\n".join(
            [
                "client_secret: " + "GOCSPX-" + "AbCdEfGhIjKlMnOpQrStUvWxYz12",
                "refresh_token: " + "1//" + "0gAbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEf",
                "developer_token: " + "aBcDeFgHiJkLmNoPqRsTuV",
                "account: " + "888" + "-777-6666",
                "contact: founder" + "@" + "realcompany.io",
            ]
        )
        hits = secret_guard.scan_text(sample, "synthetic_test")
        rules = {h.rule for h in hits}
        self.assertIn("google_oauth_client_secret", rules)
        self.assertIn("google_oauth_refresh_token", rules)
        self.assertIn("yaml_developer_token", rules)
        self.assertIn("live_customer_id_pattern", rules)
        self.assertIn("non_placeholder_email", rules)

    def test_secret_guard_blocks_credentials_inside_git_repo(self) -> None:
        fake_cred = ASSETS_DIR / "google-ads.yaml.example"
        ok, msg = secret_guard.ensure_outside_git(fake_cred)
        self.assertFalse(ok)
        self.assertIn("SECURITY BLOCK", msg)


class GadsCoreTests(unittest.TestCase):
    def test_enhanced_conversion_normalization(self) -> None:
        gmail_addr = "  Jane.Doe+ads" + "@" + "Gmail.com "
        corp_addr = "Ops.Team" + "@" + "acme.example"
        self.assertEqual(gads.normalize_email_for_ec(gmail_addr), "janedoe" + "@" + "gmail.com")
        self.assertEqual(gads.normalize_email_for_ec(corp_addr), "ops.team" + "@" + "acme.example")
        self.assertEqual(gads.normalize_phone_e164("(415) 555-0199"), "+14155550199")
        self.assertEqual(gads.normalize_phone_e164("+44 20 7946 0958"), "+442079460958")

    def test_error_classifier_distinguishes_transient_vs_permanent(self) -> None:
        # Permanent QUERY_ERROR must NOT be retried
        perm_payload = json.dumps(
            {
                "error": {
                    "message": "Invalid argument",
                    "details": [
                        {"errors": [{"errorCode": {"queryError": "UNRECOGNIZED_FIELD"}, "message": "Bad field"}]}
                    ],
                }
            }
        )
        err_perm = gads._parse_google_ads_error(400, perm_payload, {})
        self.assertFalse(err_perm.retryable)

        # Daily quota ceiling (retryDelay > 120s) must fail fast instead of hanging
        daily_cap_payload = json.dumps(
            {
                "error": {
                    "message": "Quota exceeded",
                    "details": [
                        {"retryDelay": "3600s"},
                        {"errors": [{"errorCode": {"quotaError": "RESOURCE_EXHAUSTED"}, "message": "Too many ops"}]},
                    ],
                }
            }
        )
        err_daily = gads._parse_google_ads_error(429, daily_cap_payload, {})
        self.assertFalse(err_daily.retryable)
        self.assertEqual(err_daily.retry_after, 3600.0)

        # Short QPS burst (retryDelay = 4s) SHOULD retry
        burst_payload = json.dumps(
            {
                "error": {
                    "message": "Rate exceeded",
                    "details": [
                        {"retryDelay": "4s"},
                        {"errors": [{"errorCode": {"quotaError": "RESOURCE_EXHAUSTED"}, "message": "Burst QPS"}]},
                    ],
                }
            }
        )
        err_burst = gads._parse_google_ads_error(429, burst_payload, {})
        self.assertTrue(err_burst.retryable)
        self.assertEqual(err_burst.retry_after, 4.0)

    def test_new_access_error_codes_are_non_retryable_with_fix_it_messages(self) -> None:
        cases = {
            "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION": ("authorizationError", "Basic access"),
            "CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE": ("notAllowlistedError", "Data Manager API"),
        }
        for code, (key, expected_text) in cases.items():
            # A 500 would normally be retried; the code must override that
            payload = json.dumps(
                {"error": {"message": "x", "details": [{"errors": [{"errorCode": {key: code}, "message": "m"}]}]}}
            )
            err = gads._parse_google_ads_error(500, payload, {})
            self.assertFalse(err.retryable, code)
            self.assertIn(expected_text, err.message, code)
            self.assertIn(code, gads.NON_RETRYABLE_ADS_CODES)
        # Older API versions keep the developer token codes
        self.assertIn("DEVELOPER_TOKEN_NOT_APPROVED", gads.NON_RETRYABLE_ADS_CODES)
        self.assertIn("DEVELOPER_TOKEN_INVALID", gads.NON_RETRYABLE_ADS_CODES)

    def test_keyword_planner_permission_error_names_required_access(self) -> None:
        def boom(*_a: object, **_k: object) -> None:
            raise gads.ApiError(403, "The caller does not have permission [authorizationError=USER_PERMISSION_DENIED]")

        with mock.patch.object(gads, "api_call", boom):
            with self.assertRaises(gads.ApiError) as ctx:
                gads.keyword_planner_metrics({}, "v26", "1234567890", ["a"], [])
        self.assertIn("Keyword Planner needs Basic or Standard access; Explorer cannot use it.", ctx.exception.message)

    def test_version_probe_starts_at_v27(self) -> None:
        self.assertEqual(gads.CANDIDATE_VERSIONS[0], "v27")

    def test_no_developer_token_header_and_config_without_token_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "google-ads.yaml"
            cfg_path.write_text(
                "client_id: test-client.example\n"
                "client_secret: test-secret.example\n"
                "refresh_token: test-refresh.example\n",
                encoding="utf-8",
            )
            os.chmod(cfg_path, 0o600)
            cfg = gads.load_config(cfg_path)
            self.assertNotIn("developer_token", cfg)

            seen: list[object] = []

            class FakeResponse:
                def __enter__(self) -> FakeResponse:
                    return self

                def __exit__(self, *_a: object) -> None:
                    return None

                def read(self) -> bytes:
                    return b"{}"

            def fake_urlopen(req: object, timeout: float = 0) -> FakeResponse:
                seen.append(req)
                return FakeResponse()

            with (
                mock.patch.object(gads, "acquire_rate_slot", lambda *_a, **_k: 0.0),
                mock.patch.object(gads, "mint_access_token", lambda *_a, **_k: "fake-access"),
                mock.patch.object(gads.urllib.request, "urlopen", fake_urlopen),
            ):
                gads.api_call(cfg, "v26", "customers:listAccessibleCustomers", None, method="GET")
                self.assertEqual(len(seen), 1)
                headers = {k.lower(): v for k, v in seen[0].header_items()}  # type: ignore[attr-defined]
                self.assertNotIn("developer-token", headers)
                self.assertNotIn("login-customer-id", headers)

                cfg["login_customer_id"] = "123-456-7890"
                gads.api_call(cfg, "v26", "customers:listAccessibleCustomers", None, method="GET")
                headers = {k.lower(): v for k, v in seen[1].header_items()}  # type: ignore[attr-defined]
                self.assertEqual(headers["login-customer-id"], "1234567890")
                self.assertNotIn("developer-token", headers)

    def test_env_only_config_keys_off_client_id_and_refresh_token(self) -> None:
        env = {
            "GOOGLE_ADS_CLIENT_ID": "env-client.example",
            "GOOGLE_ADS_CLIENT_SECRET": "env-secret.example",
            "GOOGLE_ADS_REFRESH_TOKEN": "env-refresh.example",
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("GOOGLE_ADS_DEVELOPER_TOKEN", None)
            cfg = gads.load_config(Path(tmp) / "missing.yaml")
        self.assertEqual(cfg["client_id"], "env-client.example")
        self.assertEqual(cfg["refresh_token"], "env-refresh.example")
        self.assertNotIn("developer_token", cfg)

    def test_mutate_cap_message_is_honest(self) -> None:
        ops = [{}] * (gads.MAX_MUTATE_OPERATIONS + 1)
        with self.assertRaises(gads.ConfigError) as ctx:
            gads.atomic_mutate({}, "v26", "1234567890", ops)
        self.assertIn("splits at 5,000", str(ctx.exception))
        self.assertIn("10,000", str(ctx.exception))

    def test_paths_honour_xdg_variables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": f"{tmp}/cache", "XDG_STATE_HOME": f"{tmp}/state"}):
                self.assertEqual(gads.default_cache_dir(), Path(tmp) / "cache" / "google-ads-skill")
                self.assertEqual(
                    self_improve.default_ledger_path(), Path(tmp) / "state" / "google-ads-skill" / "lessons.jsonl"
                )
            env = {k: v for k, v in os.environ.items() if k not in ("XDG_CACHE_HOME", "XDG_STATE_HOME")}
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(gads.default_cache_dir(), Path.home() / ".cache" / "google-ads-skill")
                self.assertEqual(
                    self_improve.default_ledger_path(),
                    Path.home() / ".local" / "state" / "google-ads-skill" / "lessons.jsonl",
                )


class AuthTests(unittest.TestCase):
    def test_pkce_and_auth_url(self) -> None:
        verifier, challenge = gads.pkce_pair()
        import base64
        import hashlib

        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(challenge, expected)

        url = gads.build_auth_url(
            "test-client.example", "http://127.0.0.1:54321/", gads.auth_scopes(), "state123", challenge
        )
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["code_challenge"], [challenge])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["redirect_uri"], ["http://127.0.0.1:54321/"])
        self.assertEqual(query["access_type"], ["offline"])
        scopes = query["scope"][0].split()
        self.assertIn(gads.ADWORDS_SCOPE, scopes)
        self.assertIn(gads.GSC_SCOPE, scopes)
        self.assertIn(gads.GA4_SCOPE, scopes)
        self.assertEqual(gads.auth_scopes(ads_only=True), [gads.ADWORDS_SCOPE])

    def test_config_write_is_0600_and_created_from_example(self) -> None:
        fake_token = "1//" + "fake-token-for-tests-only-" + "x" * 10
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "sub" / ".google-ads.yaml"
            gads.write_refresh_token(cfg_path, fake_token, "test-client.example", "test-secret.example")
            if os.name != "nt":  # Windows has no POSIX file modes; the file is still written and read back
                self.assertEqual(os.stat(cfg_path).st_mode & 0o777, 0o600)
            cfg = gads.parse_simple_yaml(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(cfg["refresh_token"], fake_token)
            self.assertEqual(cfg["client_id"], "test-client.example")
            # Second write replaces the value in place
            gads.write_refresh_token(cfg_path, "replacement-token")
            cfg = gads.parse_simple_yaml(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(cfg["refresh_token"], "replacement-token")
            self.assertEqual(cfg_path.read_text(encoding="utf-8").count("refresh_token:"), 2)  # comment + key
            if os.name != "nt":
                self.assertEqual(os.stat(cfg_path).st_mode & 0o777, 0o600)

    def test_config_write_refuses_git_work_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            cfg_path = Path(tmp) / "google-ads.yaml"
            with self.assertRaises(gads.ConfigError):
                gads.write_refresh_token(cfg_path, "fake-token")
            self.assertFalse(cfg_path.exists())


class RsaLinterTests(unittest.TestCase):
    def test_atomic_template_rsa_passes_linter(self) -> None:
        ops = json.loads(ATOMIC_EXAMPLE.read_text(encoding="utf-8"))
        ad_op = next(op["adGroupAdOperation"]["create"]["ad"] for op in ops if "adGroupAdOperation" in op)
        spec = dict(ad_op["responsiveSearchAd"])
        spec["finalUrls"] = ad_op["finalUrls"]
        res = research_vault.lint_rsa_payload(spec)
        self.assertTrue(res["passed"], f"Template RSA failed lint: {res}")
        self.assertGreaterEqual(res["human_conversion_score"], 90)

    def test_linter_rejects_buzzwords_exclamations_and_overlength(self) -> None:
        bad_rsa = {
            "finalUrls": ["http://insecure.example.com"],
            "path1": "way-too-long-display-path",
            "headlines": [
                "Unlock Seamless Synergy!",
                "This Headline Is Way Over Thirty Characters Long",
                {"text": "Pinned Brand Only", "pinnedField": "HEADLINE_1"},
            ],
            "descriptions": [
                "Leverage our cutting-edge holistic paradigm today!!",
                "Valid second description with 5.0* across 200 reviews.",
            ],
        }
        res = research_vault.lint_rsa_payload(bad_rsa)
        self.assertFalse(res["passed"])
        joined = "\n".join(res["hard_errors"] + res["warnings"])
        self.assertIn("path1", joined)
        self.assertIn("https://", joined)
        self.assertIn("contains '!'", joined)
        self.assertIn("max 30", joined)
        self.assertIn("buzzword", joined)
        self.assertIn("HEADLINE_1", joined)
        self.assertIn("pinning one headline cuts the combinations Google can test", joined)

    def _lint_cli(self, path: Path) -> tuple[int, str]:
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "research_vault.py"), "lint-rsa", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, proc.stdout

    def test_lint_rsa_good_example_passes(self) -> None:
        rc, out = self._lint_cli(ASSETS_DIR / "examples" / "rsa-good.json")
        self.assertEqual(rc, 0, out)
        self.assertTrue(json.loads(out)["passed"])

    def test_lint_rsa_bad_example_fails_with_four_distinct_findings(self) -> None:
        rc, out = self._lint_cli(ASSETS_DIR / "examples" / "rsa-bad.json")
        self.assertEqual(rc, 1)
        result = json.loads(out)
        self.assertFalse(result["passed"])
        findings = result["hard_errors"]
        kinds = {
            "overlength": any("max 30" in f for f in findings),
            "exclamation": any("contains '!'" in f for f in findings),
            "buzzword": any("buzzword" in f for f in findings),
            "description_over_90": any("max 90" in f for f in findings),
        }
        self.assertTrue(all(kinds.values()), kinds)

    def test_lint_rsa_lints_every_rsa_inside_a_mutate_file(self) -> None:
        rc, out = self._lint_cli(ATOMIC_EXAMPLE)
        self.assertEqual(rc, 0, out)
        results = json.loads(out)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["label"].startswith("operation "))
        self.assertTrue(results[0]["passed"])

        with tempfile.TemporaryDirectory() as tmp:
            ops = json.loads(ATOMIC_EXAMPLE.read_text(encoding="utf-8"))
            bad_op = json.loads(json.dumps(next(op for op in ops if "adGroupAdOperation" in op)))
            bad_op["adGroupAdOperation"]["create"]["ad"]["responsiveSearchAd"]["headlines"][0] = {
                "text": "Best Agency Ever!"
            }
            ops.append(bad_op)
            path = Path(tmp) / "ops.json"
            path.write_text(json.dumps(ops), encoding="utf-8")
            rc, out = self._lint_cli(path)
            self.assertEqual(rc, 1)
            labels = {r["label"]: r["passed"] for r in json.loads(out)}
            self.assertEqual(labels, {f"operation {len(ops) - 2}": True, f"operation {len(ops) - 1}": False})

    def test_lint_rsa_accepts_a_list_of_specs(self) -> None:
        good = json.loads((ASSETS_DIR / "examples" / "rsa-good.json").read_text(encoding="utf-8"))
        pairs = research_vault.find_rsas([good, good])
        self.assertEqual([label for label, _ in pairs], ["rsa[0]", "rsa[1]"])

    def test_ad_library_dossier_generates_all_platforms(self) -> None:
        dossier = research_vault.build_ad_library_dossier("emergency plumber", ["competitor-one.com"], "US")
        self.assertIn("adstransparency.google.com", dossier["competitor_targets"][0]["google_ads_transparency_center"])
        self.assertIn("facebook.com/ads/library", dossier["competitor_targets"][0]["meta_ad_library"])
        self.assertIn("linkedin.com/ad-library", dossier["competitor_targets"][0]["linkedin_ad_library"])
        self.assertIn("tiktok.com", dossier["category_ad_libraries"]["tiktok_top_ads_inspiration"])


class ReviewGateTests(unittest.TestCase):
    def test_router_blocks_unapproved_urls_and_passes_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "mission-01"
            rc = triad_router.main(["plan", "--workspace", str(ws), "--mission", "Test gates", "--mode", "solo"])
            self.assertEqual(rc, 0)

            (ws / "01-research-dossier.json").write_text(
                json.dumps(
                    {
                        "vertical": "seo",
                        "competitor_ads_analyzed": [{"c": "a"}, {"c": "b"}],
                        "human_voc_quotes": ["q1", "q2", "q3"],
                    }
                ),
                encoding="utf-8",
            )
            (ws / "02-conversion-surface-manifest.json").write_text(
                json.dumps(
                    {
                        "landing_urls": ["https://www.example.com/lp/seo-services"],
                        "primary_web_conversion_label": "TEST_LABEL",
                        "website_call_forwarding_configured": True,
                        "no_untracked_exits_before_conversion": True,
                    }
                ),
                encoding="utf-8",
            )

            # 1. Mutation pointing to an unverified URL must FAIL the ads gate
            tampered_ops = json.loads(ATOMIC_EXAMPLE.read_text(encoding="utf-8"))
            for op in tampered_ops:
                if "adGroupAdOperation" in op:
                    op["adGroupAdOperation"]["create"]["ad"]["finalUrls"] = [
                        "https://www.example.com/free-untracked-tool"
                    ]
            (ws / "03-mutate-operations.json").write_text(json.dumps(tampered_ops), encoding="utf-8")
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "all"]), 3)

            # 2. Clean mutation pointing to an approved URL must PASS
            clean_ops = json.loads(ATOMIC_EXAMPLE.read_text(encoding="utf-8"))
            ops_path = ws / "03-mutate-operations.json"
            ops_path.write_text(json.dumps(clean_ops), encoding="utf-8")
            # Without a recorded validation the ads gate still refuses
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "all"]), 3)
            # Record the checksum `gads.py mutate` writes after a successful validate, then the gate passes
            record = {"checksum": gads.canonical_checksum("0000000000", clean_ops, False), "customer_id": "0000000000"}
            gads.checksum_sidecar_path(ops_path).write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "all"]), 0)

    def test_old_gate_key_is_accepted_and_default_mode_is_auto_falling_back_to_solo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "mission"
            # Default mode is auto (multi-model first); with every other model disabled it reverts to solo.
            rc = triad_router.main(["plan", "--workspace", str(ws), "--mission", "m", "--models", "none"])
            self.assertEqual(rc, 0)
            manifest = json.loads((ws / triad_router.MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertEqual(manifest["mode_requested"], "auto")
            self.assertEqual(manifest["mode_resolved"], "solo")
            self.assertTrue(manifest["fallback_reason"])
            stub = json.loads((ws / "02-conversion-surface-manifest.json").read_text(encoding="utf-8"))
            self.assertIn("no_untracked_exits_before_conversion", stub)

            (ws / "02-conversion-surface-manifest.json").write_text(
                json.dumps({"landing_urls": ["https://www.example.com/a"], "pre_form_calendar_leaks_removed": True}),
                encoding="utf-8",
            )
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "surface"]), 0)
            (ws / "02-conversion-surface-manifest.json").write_text(
                json.dumps({"landing_urls": ["https://www.example.com/a"]}), encoding="utf-8"
            )
            self.assertEqual(triad_router.main(["verify-gate", "--workspace", str(ws), "--gate", "surface"]), 3)


class SelfImproveTests(unittest.TestCase):
    def test_scrubs_pii_and_synthesizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "nested" / "dir" / "lessons.jsonl"  # parent dirs are created on write
            synthetic_cid = "999" + "-888-7777"
            synthetic_email = "ops" + "@" + "clientdomain.io"
            rc = self_improve.main(
                [
                    "--ledger",
                    str(ledger),
                    "record",
                    "--category",
                    "search_term_leak",
                    "--observation",
                    f"Account {synthetic_cid} leaked clicks for {synthetic_email}",
                    "--evidence",
                    "customers/" + "9998887777 spent $42",
                    "--guardrail",
                    "Add negative keyword [free template]",
                ]
            )
            self.assertEqual(rc, 0)
            saved = ledger.read_text(encoding="utf-8")
            self.assertNotIn(synthetic_cid, saved)
            self.assertNotIn("9998887777", saved)
            self.assertNotIn("clientdomain.io", saved)
            self.assertEqual(self_improve.main(["--ledger", str(ledger), "synthesize"]), 0)


class Ga4FunnelTests(unittest.TestCase):
    def test_missing_events_are_not_tracked_never_zero(self) -> None:
        by_page = {"/landing": {"session_start": 40, "generate_lead": 3}}
        tracking, rows = gsuite_telemetry.analyze_funnel(
            by_page,
            {"session_start", "generate_lead"},  # form_start / form_error never appear in the property
            start_event="form_start",
            submit_events=["form_submit", "generate_lead"],
            error_event="form_error",
        )
        self.assertEqual(tracking["form_start"], "not_tracked")
        self.assertEqual(tracking["form_error"], "not_tracked")
        self.assertEqual(tracking["form_submit"], "not_tracked")
        self.assertEqual(tracking["generate_lead"], "tracked")
        flags = " ".join(rows[0]["diagnostic_flags"])
        self.assertIn("NOT_TRACKED:form_start", flags)
        self.assertNotIn("ZERO_SUBMIT_FORM_FRICTION", flags)

    def test_tracked_events_still_raise_friction_flags(self) -> None:
        by_page = {"/landing": {"session_start": 40, "form_start": 9}}
        tracking, rows = gsuite_telemetry.analyze_funnel(
            by_page,
            {"session_start", "form_start", "form_submit", "form_error"},
            start_event="form_start",
            submit_events=["form_submit"],
            error_event="form_error",
        )
        self.assertEqual(tracking["form_submit"], "tracked")
        self.assertIn("ZERO_SUBMIT_FORM_FRICTION", " ".join(rows[0]["diagnostic_flags"]))

    def test_exit_event_is_optional_and_configurable(self) -> None:
        by_page = {"/landing": {"session_start": 40, "form_start": 9, "form_submit": 1, "outbound_booking": 6}}
        kwargs = {
            "start_event": "form_start",
            "submit_events": ["form_submit"],
            "error_event": "form_error",
        }
        tracked = {"session_start", "form_start", "form_submit", "form_error", "outbound_booking"}
        _, rows = gsuite_telemetry.analyze_funnel(by_page, tracked, **kwargs)
        self.assertNotIn("UNTRACKED_EXIT", " ".join(rows[0]["diagnostic_flags"]))
        _, rows = gsuite_telemetry.analyze_funnel(by_page, tracked, exit_event="outbound_booking", **kwargs)
        self.assertIn("UNTRACKED_EXIT_BEFORE_CONVERSION", " ".join(rows[0]["diagnostic_flags"]))
        _, rows = gsuite_telemetry.analyze_funnel(
            by_page, tracked - {"outbound_booking"}, exit_event="outbound_booking", **kwargs
        )
        self.assertIn("NOT_TRACKED:outbound_booking", " ".join(rows[0]["diagnostic_flags"]))


class PackagingTests(unittest.TestCase):
    def test_cli_guides_render_cleanly(self) -> None:
        self.assertEqual(gads.main(["onboarding"]), 0)
        self.assertEqual(gsuite_telemetry.main(["auth-guide"]), 0)

    def test_onboarding_has_no_retired_claims(self) -> None:
        guide = gads.ONBOARDING_GUIDE
        for retired in ("API" + " Center", "services.google.com", "EIN", "W-9", "MCC"):
            self.assertNotIn(retired, guide)
        self.assertIn("console.cloud.google.com/google/ads-apis/overview", guide)

    def test_skill_frontmatter(self) -> None:
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        front = text.split("---\n", 2)[1]
        name = None
        desc_lines: list[str] = []
        in_desc = False
        for line in front.splitlines():
            if line.startswith("name:"):
                name = line.split(":", 1)[1].strip().strip("\"'")
                in_desc = False
            elif line.startswith("description:"):
                in_desc = True
                rest = line.split(":", 1)[1].strip()
                if rest and rest not in (">", ">-", "|", "|-"):
                    desc_lines.append(rest.strip("\"'"))
            elif in_desc and line.startswith((" ", "\t")):
                desc_lines.append(line.strip())
            else:
                in_desc = False
        self.assertEqual(name, SKILL_DIR.name)
        description = " ".join(desc_lines)
        self.assertTrue(description)
        self.assertLessEqual(len(description), 1024)

    def test_every_script_runs_help(self) -> None:
        scripts = sorted(SCRIPTS_DIR.glob("*.py"))
        self.assertGreaterEqual(len(scripts), 6)
        for script in scripts:
            proc = subprocess.run(
                [sys.executable, "-B", str(script), "--help"], capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, f"{script.name}: {proc.stderr}")

    def test_manifests_parse_and_names_agree(self) -> None:
        plugin = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        gemini = json.loads((REPO_ROOT / "gemini-extension.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "google-ads")
        self.assertEqual(market["name"], "google-ads-skill")
        self.assertEqual([p["name"] for p in market["plugins"]], [plugin["name"]])
        self.assertEqual(gemini["name"], "google-ads-skill")
        self.assertEqual(plugin["version"], gemini["version"])
        self.assertEqual(plugin["description"], market["plugins"][0]["description"])
        self.assertEqual(plugin["description"], gemini["description"])

    def test_scripts_carry_pep723_header(self) -> None:
        for script in SCRIPTS_DIR.glob("*.py"):
            head = script.read_text(encoding="utf-8")[:300]
            self.assertIn('# requires-python = ">=3.11"', head, script.name)
            self.assertIn("# dependencies = []", head, script.name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
