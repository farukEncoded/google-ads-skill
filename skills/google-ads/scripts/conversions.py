#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""conversions.py — offline conversion uploads through the Google Data Manager API (stdlib only).

Google directs new offline-conversion and enhanced-conversions-for-leads integrations to the Data Manager API
(https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events). Field names and
enums below come from the discovery document at https://datamanager.googleapis.com/$discovery/rest?version=v1.

Subcommands:
  lint    --input F   offline checks only
  build   --input F   print the request bodies, no network
  upload  --input F   events:ingest with validateOnly=true; real ingest only with --send
  status  --request-id ID | --last   request status and diagnostics, mapped back to input rows

Raw identifiers are normalised and SHA-256 hashed (gads.py helpers) before they leave the machine.
Exit codes: 0 ok, 2 local validation, 3 API 4xx (or exhausted 5xx / ambiguous send), 4 quota, 5 auth.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import gads  # noqa: E402

DM_VERSION = "v1"
API_BASE = f"https://datamanager.googleapis.com/{DM_VERSION}"
DM_SCOPE = "https://www.googleapis.com/auth/datamanager"
CHUNK_SIZE = 2000  # documented limit: https://developers.google.com/data-manager/api/limits
MAX_ATTEMPTS = 5
GCLID_WARN_DAYS = 85  # Google keeps GCLIDs about 90 days; verify at upload time
IDENTIFIER_ONLY_WARN_DAYS = 60  # Help Center states about 63 days for identifier-only (enhanced conversions for leads)
RESCOPE_MESSAGE = "Missing the Data Manager scope: rerun `gads.py auth` (it now requests the Data Manager scope)."
CONSENT_NOTE = "EEA and UK users require consent signals for Google Ads to accept their conversions."

EXIT_OK, EXIT_VALIDATION, EXIT_API, EXIT_QUOTA, EXIT_AUTH = 0, 2, 3, 4, 5

CLICK_ID_FIELDS = ("gclid", "wbraid", "gbraid")  # precedence: GCLID, then WBRAID, then GBRAID
CONSENT_VALUES = {"GRANTED": "CONSENT_GRANTED", "DENIED": "CONSENT_DENIED", "UNSPECIFIED": "CONSENT_STATUS_UNSPECIFIED"}


