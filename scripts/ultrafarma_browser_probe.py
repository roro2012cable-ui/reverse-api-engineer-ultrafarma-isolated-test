#!/usr/bin/env python3
"""Read-only Chromium check of the public Ultrafarma search page."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from time import perf_counter
from urllib.parse import quote_plus

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

BASE = "https://www.ultrafarma.com.br"
CHALLENGE_PHRASES = (
    "verify you are human", "access denied", "just a moment",
    "verifique se você é humano", "captcha",
)
PRODUCT_SELECTOR = ".product-item, [data-product-id]"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("query", nargs="+")
    parser.add_argument("--output-dir", default="ultrafarma-browser-evidence")
    args = parser.parse_args()
    query = " ".join(args.query).strip()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    url = f"{BASE}/busca?q={quote_plus(query)}&pagina=1"

    timings = {}
    total_started = perf_counter()
    with sync_playwright() as p:
        launch_started = perf_counter()
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        timings["browser_launch_ms"] = round((perf_counter() - launch_started) * 1000, 1)
        page = browser.new_page(locale="pt-BR", viewport={"width": 1440, "height": 1000})
        try:
            navigation_started = perf_counter()
            response = page.goto(url, wait_until="commit", timeout=45000)
            timings["navigation_to_response_commit_ms"] = round(
                (perf_counter() - navigation_started) * 1000, 1
            )

            # Wait for a real matching product card, not merely the query text
            # in the search box/header. A challenge page is also a valid early
            # terminal condition for the access diagnostic.
            content_wait_started = perf_counter()
            try:
                page.wait_for_function(
                    """({query, phrases, selector}) => {
                        const lower = value => (value || '').toLowerCase();
                        const body = lower(document.body?.innerText);
                        if (phrases.some(phrase => body.includes(phrase))) return true;
                        return [...document.querySelectorAll(selector)].some(el => {
                            const rect = el.getBoundingClientRect();
                            const style = getComputedStyle(el);
                            const visible = rect.width > 0 && rect.height > 0 &&
                                style.display !== 'none' && style.visibility !== 'hidden';
                            return visible && lower(el.innerText).includes(lower(query));
                        });
                    }""",
                    arg={
                        "query": query,
                        "phrases": list(CHALLENGE_PHRASES),
                        "selector": PRODUCT_SELECTOR,
                    },
                    timeout=10000,
                )
                content_ready = True
            except PlaywrightTimeoutError:
                content_ready = False
            timings["meaningful_content_wait_ms"] = round(
                (perf_counter() - content_wait_started) * 1000, 1
            )

            extraction_started = perf_counter()
            html = page.content()
            title = page.title()
            visible = re.sub(r"\\s+", " ", page.locator("body").inner_text(timeout=10000))
            card_texts = page.locator(PRODUCT_SELECTOR).all_inner_texts()
            matching_product_card_visible = any(
                query.casefold() in card_text.casefold() for card_text in card_texts
            )
            timings["content_extraction_ms"] = round(
                (perf_counter() - extraction_started) * 1000, 1
            )

            lower = (title + " " + visible).casefold()
            markers = {phrase: phrase in lower for phrase in CHALLENGE_PHRASES}
            status = response.status if response else None
            blocked = bool((status is not None and status >= 400) or any(markers.values()))
            timings["total_ms"] = round((perf_counter() - total_started) * 1000, 1)

            result = {
                "query": query,
                "requested_url": url,
                "final_url": page.url,
                "http_status": status,
                "title": title,
                "content_type": response.headers.get("content-type") if response else None,
                "browser_blocked": blocked,
                "access_status": "blocked" if blocked else ("accessible" if status and status < 400 else "unknown"),
                "content_ready": content_ready,
                "challenge_markers": markers,
                "product_card_count": len(card_texts),
                "matching_product_card_visible": matching_product_card_visible,
                "myrafer_visible_in_page_text": "myrafer" in visible.casefold(),
                "visible_text_excerpt": visible[:5000],
                "rendered_html_bytes": len(html.encode("utf-8")),
                "timings_ms": timings,
            }
            (out / "browser-result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            (out / "browser-rendered-page.html").write_text(html, encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            page.close()
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
