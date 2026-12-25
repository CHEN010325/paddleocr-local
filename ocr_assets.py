"""Keep Markdown and HTML asset references consistent in the API and CLI."""

import html
import re


# Match a whole destination, including a parenthesized filename. An HTML
# attribute must start after whitespace, so data-src is not confused with src.
# rewriteImageReferences in static/app.js follows the same rules, and
# tests/fixtures/image_references.json holds the examples for both.
_LINK = re.compile(
    r"""(\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(<?)((?:[^()<>\n]|\([^()\n]*\))+)(>?(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\))"""
    r"""|(<img\b[^<>]*?\ssrc\s*=\s*)(?:(["'])([^<>]*?)\5|([^\s"'<>=`]+))""", re.I
)
_TITLED = re.compile(r"""(.*?)(\s+(?:"[^"]*"|'[^']*'))""")


def rewrite_image_references(text: str, names: dict[str, str]) -> str:
    def replace(match):
        before, target, after, tag, quote, src, bare = match.groups()
        if tag:
            source = src if bare is None else bare
            mapped = names.get(source) or names.get(html.unescape(source))
            return f'{tag}{quote or chr(34)}{html.escape(mapped)}{quote or chr(34)}' if mapped else match.group()
        if mapped := names.get(target.strip()):
            return before + mapped + after
        titled = _TITLED.fullmatch(target.strip())
        mapped = names.get(titled[1]) if titled else None
        return before + mapped + titled[2] + after if mapped else match.group()

    return _LINK.sub(replace, text) if names else text
