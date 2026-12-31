#!/usr/bin/env python3
"""Capture Moovit Next public refresh JSON using the graphical Chromium setup."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

START_URL = "https://moovitapp.com/next/pt-br"
LATITUDE = -23.49246
LONGITUDE = -46.7452333
TARGET_STOPS = {
    "3854843": {
        "address": "Rua Joaquim de Oliveira Freitas, 1721",
        "expected_routes": ["8043-10", "8686-10"],
    },
    "3854823": {
        "address": "Rua Ademar Martins de Freitas, 61",
        "expected_routes": ["917H-10", "8004-10"],
    },
}
EXCLUDED_STOP = "3854822"
REFRESH_PATH = "/index/api/nearby-next/refresh"
CHALLENGE_MARKERS = (
    "access denied", "verify you are human", "captcha", "robot check",
    "request blocked", "acesso negado", "verifique se você é humano",
)
HTTP_ERROR_MARKERS = (
    "error code: 403", "403 forbidden", "internal server error",
    "this page has been moved, renamed or doesn’t exist anymore",
    "this page has been moved, renamed or doesn't exist anymore",
)


def find_stop_records(value, found):
    """Find only the exact configured stop IDs in the captured response."""
    if isinstance(value, dict):
        stop_id = value.get("id", value.get("stopId", value.get("stop_id")))
        if stop_id is not None and str(stop_id) in TARGET_STOPS:
            found[str(stop_id)] = value
        for child in value.values():
            find_stop_records(child, found)
    elif isinstance(value, list):
        for child in value:
            find_stop_records(child, found)


def _contains_stop_id(value, target):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("id", "stopId", "stop_id") and str(child) == target:
                return True
            if _contains_stop_id(child, target):
                return True
    elif isinstance(value, list):
        return any(_contains_stop_id(child, target) for child in value)
    return False


def summarize_stop_record(record, metadata):
    """Normalize Moovit's stop -> lines -> arrivals response shape."""
    line_records = record.get("lines", []) if isinstance(record, dict) else []
    routes = []
    flattened_arrivals = []

    if isinstance(line_records, list):
        for line in line_records:
            if not isinstance(line, dict):
                continue
            route = str(line.get("lineNumber", "")).strip()
            destination = line.get("destination")
            arrivals = line.get("arrivals", [])
            if not isinstance(arrivals, list):
                arrivals = []
            routes.append({
                "line_number": route or None,
                "destination": destination,
                "arrival_count": len(arrivals),
                "arrivals": arrivals,
            })
            for arrival in arrivals:
                if isinstance(arrival, dict):
                    flattened_arrivals.append({
                        "line_number": route or None,
                        "destination": destination,
                        **arrival,
                    })

    # Compatibility with an older/alternate response shape where arrivals
    # are directly attached to the stop object.
    if not routes and isinstance(record, dict):
        direct = record.get("arrivals", [])
        if isinstance(direct, list):
            flattened_arrivals.extend(
                item for item in direct if isinstance(item, dict)
            )

    observed_routes = sorted({
        item["line_number"] for item in routes if item["line_number"]
    })
    expected_routes = metadata["expected_routes"]
    expected_found = [route for route in expected_routes if route in observed_routes]
    expected_missing = [route for route in expected_routes if route not in observed_routes]

    return {
        **metadata,
        "found": record is not None,
        "observed_routes": observed_routes,
        "expected_routes_found": expected_found,
        "expected_routes_missing": expected_missing,
        "arrival_count": len(flattened_arrivals),
        "arrivals": flattened_arrivals,
        "routes": routes,
        "raw_stop_record": record,
    }