class ExitError(Exception):
    def __init__(self, code: int, message: str, detail: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


class DmHttpError(Exception):
    def __init__(self, status: int, payload: Any, retry_after: float | None = None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.payload = payload
        self.retry_after = retry_after


class DmNetworkError(Exception):
    """Timeout or connection failure: the server may or may not have processed the request."""


# ---------------------------------------------------------------- input


def load_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8-sig")
    stripped = text.lstrip()
    if path.suffix.lower() == ".csv" or (stripped and not stripped.startswith("{") and not stripped.startswith("[")):
        reader = csv.DictReader(text.splitlines())
        return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]
    if stripped.startswith("["):
        data = json.loads(text)
        if not isinstance(data, list):
            raise ExitError(EXIT_VALIDATION, "JSON input must be an array of objects or JSON Lines.")
        return [dict(r) for r in data]
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ExitError(EXIT_VALIDATION, f"Line {n} is not valid JSON: {exc.msg}") from None
    return rows


def _text(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    return "" if value is None else str(value).strip()


def parse_event_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _consent(value: str) -> str | None:
    """Return GRANTED/DENIED/UNSPECIFIED, or None when the value is not recognised."""
    v = value.strip().upper().removeprefix("CONSENT_")
    if v == "STATUS_UNSPECIFIED":
        v = "UNSPECIFIED"
    return v if v in CONSENT_VALUES else None


# ---------------------------------------------------------------- lint and event building


def prepare_rows(
    rows: list[dict[str, Any]],
    now: datetime | None = None,
    default_consent: str | None = None,
) -> dict[str, Any]:
    """Validate rows and build Data Manager events. Pure function, no network.

    Returns {"events": [(row_number, event)], "errors": [...], "warnings": [...], "dropped": [...]}.
    Row numbers are 1-based positions of data rows in the input file.
    """
    now = now or datetime.now(UTC)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    events: list[tuple[int, dict[str, Any]]] = []
    seen_tx: dict[str, int] = {}
    missing_consent_rows: list[int] = []

    def err(n: int, field: str, msg: str) -> None:
        errors.append({"row": n, "field": field, "message": msg})

    def warn(n: int, field: str, msg: str) -> None:
        warnings.append({"row": n, "field": field, "message": msg})

    for n, row in enumerate(rows, 1):
        row_errors_before = len(errors)

        raw_time = _text(row, "event_time")
        event_time = parse_event_time(raw_time) if raw_time else None
        if not raw_time:
            err(n, "event_time", "event_time is required (RFC 3339, for example 2026-11-20T14:30:00-08:00).")
        elif event_time is None:
            err(n, "event_time", f"event_time {raw_time!r} is not RFC 3339 with a UTC offset.")
        elif event_time > now:
            err(n, "event_time", "event_time is in the future.")

        tx = _text(row, "transaction_id")
        if not tx:
            err(n, "transaction_id", "transaction_id is required by this tool (it makes resends safe).")
        elif tx in seen_tx:
            err(n, "transaction_id", f"duplicate transaction_id {tx!r} (first seen on row {seen_tx[tx]}).")
        else:
            seen_tx[tx] = n

        click_ids = {k: _text(row, k) for k in CLICK_ID_FIELDS if _text(row, k)}
        chosen_click = next(({k: click_ids[k]} for k in CLICK_ID_FIELDS if k in click_ids), {})
        if len(click_ids) > 1:
            warn(
                n,
                "click_id",
                f"several click ids present; only {next(iter(chosen_click))} is sent (GCLID, WBRAID, GBRAID).",
            )

        identifiers: list[dict[str, Any]] = []
        email_raw = _text(row, "email")
        if email_raw:
            norm = gads.normalize_email_for_ec(email_raw)
            if norm:
                identifiers.append({"emailAddress": gads.sha256_norm(norm)})
            else:
                warn(n, "email", "email could not be normalised and was skipped.")
        phone_raw = _text(row, "phone")
        if phone_raw:
            norm = gads.normalize_phone_e164(phone_raw)
            if norm:
                identifiers.append({"phoneNumber": gads.sha256_norm(norm)})
            else:
                warn(n, "phone", "phone could not be converted to E.164 and was skipped.")
        first, last = _text(row, "first_name"), _text(row, "last_name")
        postal, country = _text(row, "postal_code"), _text(row, "country")
        if any((first, last, postal, country)):
            if all((first, last, postal, country)):
                identifiers.append(
                    {
                        "address": {
                            "givenName": gads.sha256_norm(first.lower()),
                            "familyName": gads.sha256_norm(last.lower()),
                            "regionCode": country.upper(),  # not hashed
                            "postalCode": postal,  # not hashed
                        }
                    }
                )
            else:
                warn(n, "address", "an address needs first_name, last_name, postal_code and country; skipped.")

        if not chosen_click and not identifiers:
            err(
                n,
                "identifier",
                "no identifier: provide gclid, gbraid, wbraid, or a usable email, phone or full address.",
            )

        value_raw, currency = _text(row, "conversion_value"), _text(row, "currency").upper()
        value: float | None = None
        if value_raw:
            try:
                value = float(value_raw)
                if value < 0:
                    raise ValueError
            except ValueError:
                err(n, "conversion_value", f"conversion_value {value_raw!r} is not a non-negative number.")
            if not currency:
                err(n, "currency", "currency (ISO 4217) is required when conversion_value is set.")

        consent: dict[str, str] = {}
        for column, api_key in (
            ("consent_ad_user_data", "adUserData"),
            ("consent_ad_personalization", "adPersonalization"),
        ):
            raw = _text(row, column)
            if not raw:
                continue
            parsed = _consent(raw)
            if parsed is None:
                err(n, column, f"{column} must be GRANTED, DENIED or UNSPECIFIED.")
            else:
                consent[api_key] = CONSENT_VALUES[parsed]
        if not consent and not default_consent:
            missing_consent_rows.append(n)

        if event_time is not None and event_time <= now:
            age = (now - event_time).days
            if chosen_click.get("gclid") and age > GCLID_WARN_DAYS:
                warn(
                    n,
                    "event_time",
                    f"GCLID row is {age} days old; GCLIDs are kept about 90 days, so this may not import.",
                )
            elif not chosen_click and age > IDENTIFIER_ONLY_WARN_DAYS:
                warn(n, "event_time", f"identifier-only row is {age} days old; these import for about 63 days.")

        denied = consent.get("adUserData") == "CONSENT_DENIED" or (
            "adUserData" not in consent and default_consent == "DENIED"
        )
        if denied:
            dropped.append({"row": n, "reason": "consent_ad_user_data is DENIED; row dropped and not sent."})
            continue
        if len(errors) > row_errors_before or event_time is None:
            continue

        event: dict[str, Any] = {
            "destinationReferences": ["d1"],
            "eventTimestamp": event_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "transactionId": tx,
            "eventSource": "WEB",
        }
        if value is not None:
            event["conversionValue"] = value
            event["currency"] = currency
        if chosen_click:
            event["adIdentifiers"] = chosen_click
        if identifiers:
            event["userData"] = {"userIdentifiers": identifiers}
        if consent:
            event["consent"] = consent
        events.append((n, event))

    if missing_consent_rows and not default_consent:
        warnings.append(
            {
                "row": None,
                "field": "consent",
                "message": (
                    f"{len(missing_consent_rows)} row(s) carry no consent columns. {CONSENT_NOTE} "
                    "Add consent_ad_user_data / consent_ad_personalization, or pass --default-consent GRANTED|DENIED."
                ),
                "rows": missing_consent_rows[:50],
            }
        )
    return {"events": events, "errors": errors, "warnings": warnings, "dropped": dropped}


def build_requests(
    events: list[tuple[int, dict[str, Any]]],
    *,
    operating_account: str,
    login_account: str,
    conversion_action_id: str,
    validate_only: bool,
    default_consent: str | None = None,
) -> list[dict[str, Any]]:
    """Chunk events at 2,000 per request. Each request is paired with the input row numbers it carries."""
    destination = {
        "reference": "d1",
        "operatingAccount": {"accountType": "GOOGLE_ADS", "accountId": operating_account},
        "loginAccount": {"accountType": "GOOGLE_ADS", "accountId": login_account},
        "productDestinationId": conversion_action_id,
    }
    requests = []
    for start in range(0, len(events), CHUNK_SIZE):
        chunk = events[start : start + CHUNK_SIZE]
        body: dict[str, Any] = {
            "destinations": [destination],
            "encoding": "HEX",
            "validateOnly": validate_only,
            "events": [ev for _, ev in chunk],
        }
        if default_consent:
            body["consent"] = {
                "adUserData": CONSENT_VALUES[default_consent],
                "adPersonalization": CONSENT_VALUES[default_consent],
            }
        requests.append({"row_ids": [n for n, _ in chunk], "body": body})
    return requests


# ---------------------------------------------------------------- transport


def _extract_error(payload: Any) -> Any:
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        return payload["error"]
    return payload


def _send(method: str, url: str, token: str, body: dict[str, Any] | None, timeout: float = 60) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw_err)
        except json.JSONDecodeError:
            payload = {"error": {"message": raw_err[:500]}}
        retry_after = None
        try:
            retry_after = float(exc.headers.get("Retry-After", "")) if exc.headers else None
        except ValueError:
            retry_after = None
        raise DmHttpError(exc.code, payload, retry_after) from None
    except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
        raise DmNetworkError(str(getattr(exc, "reason", exc))) from None


def call_api(
    cfg: dict[str, str],
    method: str,
    url: str,
    body: dict[str, Any] | None,
    *,
    retry_server_errors: bool,
    retry_network: bool,
) -> dict[str, Any]:
    """One logical call with token refresh and bounded retries. Never prints the token."""
    refreshed = False
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            token = gads.mint_access_token(cfg)
        except gads.ConfigError as exc:
            raise ExitError(EXIT_AUTH, f"Authentication failed: {exc}") from None
        try:
            return _send(method, url, token, body)
        except DmHttpError as exc:
            if exc.status == 401 and not refreshed:
                refreshed = True
                gads.mint_access_token(cfg, force=True)
                continue
            retryable = exc.status == 429 or (retry_server_errors and exc.status >= 500)
            if retryable and attempt < MAX_ATTEMPTS:
                base = exc.retry_after or min(32.0, 1.5 * (2 ** (attempt - 1)))
                delay = random.uniform(base * 0.5, base * 1.25)
                print(
                    f"[conversions] HTTP {exc.status}; retrying in {delay:.1f}s ({attempt}/{MAX_ATTEMPTS}).",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            raise
        except DmNetworkError:
            if retry_network and attempt < MAX_ATTEMPTS:
                time.sleep(random.uniform(1.0, 3.0) * attempt)
                continue
            raise
    raise ExitError(EXIT_API, "Exhausted retry attempts.")


def classify_http_error(exc: DmHttpError) -> ExitError:
    error = _extract_error(exc.payload)
    text = json.dumps(error)
    if exc.status in (401, 403):
        if "scope" in text.lower() or "SCOPE" in text:
            return ExitError(EXIT_AUTH, RESCOPE_MESSAGE, error)
        return ExitError(EXIT_AUTH, f"Authentication or permission failure (HTTP {exc.status}).", error)
    if exc.status == 429:
        return ExitError(
            EXIT_QUOTA, "Quota or rate limit hit (HTTP 429). For a daily quota, wait until midnight Pacific.", error
        )
    return ExitError(EXIT_API, f"Data Manager API returned HTTP {exc.status}.", error)


# ---------------------------------------------------------------- ledger


def default_ledger_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "google-ads-skill" / "conversions-ledger.jsonl"


def ledger_append(path: Path, record: dict[str, Any]) -> None:
    gads._ensure_private_dir(path.parent)
    new = not path.exists()
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
    if new and os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def ledger_read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


# ---------------------------------------------------------------- commands


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2))


