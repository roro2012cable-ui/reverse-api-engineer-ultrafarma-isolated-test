"""Isolated RAE acceptance test against Ultrafarma's public catalog.

No login, cookies, checkout, cart mutation, private endpoints, or personal credentials.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from reverse_api import paths
from reverse_api.engines.opencode.catalog import (
    get_opencode_model_catalog,
    opencode_model_is_free,
    opencode_model_is_selectable,
)
from reverse_api.engines.opencode.client import opencode_client
from reverse_api.engines.opencode.managed import (
    opencode_password,
    stop_managed_opencode_server,
)
from reverse_api.engines.opencode.server import ensure_opencode_server

UPSTREAM_COMMIT = "dca472c9d3ac82ec568c71670dd68b83a2abfd19"
START_URL = "https://www.ultrafarma.com.br/"
QUERY = "Myrafer 400"
MODEL = "big-pickle"


async def verify_free_model(base_url: str) -> dict:
    async with opencode_client(base_url) as client:
        await ensure_opencode_server(client, base_url=base_url)
        catalog = await get_opencode_model_catalog(client)
    provider = next((p for p in catalog["providers"] if p.get("id") == "opencode"), {})
    model = provider.get("models", {}).get(MODEL, {})
    if not opencode_model_is_selectable(model) or not opencode_model_is_free("opencode", MODEL, model):
        raise RuntimeError(f"opencode/{MODEL} is unavailable or not explicitly free; stopping without fallback")
    os.environ["OPENCODE_PASSWORD"] = opencode_password(base_url)
    return {"provider": "opencode", "model": MODEL, "cost": model.get("cost")}


def invoke_cli(args: list[str], cwd: Path, timeout: int) -> dict:
    code = (
        "import os; from pathlib import Path; import reverse_api.paths as p; "
        "p.get_app_dir=lambda: Path(os.environ['RAE_E2E_CONFIG_DIR']); "
        "from reverse_api.cli import main; main()"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        env=os.environ.copy(),
    )
    (cwd / (args[0] + ".stdout.log")).write_text(proc.stdout, encoding="utf-8")
    (cwd / (args[0] + ".stderr.log")).write_text(proc.stderr, encoding="utf-8")
    if proc.returncode:
        raise RuntimeError(
            f"RAE {args[0]} failed with exit {proc.returncode}\n"
            f"STDERR:\n{proc.stderr[-8000:]}\nSTDOUT:\n{proc.stdout[-8000:]}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"RAE {args[0]} did not return JSON: {proc.stdout[-4000:]}") from exc
    if payload.get("status") != "ok":
        raise RuntimeError(f"RAE {args[0]} returned non-ok status: {payload}")
    return payload


def main() -> int:
    artifacts = Path(os.environ.get("RAE_ARTIFACTS_DIR", "rae-artifacts")).resolve()
    artifacts.mkdir(parents=True, exist_ok=False)
    config_dir = artifacts / "rae-config"
    config_dir.mkdir()
    config_path = config_dir / "config.json"
    har_dir = config_dir / "runs" / "har"
    har_dir.mkdir(parents=True)
    paths.get_app_dir = lambda: config_dir

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{probe.getsockname()[1]}"

    os.environ.update({
        "RAE_E2E_CONFIG_DIR": str(config_dir),
        "OPENCODE_BASE_URL": base_url,
        "XDG_CONFIG_HOME": str(artifacts / "xdg-config"),
        "XDG_DATA_HOME": str(artifacts / "xdg-data"),
        "XDG_CACHE_HOME": str(artifacts / "xdg-cache"),
        "XDG_STATE_HOME": str(artifacts / "xdg-state"),
        "OPENCODE_CONFIG_DIR": str(artifacts / "opencode-config"),
        "OPENCODE_CONFIG_CONTENT": json.dumps({
            "model": {"providerID": "opencode", "model": MODEL},
            "agents": {"title": {"model": {"providerID": "opencode", "model": MODEL}}},
            "share": "disabled",
            "policies": [
                {"action": "provider.use", "resource": "*", "effect": "deny"},
                {"action": "provider.use", "resource": "opencode", "effect": "allow"},
            ],
        }),
        "PLAYWRIGHT_MCP_ISOLATED": "true",
        "PLAYWRIGHT_MCP_BROWSER": "chrome",
        "PLAYWRIGHT_MCP_HEADLESS": "true",
        "PLAYWRIGHT_MCP_NO_SANDBOX": "true",
        "PLAYWRIGHT_MCP_SAVE_HAR_PATH": str(har_dir),
        "PYTHONIOENCODING": "utf-8",
    })
    for key in list(os.environ):
        if key.endswith(("_API_KEY", "_AUTH_TOKEN")) or key in {
            "OPENCODE_CONFIG", "OPENCODE_PASSWORD", "OPENCODE_SERVER_PASSWORD",
            "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN",
        }:
            os.environ.pop(key, None)
    os.environ.pop("RAE_OPENCODE_PACKAGE", None)

    config_path.write_text(json.dumps({
        "sdk": "opencode",
        "opencode_provider": "opencode",
        "opencode_model": MODEL,
        "output_language": "python",
        "real_time_sync": False,
        "agent_provider": "auto",
    }), encoding="utf-8")

    try:
        model_info = asyncio.run(verify_free_model(base_url))
        (artifacts / "model.json").write_text(json.dumps(model_info, indent=2), encoding="utf-8")
 
        # Deterministic baseline: try the exact term and conservative public-search variants.
        # This distinguishes a site search-index issue from a parser/client issue.
        client_source = Path(__file__).with_name("ultrafarma-html-client") / "api_client.py"
        if not client_source.is_file():
            raise RuntimeError(f"Required Ultrafarma API client is missing: {client_source}")
        client_copy = artifacts / "api_client.py"
        client_copy.write_bytes(client_source.read_bytes())

        query_variants = [QUERY, "Myrafer", "Myrafer 400mg"]
        variant_reports = []
        client_result = None
        successful_query = None
        products = []
        for index, candidate in enumerate(query_variants, start=1):
            client_proc = subprocess.run(
                [sys.executable, str(client_source), candidate, "--limit", "20", "--pages", "1"],
                cwd=artifacts, capture_output=True, text=True, encoding="utf-8",
                timeout=30, env=os.environ.copy(),
            )
            variant_report = {
                "query": candidate,
                "exit_code": client_proc.returncode,
                "stdout": client_proc.stdout[-12000:],
                "stderr": client_proc.stderr[-6000:],
            }
            try:
                parsed = json.loads(client_proc.stdout) if client_proc.stdout.strip() else {}
            except json.JSONDecodeError:
                parsed = {}
                variant_report["json_parse_error"] = True
            found = parsed.get("results") or []
            variant_report["result_count"] = len(found)
            variant_report["matching_names"] = [
                item.get("product_name") for item in found
                if "myrafer" in str(item.get("product_name", "")).casefold()
            ]
            variant_reports.append(variant_report)
            (artifacts / f"search-variant-{index}.json").write_text(
                json.dumps(variant_report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if client_proc.returncode == 0 and any(
                "myrafer" in str(item.get("product_name", "")).casefold() for item in found
            ):
                client_result = parsed
                successful_query = candidate
                products = found
                (artifacts / "api_client.stdout.log").write_text(client_proc.stdout, encoding="utf-8")
                (artifacts / "api_client.stderr.log").write_text(client_proc.stderr, encoding="utf-8")
                break

        (artifacts / "search-variants-summary.json").write_text(
            json.dumps(variant_reports, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if client_result is None:
            (artifacts / "api_client.stdout.log").write_text(
                json.dumps(variant_reports, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            (artifacts / "api_client.stderr.log").write_text("", encoding="utf-8")
            raise RuntimeError(
                "No Myrafer product was found in the public search variants. "
                f"Observed results: {[(x['query'], x['result_count']) for x in variant_reports]}"
            )
        (artifacts / "api_client_result.json").write_text(
            json.dumps(client_result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (artifacts / "api_client_summary.json").write_text(json.dumps({
            "status": "ok", "query": successful_query, "requested_query": QUERY, "result_count": len(products),
            "pages_fetched": client_result.get("pages_fetched"),
            "details_fetched": client_result.get("details_fetched"),
            "script_sha256": hashlib.sha256(client_source.read_bytes()).hexdigest(),
        }, indent=2), encoding="utf-8")
        prompt = (
            f"On the public Ultrafarma website, use the visible search interface to search for '{QUERY}'. "
            "Read the search results and inspect the normal public network requests made by that search. "
            "Generate a Python client for the public product-search request. The client must accept a "
            "search term as an argument (default to 'Myrafer 400'), make a fresh read-only request, and "
            "print the returned product data as JSON, preserving useful fields such as product name, "
            "presentation, price and availability when the site provides them. Include a runnable example. "
            "Use only public pages and ordinary public requests observed during this browser session. "
            "Do not log in, access accounts, use cookies from any personal browser, add to cart, buy, "
            "submit forms other than the public search field, call private APIs, bypass bot protections, "
            "or use stealth. Do not hardcode the observed product results. Stop if the site blocks access."
        )
        generated = invoke_cli([
            "agent", "--headless", "--json", "--url", START_URL, "--prompt", prompt,
        ], artifacts, 90)

        browser = generated.get("browser") or {}
        if browser.get("status") != "ok":
            raise RuntimeError(f"Browser did not complete successfully: {browser}")
        script_path = Path(generated.get("script_path") or "")
        if not script_path.is_file() or script_path.stat().st_size == 0:
            raise RuntimeError(f"Generated Python client not found: {script_path}")
        har_path = Path(generated.get("har_path") or "")
        if not har_path.is_file():
            raise RuntimeError(f"Browser HAR capture not found: {har_path}")

        replayed = invoke_cli([
            "run", str(generated["run_id"]), "--file", script_path.name,
            "--json", "--auto-install",
        ], artifacts, 60)
        stdout = str(replayed.get("stdout", ""))
        combined = stdout + "\n" + str(replayed)
        if replayed.get("returncode") != 0:
            raise RuntimeError(f"Generated client returned non-zero: {replayed}")
        if not re.search(r"myrafer", combined, re.IGNORECASE):
            raise RuntimeError("Generated client ran but its output did not contain the requested Myrafer result")

        report = {
            "status": "ok",
            "upstream_commit": UPSTREAM_COMMIT,
            "rae_version": version("reverse-api-engineer"),
            "target": START_URL,
            "query": QUERY,
            "model": model_info,
            "api_client": {"status": "ok", "result_count": len(products), "details_fetched": client_result.get("details_fetched"), "script_sha256": hashlib.sha256(client_source.read_bytes()).hexdigest()},
            "browser": browser,
            "run_id": generated.get("run_id"),
            "har_path": str(har_path),
            "script_path": str(script_path),
            "script_sha256": hashlib.sha256(script_path.read_bytes()).hexdigest(),
            "generated_report": generated.get("report"),
            "client_execution": replayed,
            "read_only_scope": True,
        }
        (artifacts / "result.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except Exception as exc:
        failure = {
            "status": "failed",
            "upstream_commit": UPSTREAM_COMMIT,
            "target": START_URL,
            "query": QUERY,
            "error": repr(exc),
        }
        (artifacts / "failure.json").write_text(json.dumps(failure, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        raise
    finally:
        stop_managed_opencode_server()


if __name__ == "__main__":
    raise SystemExit(main())
