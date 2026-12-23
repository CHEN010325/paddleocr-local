"""Check the running workbench in a real browser without uploading a document."""

import argparse
import os
from pathlib import Path

from playwright.sync_api import sync_playwright


def check_accessibility(page, width, language):
    # Return rule IDs and counts only. OCR documents can contain private text.
    violations = page.evaluate("""async () => {
        const results = await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']},
            resultTypes: ['violations']
        });
        return results.violations.map(rule => [rule.id, rule.nodes.length]);
    }""")
    if violations:
        raise RuntimeError(f"Accessibility issues at {width}px in {language}: {violations}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    parser.add_argument("--accessibility", action="store_true", help="Run local axe-core checks after npm ci")
    args = parser.parse_args()
    token = os.getenv("PANDOCR_API_TOKEN")
    axe_path = Path(__file__).resolve().parents[1] / "node_modules/axe-core/axe.min.js"
    axe_script = axe_path.read_text(encoding="utf-8") if args.accessibility else None
    with sync_playwright() as playwright:
        browser = getattr(playwright, args.browser).launch()
        try:
            for width, height in [(320, 658), (390, 844), (1024, 600), (1440, 900)]:
                page = browser.new_page(viewport={"width": width, "height": height}, locale="zh-CN")
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda err, errors=errors: errors.append(str(err)))
                if token:

                    def authenticate(route, token=token):
                        route.continue_(headers={**route.request.headers, "authorization": f"Bearer {token}"})

                    page.route(args.url.rstrip("/") + "/api/**", authenticate)
                page.goto(args.url, wait_until="domcontentloaded")
                page.locator("#language-toggle[data-lang]").wait_for()
                if axe_script:
                    page.evaluate(axe_script)
                page.locator(".settings-panel summary").click()
                batch_size = page.locator("#pdf-batch-size-input")
                for language in ["en", "zh-CN"]:
                    page.locator("#language-toggle").click()
                    page.wait_for_function("lang => document.documentElement.lang === lang", arg=language)
                    # A bounding rectangle alone misses a control covered by the source pane.
                    batch_size.click()
                    if not batch_size.evaluate("el => document.activeElement === el"):
                        raise RuntimeError(f"Batch size unavailable at {width}px in {language}")
                    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
                        raise RuntimeError(f"Horizontal overflow at {width}px in {language}")
                    if axe_script:
                        check_accessibility(page, width, language)
                page.close()
                if errors:
                    raise RuntimeError(f"Browser errors at {width}px: {errors}")
                print(f"{width}x{height}: English and Chinese controls reachable", flush=True)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
