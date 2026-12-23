"""Keep Markdown and HTML asset references consistent in the API and CLI."""

import re


# Match a whole destination, including a parenthesized filename. An HTML
# attribute must start after whitespace, so data-src is not confused with src.
_LINK = re.compile(
    r"""(\[[^\[\]\n]*\]\(<?)((?:[^()<>\n]|\([^()\n]*\))+)(>?\))"""
    r"""|(<img\b[^<>]*?\ssrc\s*=\s*)(["'])([^<>]*?)\5""", re.I
)


def rewrite_image_references(text: str, names: dict[str, str]) -> str:
    def replace(match):
        before, target, after, tag, quote, src = match.groups()
        if tag:
            return tag + quote + names.get(src, src) + quote
        mapped = names.get(target.strip())
        return before + mapped + after if mapped else match.group()

    return _LINK.sub(replace, text) if names else text
