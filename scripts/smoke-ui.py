"""Check the running workbench in a real browser without uploading a document."""

import argparse
import os
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright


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


def check_pdf_previews(browser, url):
    """Show PDFs that need the bundled decoders, character maps and fonts.

    The task API is answered here, so nothing is stored on the server.
    """
    samples = sorted((Path(__file__).resolve().parents[1] / "tests/fixtures/pdf_preview").glob("*.pdf"))
    if not samples:
        raise RuntimeError("The PDF preview samples are missing")
    for sample in samples:
        task = {
            "id": "preview", "name": sample.name, "sourceKind": "pdf", "mimeType": "application/pdf",
            "sourceUrl": "/api/tasks/preview/source", "status": "pending", "pageCount": 1, "batches": [],
            "markdown": "", "images": {}, "ocrResults": [], "createdAt": 1, "updatedAt": 1,
        }
        page = browser.new_page()
        page.set_default_timeout(15000)
        warnings = []
        page.on("console", lambda message, warnings=warnings: warnings.append(message.text)
                if message.type in {"warning", "error"} else None)
        base = url.rstrip("/")
        page.route(base + "/api/tasks", lambda route, _request, task=task: route.fulfill(json={"tasks": [task]}))
        page.route(base + "/api/tasks/preview", lambda route, _request, task=task: route.fulfill(json=task))
        page.route(base + "/api/tasks/preview/source", lambda route, _request, sample=sample: route.fulfill(
            body=sample.read_bytes(), content_type="application/pdf"))
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_function("""() => {
                const canvas = document.querySelector('#source-viewer canvas');
                if (!canvas?.width) return false;
                const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
                let dark = 0;
                for (let i = 0; i < pixels.length; i += 4) if (pixels[i + 3] > 0 && pixels[i] < 128) dark += 1;
                return dark > pixels.length / 4 * 0.01;
            }""")
        except PlaywrightTimeoutError as error:
            raise RuntimeError(f"Blank PDF preview: {sample.name} {warnings}") from error
        finally:
            page.close()
        print(f"{sample.name}: preview visible", flush=True)


RESULTS = {
    "document": {
        "modelId": "paddleocr-vl-1.8",
        "markdown": "# 标题\n\n正文 [链接](https://example.com) 和 $x^2$ 以及 `code`。\n\n"
                    "| 项目 | 金额 |\n| --- | --- |\n| 甲 | $5.00 |\n\n> 引用\n\n```js\nlet total = 1; // 注释\n```",
        "ocrResults": [],
    },
    "text": {
        "modelId": "pp-ocrv6",
        "markdown": "第一行 going\n模糊的一行",
        "ocrResults": [{
            "parser": "pp-ocrv6", "sourcePage": 1, "width": 600, "height": 800,
            "markdown": {"text": "第一行 going\n模糊的一行", "images": {}},
            "ocrLines": [{"text": "第一行 going", "box": [60, 80, 330, 112], "score": 0.99},
                         {"text": "模糊的一行", "box": [60, 140, 260, 172], "score": 0.42}],
        }],
    },
}


def check_results(browser, url, axe_script, screenshots):
    """Open finished documents, the editor and the line correction in both color schemes."""
    base = url.rstrip("/")
    sample = Path(__file__).resolve().parents[1] / "tests/fixtures/pdf_preview"
    source = sorted(sample.glob("*.pdf"))[0].read_bytes()
    for scheme in ("light", "dark"):
        for name, result in RESULTS.items():
            task = {
                "id": "preview", "name": f"{name}.pdf", "sourceKind": "pdf", "mimeType": "application/pdf",
                "sourceUrl": "/api/tasks/preview/source", "status": "completed", "pageCount": 1, "images": {},
                "batches": [{"id": "b", "status": "completed", "startPage": 1, "endPage": 1, "pageCount": 1,
                             "markdown": result["markdown"]}],
                "createdAt": 1, "updatedAt": 1, **result,
            }
            page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN", color_scheme=scheme)
            page.set_default_timeout(15000)
            errors = []
            page.on("pageerror", lambda err, errors=errors: errors.append(str(err)))
            page.route(base + "/api/tasks", lambda route, _request, task=task: route.fulfill(json={"tasks": [task]}))
            page.route(base + "/api/tasks/preview", lambda route, _request, task=task: route.fulfill(json=task))
            page.route(base + "/api/tasks/preview/source", lambda route, _request: route.fulfill(
                body=source, content_type="application/pdf"))
            page.goto(url, wait_until="domcontentloaded")

            def check(state, page=page, label=f"{scheme}-{name}"):
                if screenshots:
                    page.screenshot(path=str(Path(screenshots) / f"{label}-{state}.png"))
                if axe_script:
                    page.evaluate(axe_script)
                    check_accessibility(page, 1440, f"{label}-{state}")

            if name == "text":
                page.locator(".ocr-text-line").first.click()
                check("line")
                page.locator('.ocr-floating-toolbar [data-action="correct"]').click()
                page.locator(".ocr-correction-popover input").wait_for()
                check("correction")
            else:
                page.locator(".markdown-preview .katex").wait_for()
                if page.locator(".markdown-preview td").count() != 2:
                    raise RuntimeError("The table of the finished document is incomplete")
                page.locator("#export-menu summary").click()
                for option in page.locator(".export-menu-popover button:not(.hidden)").all():
                    option.click(trial=True)
                check("result")
                page.keyboard.press("Escape")
                page.locator("#edit-btn").click()
                check("editor")
            page.close()
            if errors:
                raise RuntimeError(f"Browser errors with a finished {name} result: {errors}")
        print(f"{scheme}: finished results, editor and corrections work", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    parser.add_argument("--accessibility", action="store_true", help="Run local axe-core checks after npm ci")
    parser.add_argument("--screenshots", help="Folder for pictures of the checked result views")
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

                    def authenticate(route, _request, token=token):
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
            check_results(browser, args.url, axe_script, args.screenshots)
            check_pdf_previews(browser, args.url)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
