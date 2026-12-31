#!/usr/bin/env python3
"""Read-only Chromium check of the public Ultrafarma search page."""
from __future__ import annotations
import argparse, json, re
from pathlib import Path
from urllib.parse import quote_plus
from playwright.sync_api import sync_playwright

BASE = "https://www.ultrafarma.com.br"
CHALLENGE_PHRASES = (
    "verify you are human", "access denied", "just a moment",
    "verifique se você é humano", "captcha",
)

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("query", nargs="+")
    parser.add_argument("--output-dir", default="ultrafarma-browser-evidence")
    args = parser.parse_args()
    query = " ".join(args.query).strip()
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    url = f"{BASE}/busca?q={quote_plus(query)}&pagina=1"
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        page = browser.new_page(locale="pt-BR", viewport={"width": 1440, "height": 1000})
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            page.wait_for_timeout(2500)
            html = page.content()
            title = page.title()
            visible = re.sub(r"\s+", " ", page.locator("body").inner_text(timeout=10000))
            lower = (title + " " + visible).casefold()
            markers = {phrase: phrase in lower for phrase in CHALLENGE_PHRASES}
            status = response.status if response else None
            blocked = bool((status is not None and status >= 400) or any(markers.values()))
            try:
                card_count = page.locator(".product-item, [data-product-id]").count()
            except Exception:
                card_count = 0
            result = {
                "query": query, "requested_url": url, "final_url": page.url,
                "http_status": status, "title": title,
                "content_type": response.headers.get("content-type") if response else None,
                "browser_blocked": blocked,
                "access_status": "blocked" if blocked else ("accessible" if status and status < 400 else "unknown"),
                "challenge_markers": markers, "product_card_count": card_count,
                "myrafer_visible_in_page_text": "myrafer" in visible.casefold(),
                "visible_text_excerpt": visible[:5000],
                "rendered_html_bytes": len(html.encode("utf-8")),
            }
            (out / "browser-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            (out / "browser-rendered-page.html").write_text(html, encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            page.close()
            browser.close()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
