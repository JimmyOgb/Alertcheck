#!/usr/bin/env python3
"""Dev-only Playwright render & responsive layout verification against the live AlertCheck URL."""

from __future__ import annotations

import glob
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "https://alertcheck-capjk.sprites.app"
OUT_DIR = Path("evidence/m3/screens")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _find_installed_chromium() -> str | None:
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        matches = sorted(glob.glob(os.path.join(local_app, "ms-playwright", "chromium-*", "chrome-win64", "chrome.exe")), reverse=True)
        if matches:
            return matches[0]
    return None


def run_viewport(playwright, name: str, width: int, height: int) -> dict:
    exe = _find_installed_chromium()
    launch_kwargs = {"headless": True}
    if exe:
        launch_kwargs["executable_path"] = exe
    browser = playwright.chromium.launch(**launch_kwargs)
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    page.set_default_timeout(60000)

    # 1. Landing view
    page.goto(BASE_URL, wait_until="domcontentloaded")
    page.wait_for_selector("#landing-view:not(.hidden)")
    page.wait_for_function("() => document.querySelector('#strip-keys')?.textContent?.trim() !== '—'")
    page.wait_for_timeout(800)

    landing_metrics = page.evaluate(
        """() => {
            const hdr = document.querySelector('.site-header');
            return {
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                headerHeight: hdr ? hdr.getBoundingClientRect().height : null,
                demoPinPrefilled: Boolean(document.querySelector('#pin-input')?.value),
                stripKeys: document.querySelector('#strip-keys')?.textContent?.trim(),
                stripWrite: document.querySelector('#strip-write')?.textContent?.trim(),
            };
        }"""
    )
    page.screenshot(path=str(OUT_DIR / f"landing_{name}.png"), full_page=True)

    # 2. Unlock using pre-filled Test Mode Demo PIN
    page.click("#login-btn")
    page.wait_for_selector("#app-view:not(.hidden)")
    page.wait_for_timeout(500)

    app_metrics = page.evaluate(
        """() => {
            const hdr = document.querySelector('.site-header');
            return {
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                headerHeight: hdr ? hdr.getBoundingClientRect().height : null,
            };
        }"""
    )

    # 3. Tap Prompt Injection sample pill + Check Payment
    page.click('.sample-pill[data-sample="injection"]')
    page.click("#check-btn")
    page.wait_for_function(
        "() => document.querySelector('#result-verdict')?.textContent?.trim() === 'NOT CONFIRMED'"
    )
    page.wait_for_timeout(400)
    verify_metrics = page.evaluate(
        """() => ({
            verdict: document.querySelector('#result-verdict')?.textContent?.trim(),
            injectionVisible: !document.querySelector('#injection-badge')?.classList.contains('hidden'),
            scrollWidth: document.documentElement.scrollWidth,
        })"""
    )
    page.screenshot(path=str(OUT_DIR / f"verify_injection_{name}.png"), full_page=True)

    # 4. Shift Report tab
    page.click("#tab-shift-btn")
    page.wait_for_selector("#tab-shift:not(.hidden)")
    page.wait_for_timeout(1200)
    shift_metrics = page.evaluate(
        """() => ({
            kpiTotal: document.querySelector('#kpi-total-ngn')?.textContent?.trim(),
            closedCount: document.querySelectorAll('#closed-shifts-list .check-row').length,
            scrollWidth: document.documentElement.scrollWidth,
        })"""
    )
    page.screenshot(path=str(OUT_DIR / f"shift_report_{name}.png"), full_page=True)

    browser.close()
    return {
        "viewport": f"{width}x{height}",
        "landing": landing_metrics,
        "app": app_metrics,
        "verify_injection": verify_metrics,
        "shift_report": shift_metrics,
    }


def main() -> int:
    with sync_playwright() as p:
        results = {
            "base_url": BASE_URL,
            "mobile_375": run_viewport(p, "375", 375, 812),
            "desktop_1440": run_viewport(p, "1440", 1440, 900),
        }

    m = results["mobile_375"]
    assertions = {
        "mobile_no_horizontal_overflow": (
            m["landing"]["scrollWidth"] <= 375
            and m["app"]["scrollWidth"] <= 375
            and m["verify_injection"]["scrollWidth"] <= 375
            and m["shift_report"]["scrollWidth"] <= 375
        ),
        "mobile_single_row_header": (
            (m["landing"]["headerHeight"] or 999) < 72
            and (m["app"]["headerHeight"] or 999) < 72
        ),
        "injection_blocked_and_badged": (
            m["verify_injection"]["verdict"] == "NOT CONFIRMED"
            and m["verify_injection"]["injectionVisible"] is True
        ),
    }
    results["assertions"] = assertions

    report_path = Path("evidence/m3/render_check.json")
    report_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    return 0 if all(assertions.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
