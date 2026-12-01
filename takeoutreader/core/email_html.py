"""Render email markup as a local document with no active content."""

from html import escape
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

_TAGS = set("""
a abbr address b blockquote br caption center cite code col colgroup dd del div dl dt em
font h1 h2 h3 h4 h5 h6 hr i img ins li ol p pre q s small span strong style sub sup
table tbody td tfoot th thead tr u ul
""".split())
_VOID = {"br", "col", "hr", "img"}
_BLOCKED = {"script", "iframe", "object", "svg", "math", "template", "noscript"}
_ATTRIBUTES = set("""
align alt bgcolor border cellpadding cellspacing class color colspan dir face height id
lang rowspan scope size span start style title valign width
""".split())


class _EmailMarkup(HTMLParser):
    def __init__(self, images: dict[str, str]) -> None:
        super().__init__(convert_charrefs=True)
        self.images = images
        self.output: list[str] = []
        self.blocked: list[str] = []
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        if tag in _BLOCKED:
            self.blocked.append(tag)
        if self.blocked or tag not in _TAGS:
            return
        attributes = {key: value for key, value in attrs if value is not None}
        allowed = {key: value for key, value in attributes.items() if key in _ATTRIBUTES}
        if tag == "img":
            src = attributes.get("src", "")
            image = self.images.get(unquote(src[4:]).strip("<>")) if src.lower().startswith("cid:") else None
            if not image:
                if "alt" in allowed:
                    self.output.append(escape(allowed["alt"]))
                return
            allowed["src"] = f"../{image}"
        elif tag == "a":
            href = attributes.get("href", "").strip()
            try:
                scheme = urlsplit(href).scheme.lower()
            except ValueError:
                scheme = ""
            if href.startswith("#"):
                allowed["href"] = href
            elif scheme in {"https", "http", "mailto"}:
                allowed.update(href=href, target="_blank", rel="noopener noreferrer")
        self.output.append("<" + tag + "".join(
            f' {key}="{escape(value, quote=True)}"' for key, value in allowed.items()
        ) + ">")
        if tag == "style":
            self.in_style = True

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.blocked:
            if tag == self.blocked[-1]:
                self.blocked.pop()
            return
        if tag in _TAGS and tag not in _VOID:
            self.output.append(f"</{tag}>")
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if not self.blocked:
            self.output.append(data.replace("<", r"\3c ") if self.in_style else escape(data))


def render_email_html(body: str, images: dict[str, str]) -> str:
    parser = _EmailMarkup(images)
    parser.feed(body)
    parser.close()
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="'
        "default-src 'none'; style-src 'unsafe-inline'; img-src file:; "
        "base-uri 'none'; form-action 'none'\">"
        '</head><body>' + "".join(parser.output) + '</body></html>\n'
    )