def _require_accounts(args: argparse.Namespace) -> tuple[str, str, str]:
    operating = str(args.operating_account).strip()
    if not (operating.isdigit() and len(operating) == 10):
        raise ExitError(
            EXIT_VALIDATION,
            "--operating-account must be the 10-digit Google Ads account that owns the conversion action.",
        )
    login = str(args.login_account).strip() or operating
    if not login.isdigit():
        raise ExitError(EXIT_VALIDATION, "--login-account must be digits only.")
    action = str(args.conversion_action_id).strip()
    if not action.isdigit():
        raise ExitError(EXIT_VALIDATION, "--conversion-action-id must be the numeric conversion action ID.")
    return operating, login, action


def _apply_locale_from_config(args: argparse.Namespace) -> None:
    """Pick up phone_country_code from the credential config, so 10-digit numbers get the right country code."""
    cfg_path = getattr(args, "config", None)
    if not cfg_path:
        return
    try:
        gads.load_config(Path(cfg_path))
    except gads.ConfigError:
        pass  # lint and build work without credentials; GOOGLE_ADS_PHONE_COUNTRY_CODE still applies


def _prepared(args: argparse.Namespace) -> dict[str, Any]:
    _apply_locale_from_config(args)
    rows = load_rows(Path(args.input))
    return prepare_rows(rows, default_consent=getattr(args, "default_consent", None))


