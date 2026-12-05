"""Bounded, READ-ONLY API responsiveness test through APIM (not a stress test).

Calls GET students/{id}/fee as the Administrator, ONE request at a time, in three small stages
(5, 10, 15 requests; each stage in its own 70 s window, so at most 15 calls/minute: under the APIM limit of 20 per 60 s).
30 distinct synthetic IDs are spread over the seeded table (28 generated SG##### plus S001 and S024); nothing is repeated.
It never writes (GET only), never calls the Function URL directly, and never prints the token or the APIM key
(APIM_SUBSCRIPTION_KEY env var, same as the other tools). It stops at the first non-200 (including 429), wrong data,
or a latency above 15 s (the first request is exempt: cold start). It does NOT show concurrent-user capacity.

Usage (from api/):
  .\\.venv\\Scripts\\python.exe tools\\load_test_readonly.py --plan       # offline: print the plan, send nothing
  .\\.venv\\Scripts\\python.exe tools\\load_test_readonly.py              # sign in as Administrator in the browser, then run
Correctness check: generated students are compared with the seed tool's deterministic values for --seed-date (the India
date on which `seed_scale_students.py --execute` ran; default 2026-12-05); every record's status is checked against the status rule.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fee_api.status import compute_status  # noqa: E402
from tools.deployed_api_check import APIM_HOST, KEY_ENV, acquire_token, check_base_url, real_http  # noqa: E402
from tools.seed_scale_students import generate_student  # noqa: E402

BASE_URL = "https://apim-feemgmt-dwbvgl.azure-api.net/fee/"
DEFAULT_SEED_DATE = date(2026, 12, 5)
STAGES = [(5, 2.0), (10, 4.0), (15, 4.0)]  # (requests, seconds between requests)
STAGE_WINDOW = 70.0                        # each stage starts at least this long after the previous one started
LATENCY_STOP = 15.0                        # seconds; the first request is exempt
MAX_PER_STAGE = 15
GENERATED_MAX = 4976
STATUSES = ("Paid", "Overdue", "Partially Paid")
HttpFn = Callable[[str, dict, int], tuple]


def pick_ids(generated: int = 28, generated_max: int = GENERATED_MAX) -> list[str]:
    """Distinct synthetic IDs spread over the table, plus two original sample students."""
    ids = [f"SG{round(1 + i * ((generated_max - 1) / (generated - 1))):05d}" for i in range(generated)]
    ids += ["S001", "S024"]
    if len(set(ids)) != len(ids):
        raise ValueError("ID list is not distinct")
    return ids


def check_record(sid: str, body: bytes, seed_date: date) -> tuple[bool, Optional[str]]:
    """(correct, api status). Never raises on bad bodies."""
    try:
        d = json.loads(body)
        status = d["status"]
        expected_status = compute_status(Decimal(str(d["totalFee"])), Decimal(str(d["paidAmount"])),
                                         date.fromisoformat(d["dueDate"]), date.fromisoformat(d["asOf"]))
        ok = d["studentId"] == sid and status == expected_status and status in STATUSES
        if sid.startswith("SG"):
            exp = generate_student(int(sid[2:]), seed_date)
            ok = ok and (Decimal(str(d["totalFee"])) == exp.total_fee and Decimal(str(d["paidAmount"])) == exp.paid_amount
                         and d["dueDate"] == exp.due_date.isoformat())
        return bool(ok), status
    except Exception:  # noqa: BLE001 - a malformed response simply counts as incorrect
        return False, None


def run_load(token: str, key: str, http: HttpFn = real_http, base_url: str = BASE_URL, seed_date: date = DEFAULT_SEED_DATE,
             stages=STAGES, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
             timer: Callable[[], float] = time.perf_counter, say: Callable[[str], None] = print) -> tuple[list[dict], Optional[str]]:
    if not APIM_HOST.match(check_base_url(base_url)):
        raise ValueError("the load test only runs through the APIM gateway")
    if not key:
        raise ValueError(f"{KEY_ENV} is required")
    if any(n > MAX_PER_STAGE or n * 1 < 1 for n, _ in stages):
        raise ValueError(f"at most {MAX_PER_STAGE} requests per stage")
    ids = pick_ids()
    if sum(n for n, _ in stages) > len(ids):
        raise ValueError("not enough distinct IDs for this plan")
    headers = {"Authorization": "Bearer " + token, "Ocp-Apim-Subscription-Key": key, "Accept": "application/json"}
    results: list[dict] = []
    stop: Optional[str] = None
    k = 0
    for si, (n, gap) in enumerate(stages, 1):
        started = clock()
        say(f"stage {si}: {n} requests, {gap:g}s apart")
        for j in range(n):
            sid = ids[k]
            k += 1
            t0 = timer()
            try:
                status, body = http(f"{base_url}students/{sid}/fee", headers, 30)
            except Exception:  # noqa: BLE001 - never echo exception text (could contain URL/headers)
                status, body = -1, b""
            secs = timer() - t0
            correct, api_status = (check_record(sid, body, seed_date) if status == 200 else (None, None))
            results.append({"id": sid, "stage": si, "status": status, "secs": secs, "correct": correct, "api_status": api_status})
            say(f"  #{k:02d} {sid} HTTP {status} {secs * 1000:.0f} ms correct={correct}")
            if status != 200:
                stop = f"non-200 ({status}) at request {k}"
            elif secs > LATENCY_STOP and k > 1:
                stop = f"latency {secs:.1f}s at request {k}"
            elif correct is not True:
                stop = f"incorrect data at request {k}"
            if stop:
                return results, stop
            if j < n - 1:
                sleep(gap)
        if si < len(stages):
            wait = STAGE_WINDOW - (clock() - started)
            if wait > 0:
                sleep(wait)
    return results, None


def summarize(results: list[dict], stop: Optional[str], say: Callable[[str], None] = print) -> None:
    ok = [r for r in results if r["status"] == 200]
    codes: dict = {}
    for r in results:
        codes[r["status"]] = codes.get(r["status"], 0) + 1
    say("== SUMMARY")
    say(f"stopped early: {stop}")
    say(f"requests sent: {len(results)} | HTTP 200: {len(ok)} | 429: {codes.get(429, 0)} | other non-200: "
        f"{sum(v for c, v in codes.items() if c not in (200, 429))}")
    say(f"status codes: {codes} | error rate: {100 * (len(results) - len(ok)) / max(1, len(results)):.1f}%")

    def p95(xs):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]
    if ok:
        lat = [r["secs"] * 1000 for r in ok]
        say(f"latency ms (all 200s): avg {statistics.mean(lat):.0f} median {statistics.median(lat):.0f} p95 {p95(lat):.0f} "
            f"max {max(lat):.0f} min {min(lat):.0f}")
        say(f"first request ms (cold-start candidate): {lat[0]:.0f}")
        if len(lat) > 1:
            rest = lat[1:]
            say(f"latency ms excluding first: avg {statistics.mean(rest):.0f} median {statistics.median(rest):.0f} "
                f"p95 {p95(rest):.0f} max {max(rest):.0f}")
    say(f"correct fee data/status: {sum(1 for r in ok if r['correct'] is True)} of {len(ok)}")
    mix: dict = {}
    for r in ok:
        mix[r["api_status"]] = mix.get(r["api_status"], 0) + 1
    say(f"statuses returned: {mix}")


def main(argv=None, token_provider=None, http: HttpFn = real_http, sleep: Callable[[float], None] = time.sleep) -> int:
    ap = argparse.ArgumentParser(description="Bounded read-only API responsiveness test through APIM (token and key never printed).")
    ap.add_argument("--plan", action="store_true", help="offline: print the plan and send nothing")
    ap.add_argument("--base-url", default=BASE_URL)
    ap.add_argument("--seed-date", default=DEFAULT_SEED_DATE.isoformat(), help="India date when the seed ran (YYYY-MM-DD)")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--settings", default=str(Path(__file__).resolve().parent.parent / "local.settings.json"))
    args = ap.parse_args(argv)
    try:
        check_base_url(args.base_url)
        if not APIM_HOST.match(args.base_url):
            raise ValueError("the load test only runs through the APIM gateway (https://apim-.../fee/)")
        seed_date = date.fromisoformat(args.seed_date)
    except ValueError as exc:
        print(f"FAIL  {exc}")
        return 2
    if args.plan:
        ids = pick_ids()
        print(f"PLAN (nothing sent): {sum(n for n, _ in STAGES)} GET requests via {args.base_url}")
        for i, (n, gap) in enumerate(STAGES, 1):
            print(f"  stage {i}: {n} requests, {gap:g}s apart (window {STAGE_WINDOW:g}s)")
        print(f"  IDs: {ids[0]} .. {ids[-3]} (generated, spread) + {ids[-2]}, {ids[-1]}")
        return 0
    key = os.environ.get(KEY_ENV)
    if not key:
        print(f"FAIL  {KEY_ENV} is not set; nothing was sent")
        return 2
    token = (token_provider or acquire_token)("admin", args.timeout, Path(args.settings))
    if not token:
        return 2
    try:
        results, stop = run_load(token, key, http, args.base_url, seed_date, sleep=sleep)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL  {type(exc).__name__}")
        return 1
    finally:
        token = key = None
    summarize(results, stop)
    return 0 if stop is None and results else 1


if __name__ == "__main__":
    sys.exit(main())
