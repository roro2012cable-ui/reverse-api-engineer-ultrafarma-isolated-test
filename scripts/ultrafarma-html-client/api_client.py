#!/usr/bin/env python3
"""Read-only Ultrafarma public HTML client. No login, cookies, cart, or checkout."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal, InvalidOperation
from html import unescape
from urllib.parse import quote_plus, urljoin
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

BASE = "https://www.ultrafarma.com.br"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"


HTTP_DIAGNOSTICS: list[dict] = []


_PLAYWRIGHT = None
_BROWSER = None


def _browser():
    global _PLAYWRIGHT, _BROWSER
    if _BROWSER is not None:
        return _BROWSER
    from playwright.sync_api import sync_playwright

    _PLAYWRIGHT = sync_playwright().start()
    executable = os.environ.get("PLAYWRIGHT_MCP_EXECUTABLE_PATH")
    launch_options = {"headless": True, "args": ["--no-sandbox"]}
    if executable and Path(executable).is_file():
        launch_options["executable_path"] = executable
    _BROWSER = _PLAYWRIGHT.chromium.launch(**launch_options)
    return _BROWSER


def fetch_html(url: str, timeout: int = 60) -> str:
    """Load the public search page in a normal headless browser so its JS runs."""
    browser = _browser()
    context = browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1440, "height": 1000},
        locale="pt-BR",
    )
    page = context.new_page()
    response = None
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            # Some storefront analytics keep connections open; the public DOM
            # is still inspected after a bounded wait.
            pass
        page.wait_for_timeout(5000)
        status = response.status if response else None
        if status is not None and status >= 400:
            raise RuntimeError(f"HTTP {status} for {url}")
        html = page.content()
        soup = BeautifulSoup(html, "html.parser")
        page_text = re.sub(r"\\s+", " ", soup.get_text(" ", strip=True))
        title = soup.title.get_text(" ", strip=True) if soup.title else None
        lower_html = html.casefold()
        anchor_samples = []
        for anchor in soup.select("a[href]"):
            href = anchor.get("href", "")
            label = anchor.get_text(" ", strip=True)
            if label and ("/produto" in href.casefold() or "/product" in href.casefold() or "product" in " ".join(anchor.get("class", [])).casefold()):
                anchor_samples.append({"text": label[:180], "href": href[:400], "class": " ".join(anchor.get("class", []))[:200]})
            if len(anchor_samples) >= 20:
                break
        HTTP_DIAGNOSTICS.append({
            "requested_url": url,
            "final_url": page.url,
            "http_status": status,
            "content_type": response.headers.get("content-type") if response else None,
            "content_length_bytes": len(html.encode("utf-8")),
            "title": title,
            "rendered_html_excerpt": html[:3000],
            "visible_text_excerpt": page_text[:2500],
            "product_item_class_count": len(soup.select(".product-item")),
            "product_id_attribute_count": len(soup.select("[data-product-id]")),
            "product_link_count": len(soup.select("a.product-item-link[href]")),
            "jsonld_script_count": len(soup.select('script[type="application/ld+json"]')),
            "product_anchor_samples": anchor_samples,
            "possible_challenge_markers": {
                marker: marker in lower_html
                for marker in ("captcha", "cloudflare", "access denied", "verify you are human", "just a moment")
            },
        })
        # Keep one rendered snapshot in the evidence artifact for selector
        # diagnosis; this is public page HTML, not browser storage or cookies.
        if len(HTTP_DIAGNOSTICS) == 1:
            Path("ultrafarma-rendered-page.html").write_text(html, encoding="utf-8")
        return html
    finally:
        page.close()
        context.close()


def close_browser() -> None:
    global _PLAYWRIGHT, _BROWSER
    if _BROWSER is not None:
        _BROWSER.close()
        _BROWSER = None
    if _PLAYWRIGHT is not None:
        _PLAYWRIGHT.stop()
        _PLAYWRIGHT = None


def write_http_diagnostics() -> None:
    target = Path(os.environ.get("ULTRAFARMA_DIAGNOSTICS_PATH", "ultrafarma-http-diagnostics.json"))
    target.write_text(json.dumps(HTTP_DIAGNOSTICS, ensure_ascii=False, indent=2), encoding="utf-8")


def money(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().replace("R$", "").replace(" ", "")
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    try:
        return f"{Decimal(value):.2f}"
    except InvalidOperation:
        return None


def first_money(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, re.I | re.S)
    return money(match.group(1)) if match else None


def parse_sold_count(text: str) -> int | None:
    match = re.search(r"\+\s*([\d.]+)\s*vendidos", text, re.I)
    return int(match.group(1).replace(".", "")) if match else None


def parse_card(card: BeautifulSoup) -> dict | None:
    code = (card.get("data-product-id") or "").strip()
    link = card.select_one("a.product-item-link[href]")
    if not code or not link:
        return None

    name = (card.get("data-product-name") or "").strip()
    brand = (card.get("data-product-brand") or "").strip() or None
    text = card.get_text(" ", strip=True)
    current = first_money(r"\bPor\s*R\$\s*([\d.,]+)", text)
    original = first_money(r"\bDe\s*R\$\s*([\d.,]+)", text)
    pix = first_money(r"\bPix\s*R\$\s*([\d.,]+)", text)
    unit = first_money(r"Preço\s+unitário(?:\s+na\s+promoção)?\s*R\$\s*([\d.,]+)", text)
    discount = re.search(r"\b(\d{1,2})\s*%\s*off\b", text, re.I)
    pix_discount = re.search(r"Pix\s*R\$\s*[\d.,]+\s*\((\d+)\s*%\s*desconto\)", text, re.I)
    # Generic club banners are not product-specific cashback offers.
    cashback = None
    installments = re.search(r"\bem\s+(\d{1,2}x\s*R\$\s*[\d.,]+\s*sem\s+juros)", text, re.I)

    return {
        "product_name": unescape(name),
        "brand": unescape(brand) if brand else None,
        "category": unescape((card.get("data-product-category") or "").strip()) or None,
        "product_code": code,
        "product_url": urljoin(BASE, link.get("href", "")),
        "original_price_brl": original,
        "current_price_brl": current or money(card.get("data-product-price")),
        # Compatibility field retained for consumers of the earlier client.
        "regular_price_brl": current or money(card.get("data-product-price")),
        "discount_percent": int(discount.group(1)) if discount else None,
        "unit_price_brl": unit,
        "pix_price_brl": pix,
        "pix_discount_percent": int(pix_discount.group(1)) if pix_discount else None,
        "cashback_text": cashback.group(0).strip() if cashback else None,
        "installments_text": installments.group(1).strip() if installments else None,
        "sold_count": parse_sold_count(text),
        "stock_status": None,
        "source": "public_search_html",
    }


def search_products(query: str, limit: int = 30, pages: int = 3) -> tuple[list[dict], int]:
    results: list[dict] = []
    seen: set[str] = set()
    pages_fetched = 0

    for page in range(1, pages + 1):
        url = f"{BASE}/busca?q={quote_plus(query)}&pagina={page}"
        soup = BeautifulSoup(fetch_html(url), "html.parser")
        pages_fetched += 1
        cards = soup.select(".product-item[data-product-id]")
        previous_ids = set(seen)
        page_ids: set[str] = set()

        for card in cards:
            item = parse_card(card)
            if not item:
                continue
            code = item["product_code"]
            page_ids.add(code)
            if code in seen:
                continue
            seen.add(code)
            results.append(item)
            if len(results) >= limit:
                return results, pages_fetched

        # The site currently returns 12 cards per full page. Stop on empty,
        # short, or repeated pages so we do not keep fetching the same data.
        if not cards or len(cards) < 12:
            break
        if page_ids and page_ids.issubset(previous_ids):
            break

    return results, pages_fetched


def jsonld_products(soup: BeautifulSoup) -> list[dict]:
    found: list[dict] = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = tag.string or tag.get_text()
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                graph = item.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
                kind = item.get("@type", [])
                kinds = kind if isinstance(kind, list) else [kind]
                if "Product" in kinds:
                    found.append(item)
    return found


def get_product(url: str) -> dict:
    if not url.startswith(BASE + "/"):
        raise ValueError("Only Ultrafarma product URLs are accepted")

    soup = BeautifulSoup(fetch_html(url), "html.parser")
    products = jsonld_products(soup)
    product = products[0] if products else {}
    offers = product.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    brand = product.get("brand")
    if isinstance(brand, dict):
        brand = brand.get("name")

    # Exclude generic club banners before parsing product-specific details.
    for banner in soup.select(".so-component"):
        banner.decompose()
    text = soup.get_text(" ", strip=True)
    pix = first_money(r"Pix\s*R\$\s*([\d.,]+)", text)
    original = first_money(r"\bDe\s*R\$\s*([\d.,]+)", text)
    current = first_money(r"\bPor\s*R\$\s*([\d.,]+)", text)
    unit = first_money(r"Preço\s+unitário(?:\s+na\s+promoção)?\s*R\$\s*([\d.,]+)", text)
    discount = re.search(r"\b(\d{1,2})\s*%\s*off\b", text, re.I)
    pix_discount = re.search(r"Pix\s*R\$\s*[\d.,]+\s*\((\d+)\s*%\s*desconto\)", text, re.I)
    # Generic club banners are not product-specific cashback offers.
    cashback = None
    installments = re.search(r"\bem\s+(\d{1,2}x\s*R\$\s*[\d.,]+\s*sem\s+juros)", text, re.I)

    availability = offers.get("availability") if isinstance(offers, dict) else None
    if availability and "InStock" in availability:
        stock = "Em estoque"
    elif availability and any(x in availability for x in ("OutOfStock", "SoldOut")):
        stock = "Fora de estoque"
    elif re.search(r"\bEm estoque\b", text, re.I):
        stock = "Em estoque"
    elif re.search(r"Indispon[ií]vel|Fora de estoque", text, re.I):
        stock = "Fora de estoque"
    else:
        stock = "Não identificado"

    canonical = soup.find("link", rel="canonical")
    jsonld_price = money(str(offers.get("price"))) if isinstance(offers, dict) else None
    return {
        "product_name": unescape(str(product.get("name") or "")),
        "brand": unescape(str(brand)) if brand else None,
        "product_code": str(product.get("sku") or product.get("productID") or "") or None,
        "product_url": canonical.get("href") if canonical else url,
        "original_price_brl": original,
        "current_price_brl": current or jsonld_price,
        "regular_price_brl": current or jsonld_price,
        "discount_percent": int(discount.group(1)) if discount else None,
        "unit_price_brl": unit,
        "pix_price_brl": pix,
        "pix_discount_percent": int(pix_discount.group(1)) if pix_discount else None,
        "cashback_text": cashback.group(0).strip() if cashback else None,
        "installments_text": installments.group(1).strip() if installments else None,
        "sold_count": parse_sold_count(text),
        "stock_status": stock,
        "source": "public_product_html_jsonld_and_visible_text",
    }


def normalize_text(value: str) -> str:
    import unicodedata
    decomposed = unicodedata.normalize("NFKD", value).casefold()
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Ultrafarma public HTML client")
    parser.add_argument("query", nargs="+", help="Product search terms; quote if preferred")
    parser.add_argument("--limit", type=int, default=30, help="Maximum total search results (default: 30)")
    parser.add_argument("--pages", type=int, default=3, help="Maximum public search pages to inspect (default: 3)")
    parser.add_argument("--details", action="store_true", help="Fetch public product details for results")
    parser.add_argument("--details-limit", type=int, default=10, help="Maximum detail pages to fetch (default: 10)")
    args = parser.parse_args()
    query = " ".join(args.query).strip()
    limit = max(1, min(args.limit, 120))
    pages = max(1, min(args.pages, 10))

    try:
        results, pages_fetched = search_products(query, limit, pages)
        write_http_diagnostics()
        fallback_used = False
        if not results and len(args.query) > 1:
            fallback_used = True
            broad, fallback_pages = search_products(args.query[0], 120, pages)
            pages_fetched += fallback_pages
            terms = [normalize_text(part) for part in args.query[1:]]
            results = [
                item for item in broad
                if all(
                    term in normalize_text(" ".join(filter(None, [item.get("product_name"), item.get("brand")])))
                    for term in terms
                )
            ][:limit]

        output: dict = {
            "query": query,
            "result_count": len(results),
            "pages_fetched": pages_fetched,
            "fallback_used": fallback_used,
            "results": results,
        }

        if args.details and results:
            detail_limit = max(1, min(args.details_limit, len(results), 30))
            details_by_code: dict[str, dict] = {}
            errors: list[dict] = []
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = {
                    pool.submit(get_product, item["product_url"]): item
                    for item in results[:detail_limit]
                }
                for future in as_completed(futures):
                    item = futures[future]
                    try:
                        detail = future.result()
                        code = item["product_code"]
                        details_by_code[code] = detail
                        for key, value in detail.items():
                            if value is not None and value != "":
                                item[key] = value
                        item["source"] = "public_search_html_plus_product_details"
                    except Exception as exc:
                        errors.append({"product_code": item["product_code"], "error": str(exc)})
                        item["details_error"] = str(exc)
                        item["stock_status"] = "Não identificado"

            ordered_details = [
                details_by_code[item["product_code"]]
                for item in results[:detail_limit]
                if item["product_code"] in details_by_code
            ]
            output["product_details"] = ordered_details
            output["details_fetched"] = len(ordered_details)
            output["details_errors"] = errors
            if ordered_details:
                output["first_result_details"] = ordered_details[0]

        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        close_browser()


if __name__ == "__main__":
    raise SystemExit(main())