def cmd_lint(args: argparse.Namespace) -> int:
    result = _prepared(args)
    ok = not result["errors"] and not result["dropped"]
    _emit(
        {
            "ok": ok,
            "rows_checked": len(load_rows(Path(args.input))),
            "rows_ready": len(result["events"]),
            "errors": result["errors"],
            "warnings": result["warnings"],
            "dropped": result["dropped"],
        }
    )
    return EXIT_OK if ok else EXIT_VALIDATION


def cmd_build(args: argparse.Namespace) -> int:
    operating, login, action = _require_accounts(args)
    result = _prepared(args)
    if result["errors"]:
        _emit({"ok": False, "errors": result["errors"], "warnings": result["warnings"], "dropped": result["dropped"]})
        return EXIT_VALIDATION
    requests = build_requests(
        result["events"],
        operating_account=operating,
        login_account=login,
        conversion_action_id=action,
        validate_only=True,
        default_consent=args.default_consent,
    )
    _emit(
        {
            "ok": True,
            "note": "Bodies are shown with validateOnly true; `upload --send` flips it to false.",
            "warnings": result["warnings"],
            "dropped": result["dropped"],
            "requests": [r["body"] for r in requests],
        }
    )
    return EXIT_OK


def cmd_upload(args: argparse.Namespace) -> int:
    operating, login, action = _require_accounts(args)
    result = _prepared(args)
    if result["errors"]:
        _emit({"ok": False, "errors": result["errors"], "warnings": result["warnings"], "dropped": result["dropped"]})
        return EXIT_VALIDATION
    if not result["events"]:
        _emit(
            {"ok": False, "message": "No sendable rows.", "dropped": result["dropped"], "warnings": result["warnings"]}
        )
        return EXIT_VALIDATION
    send = bool(args.send)
    if send:
        try:
            permitted = gads.policy.unattended_permits("conversions.upload", gads.policy.load_policy())
        except gads.policy.PolicyError as exc:
            raise ExitError(EXIT_VALIDATION, str(exc)) from None
        if not permitted:
            raise ExitError(
                EXIT_VALIDATION,
                "Refusing --send in unattended mode: add conversions.upload to unattended_allow in the policy.",
            )
    requests = build_requests(
        result["events"],
        operating_account=operating,
        login_account=login,
        conversion_action_id=action,
        validate_only=not send,
        default_consent=args.default_consent,
    )
    try:
        cfg = gads.load_config(Path(args.config))
    except gads.ConfigError as exc:
        raise ExitError(EXIT_AUTH, str(exc)) from None

    ledger = Path(args.ledger) if args.ledger else default_ledger_path()
    chunks_out: list[dict[str, Any]] = []
    exit_code = EXIT_OK
    for index, req in enumerate(requests):
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "chunk": index,
            "row_ids": req["row_ids"],
            "operating_account": operating,
            "conversion_action_id": action,
            "mode": "send" if send else "validate_only",
        }
        entry: dict[str, Any] = {"chunk": index, "rows": len(req["row_ids"])}
        try:
            response = call_api(
                cfg,
                "POST",
                f"{API_BASE}/events:ingest",
                req["body"],
                retry_server_errors=not send,
                retry_network=not send,
            )
        except DmHttpError as exc:
            problem = classify_http_error(exc)
            entry.update({"outcome": "rejected", "http_status": exc.status, "error": problem.detail})
            record.update({"outcome": "rejected", "http_status": exc.status})
            if exc.status >= 500 and send:
                entry["outcome"] = record["outcome"] = "unknown"
                entry["next"] = (
                    "Server error on a real send: the chunk may have been processed. "
                    "Run `status` or resend (transaction_id makes a resend safe)."
                )
            chunks_out.append(entry)
            if send:
                ledger_append(ledger, record)
            exit_code = problem.code
            break
        except DmNetworkError as exc:
            entry.update({"outcome": "unknown", "error": f"network error or timeout: {exc}"})
            record.update({"outcome": "unknown"})
            if send:
                entry["next"] = (
                    "The request may have been processed. Run `conversions.py status --last` before resending; "
                    "transaction_id makes a resend safe."
                )
                ledger_append(ledger, record)
            chunks_out.append(entry)
            exit_code = EXIT_API
            break
        entry.update({"outcome": "accepted" if send else "validated"})
        if response.get("requestId"):
            entry["request_id"] = record["request_id"] = response["requestId"]
        if response.get("fieldWarnings"):
            entry["field_warnings"] = response["fieldWarnings"]
        record["outcome"] = "accepted" if send else "validated"
        if send:
            ledger_append(ledger, record)
        chunks_out.append(entry)

    out: dict[str, Any] = {
        "ok": exit_code == EXIT_OK,
        "mode": "send" if send else "validate_only",
        "chunks": chunks_out,
        "dropped": result["dropped"],
        "warnings": result["warnings"],
    }
    if send:
        out["ledger"] = str(ledger)
        out["next"] = "Accepted means received, not processed. Run `conversions.py status --last` after a few minutes."
    else:
        out["next"] = "Validation only. Nothing was ingested; add --send to upload for real."
    _emit(out)
    if exit_code != EXIT_OK:
        last = chunks_out[-1] if chunks_out else {}
        print(f"[conversions] stopped at chunk {last.get('chunk')}: {last.get('outcome')}", file=sys.stderr)
    return exit_code


