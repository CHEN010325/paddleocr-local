# Third-party notices

Browser assets under `static/vendor/` are generated from the exact npm versions
locked in `package-lock.json`. Run `npm run vendor:sync` after an upgrade and
`npm run vendor:check` in CI. Each vendor directory contains its upstream
license.

The project integrates with PaddleOCR, PaddleX, Unlimited-OCR-2, OvisOCR3,
HPD-Parsing, NaviDC-OCR, SGLang, vLLM, PyTorch, Hugging Face, LibreOffice and their
transitive dependencies. Their own licenses and model terms continue to apply;
this project's Apache-2.0 license does not relicense them or downloaded model
weights.

PyMuPDF and the MuPDF library it contains are licensed under the GNU AGPL 3.0 or
a commercial license from Artifex. The WebUI image, the model adapter images and
the macOS environments install them. The Apache-2.0 license of this project does
not change those terms. If you distribute an image, or let others use a modified
version over a network, you have to offer the complete corresponding source code
under the AGPL or obtain a commercial license.

The fallback fonts and image decoders of PDF.js, and the fonts that the images
install from Debian and Ubuntu, keep the licenses that they are shipped with.

The development checks also use Ruff (MIT), HTTPX2 (BSD-3-Clause) for
Starlette's test client, Playwright (Apache-2.0) for browser tests and
axe-core (MPL-2.0) for accessibility checks. The
Chromium binary installed for those tests has its own third-party notices.

# OvisOCR3 task assets and document renderer

The eighteen prompts, `ovisocr3_reference.py` and local MathJax bundle are sourced
from https://huggingface.co/ATH-MaaS/OvisOCR3 at revision
`4833d5d2afa6e769ee933f024504d67ace80a24c` (Apache-2.0). The upstream document helper is modified; the changes are listed at
the top of the file. Task projection and workbench integration reside in separate
project modules. Source hashes and the adaptation are recorded in `ovisocr3_prompts/manifest.json`. The upstream license
is retained at `ovisocr3_assets/LICENSE`. MathJax is distributed under Apache-2.0.