def main() -> int:
    out = Path("moovit-browser-evidence")
    out.mkdir(parents=True, exist_ok=True)
    refresh_responses = []
    document_status = None
    final_url = START_URL
    title = ""
    visible_text = ""
    page_error = None
    navigation_started = None
    commit_elapsed_ms = None
    refresh_elapsed_ms = None
    response_body_elapsed_ms = None
    domcontentloaded_elapsed_ms = None
    load_elapsed_ms = None
    refresh_request_started = None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=["--no-sandbox"])
        context = browser.new_context(
            locale="pt-BR",
            timezone_id="America/Sao_Paulo",
            geolocation={"latitude": LATITUDE, "longitude": LONGITUDE, "accuracy": 50},
        )
        context.grant_permissions(["geolocation"], origin="https://moovitapp.com")
        page = context.new_page()

        def on_request(request):
            nonlocal refresh_request_started
            if urlparse(request.url).path.endswith(REFRESH_PATH):
                refresh_request_started = time.perf_counter()

        def on_response(response):
            nonlocal refresh_elapsed_ms, response_body_elapsed_ms
            parsed = urlparse(response.url)
            if parsed.path.endswith(REFRESH_PATH):
                if refresh_request_started is not None:
                    refresh_elapsed_ms = round((time.perf_counter() - refresh_request_started) * 1000, 1)
                body_started = time.perf_counter()
                item = {
                    "url": response.url,
                    "http_status": response.status,
                    "content_type": response.headers.get("content-type"),
                    "json": None,
                    "body_error": None,
                }
                try:
                    item["json"] = response.json()
                except Exception as exc:  # diagnostic only; never record headers/cookies
                    item["body_error"] = type(exc).__name__
                response_body_elapsed_ms = round((time.perf_counter() - body_started) * 1000, 1)
                refresh_responses.append(item)

        page.on("request", on_request)
        page.on("response", on_response)
        page.on("domcontentloaded", lambda: record_domcontentloaded())
        page.on("load", lambda: record_load())
        def record_domcontentloaded():
            nonlocal domcontentloaded_elapsed_ms
            if navigation_started is not None:
                domcontentloaded_elapsed_ms = round((time.perf_counter() - navigation_started) * 1000, 1)

        def record_load():
            nonlocal load_elapsed_ms
            if navigation_started is not None:
                load_elapsed_ms = round((time.perf_counter() - navigation_started) * 1000, 1)

        try:
            response = None
            navigation_started = time.perf_counter()
            # Arm the response waiter before navigation so a very fast API
            # response cannot slip between page.goto() and the waiter.
            try:
                with page.expect_response(
                    lambda item: urlparse(item.url).path.endswith(REFRESH_PATH),
                    timeout=30000,
                ):
                    response = page.goto(START_URL, wait_until="commit", timeout=45000)
                    commit_elapsed_ms = round((time.perf_counter() - navigation_started) * 1000, 1)
            except PlaywrightTimeoutError:
                # A response timeout after navigation is handled below as a
                # missing refresh; a navigation timeout remains a page error.
                if response is None:
                    raise

            document_status = response.status if response else None
            final_url = page.url
            title = page.title()
            try:
                visible_text = page.locator("body").inner_text(timeout=5000)[:8000]
            except PlaywrightTimeoutError:
                visible_text = ""
            final_url = page.url
            page.screenshot(path=str(out / "moovit-page.png"), full_page=False)
            (out / "moovit-page.html").write_text(page.content(), encoding="utf-8")
        except Exception as exc:
            page_error = f"{type(exc).__name__}: {exc}"
        finally:
            context.close()
            browser.close()

    page_text = (title + " " + visible_text).casefold()
    challenge_hits = [marker for marker in CHALLENGE_MARKERS if marker in page_text]
    http_error_hits = [marker for marker in HTTP_ERROR_MARKERS if marker in page_text]
    valid_refresh = [
        item for item in refresh_responses
        if item["http_status"] == 200 and isinstance(item["json"], (dict, list))
    ]
    stop_records = {}
    for item in valid_refresh:
        find_stop_records(item["json"], stop_records)

    # The wrong-direction stop may naturally appear among nearby results.
    # Record its presence for audit, but never select it or fail the whole probe.
    excluded_seen = any(
        isinstance(item.get("json"), (dict, list))
        and _contains_stop_id(item["json"], EXCLUDED_STOP)
        for item in valid_refresh
    )
    report = {
        "requested_url": START_URL,
        "final_url": final_url,
        "document_http_status": document_status,
        "page_title": title,
        "page_error": page_error,
        "timings_ms": {
            "navigation_to_commit": commit_elapsed_ms,
            "navigation_to_domcontentloaded": domcontentloaded_elapsed_ms,
            "navigation_to_load": load_elapsed_ms,
            "refresh_request_to_response_headers": refresh_elapsed_ms,
            "refresh_response_body_json_parse": response_body_elapsed_ms,
        },
        "challenge_markers": challenge_hits,
        "http_error_markers": http_error_hits,
        "refresh_response_count": len(refresh_responses),
        "refresh_http_statuses": [item["http_status"] for item in refresh_responses],
        "refresh_content_types": [item["content_type"] for item in refresh_responses],
        "geolocation": {
            "latitude": LATITUDE,
            "longitude": LONGITUDE,
            "accuracy_meters": 50,
        },
        "target_stops": {},
        "excluded_wrong_direction_stop_3854822_seen": excluded_seen,
        "excluded_wrong_direction_stop_3854822_selected": False,
        "visible_text_excerpt": visible_text[:2500],
        "access_status": "blocked" if (
            challenge_hits or http_error_hits or
            (document_status is not None and document_status >= 400)
        ) else (
            "accessible" if document_status and document_status < 400 else "unknown"
        ),
    }

    for stop_id, metadata in TARGET_STOPS.items():
        record = stop_records.get(stop_id)
        report["target_stops"][stop_id] = summarize_stop_record(record, metadata)

    safe_payload = {
        "responses": [
            {
                "http_status": item["http_status"],
                "content_type": item["content_type"],
                "json": item["json"],
                "body_error": item["body_error"],
            }
            for item in refresh_responses
        ]
    }
    (out / "moovit-refresh-response.json").write_text(
        json.dumps(safe_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "moovit-browser-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if report["access_status"] != "accessible":
        if http_error_hits:
            print("MOOVIT_RETURNED_ERROR_PAGE: " + "; ".join(http_error_hits), file=sys.stderr)
        else:
            print("MOOVIT_PAGE_NOT_ACCESSIBLE", file=sys.stderr)
        return 2
    if not valid_refresh:
        print("MOOVIT_REFRESH_JSON_NOT_CAPTURED", file=sys.stderr)
        return 3
    missing = [stop_id for stop_id, data in report["target_stops"].items() if not data["found"]]
    if missing:
        print("MOOVIT_TARGET_STOPS_NOT_FOUND: " + ",".join(missing), file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