def cmd_status(args: argparse.Namespace) -> int:
    ledger = Path(args.ledger) if args.ledger else default_ledger_path()
    records = ledger_read(ledger)
    request_id = args.request_id
    if args.last:
        with_ids = [r for r in records if r.get("request_id")]
        if not with_ids:
            raise ExitError(EXIT_VALIDATION, f"No request id in the ledger at {ledger}. Pass --request-id.")
        request_id = with_ids[-1]["request_id"]
    matched = next((r for r in reversed(records) if r.get("request_id") == request_id), None)
    try:
        cfg = gads.load_config(Path(args.config))
    except gads.ConfigError as exc:
        raise ExitError(EXIT_AUTH, str(exc)) from None
    url = f"{API_BASE}/requestStatus:retrieve?{urllib.parse.urlencode({'requestId': request_id})}"
    try:
        response = call_api(cfg, "GET", url, None, retry_server_errors=True, retry_network=True)
    except DmHttpError as exc:
        raise classify_http_error(exc) from None
    except DmNetworkError as exc:
        raise ExitError(EXIT_API, f"Network error: {exc}") from None

    row_ids = (matched or {}).get("row_ids", [])

    def map_rows(indices: list[int]) -> list[int | None]:
        return [row_ids[i] if 0 <= i < len(row_ids) else None for i in indices]

    destinations = []
    for dest in response.get("requestStatusPerDestination", []):
        errors = []
        for item in (dest.get("errorInfo") or {}).get("errorCounts", []):
            indices = item.get("recordIndices", [])
            errors.append(
                {
                    "reason": item.get("reason"),
                    "record_count": item.get("recordCount"),
                    "record_indices": indices,
                    "input_rows": map_rows(indices) if matched else None,
                }
            )
        warns = []
        for item in (dest.get("warningInfo") or {}).get("warningCounts", []):
            indices = item.get("recordIndices", [])
            warns.append(
                {
                    "reason": item.get("reason"),
                    "record_count": item.get("recordCount"),
                    "record_indices": indices,
                    "input_rows": map_rows(indices) if matched else None,
                }
            )
        destinations.append(
            {
                "request_status": dest.get("requestStatus"),
                "events_ingested": (dest.get("eventsIngestionStatus") or {}).get("recordCount"),
                "errors": errors,
                "warnings": warns,
            }
        )
    _emit(
        {
            "request_id": request_id,
            "ledger_match": bool(matched),
            "note": None if matched else "Request not in the ledger, so failed indices cannot be mapped to input rows.",
            "destinations": destinations,
        }
    )
    return EXIT_OK


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--operating-account", default="", help="Google Ads account (digits only) that owns the conversion action."
    )
    common.add_argument(
        "--login-account", default="", help="Account where the credential is a user (default: operating account)."
    )
    common.add_argument(
        "--conversion-action-id", default="", help="Numeric conversion action ID (not the resource name)."
    )
    common.add_argument(
        "--config", default=str(gads.DEFAULT_CONFIG_PATH), help="Credential file (default: the gads.py one)."
    )
    common.add_argument(
        "--ledger",
        default="",
        help="JSONL ledger path (default: $XDG_STATE_HOME/google-ads-skill/conversions-ledger.jsonl).",
    )

    parser = argparse.ArgumentParser(description="Upload offline conversions through the Data Manager API.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", parents=[common], help="Offline checks only.")
    p.add_argument("--input", required=True, help="CSV or JSON Lines file, one conversion per row.")
    p.add_argument("--default-consent", choices=["GRANTED", "DENIED"], help="Request-level consent for rows with none.")
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser("build", parents=[common], help="Print request bodies; no network.")
    p.add_argument("--input", required=True)
    p.add_argument("--default-consent", choices=["GRANTED", "DENIED"])
    p.set_defaults(func=cmd_build)

    p = sub.add_parser(
        "upload", parents=[common], help="events:ingest with validateOnly true; --send for a real ingest."
    )
    p.add_argument("--input", required=True)
    p.add_argument("--default-consent", choices=["GRANTED", "DENIED"])
    p.add_argument("--send", action="store_true", help="Really ingest (validateOnly false).")
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("status", parents=[common], help="Request status and diagnostics.")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--request-id")
    group.add_argument("--last", action="store_true", help="Use the newest request id in the ledger.")
    p.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ExitError as exc:
        _emit({"ok": False, "error": exc.message, **({"detail": exc.detail} if exc.detail is not None else {})})
        return exc.code
    except (OSError, ValueError) as exc:
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return EXIT_VALIDATION


if __name__ == "__main__":
    raise SystemExit(main())
