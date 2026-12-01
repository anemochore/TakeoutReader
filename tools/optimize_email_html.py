#!/usr/bin/env python3
"""Shrink generated TakeoutReader mail HTML. Dry run unless --apply is passed."""

from __future__ import annotations

import argparse
import os
import re
from collections import Counter
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp

STYLE_TAGS = set("span p div blockquote table td th tr".split())
STYLE_PROPERTIES = set("""
background-color border border-bottom border-left border-right border-top color display
font-family font-size font-style font-weight letter-spacing line-height margin margin-bottom
margin-left margin-right margin-top padding padding-bottom padding-left padding-right padding-top
text-align text-decoration text-underline vertical-align white-space
""".split())
VALUE = re.compile(r"""(?:[\w\s#%.,+\-/]|"[^"\r\n]*"|'[^'\r\n]*')+""")
TYPE_RULE = re.compile(r"\s*[a-zA-Z][\w-]*(?:\s*,\s*[a-zA-Z][\w-]*)*\s*\{[^{}]*\}\s*")


@dataclass
class Tag:
    start: int
    end: int
    name: str
    attrs: list[tuple[str, str | None]]
    self_closing: bool

    def render(self, attrs: dict[str, str | None]) -> str:
        attributes = "".join(
            f" {name}" if value is None else f' {name}="{escape(value, quote=True)}"'
            for name, value in attrs.items()
        )
        return f"<{self.name}{attributes}{' /' if self.self_closing else ''}>"


class MailMarkup(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.lines = [0] + [match.end() for match in re.finditer("\n", text)]
        self.tags: list[Tag] = []
        self.styles: list[str] = []
        self.current_style: list[str] | None = None
        self.head_end: int | None = None
        self.archive = False
        self.unsupported = False
        self.feed(text)
        self.close()

    def source_position(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        self.record_start(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self.record_start(tag, attrs, True)

    def record_start(self, tag, attrs, self_closing):
        values = dict(attrs)
        if tag == "meta" and (values.get("http-equiv") or "").lower() == "content-security-policy":
            self.archive |= "default-src 'none'" in (values.get("content") or "")
        if tag == "style":
            if self_closing or any(k != "type" or v != "text/css" for k, v in attrs):
                self.unsupported = True
            self.current_style = []
        if tag == "script" or any(key.startswith("on") for key in values):
            self.unsupported = True
        if tag == "link" and "stylesheet" in (values.get("rel") or "").lower().split():
            self.unsupported = True
        if "style" in values or "class" in values:
            if len(values) != len(attrs):
                self.unsupported = True
            start = self.source_position()
            self.tags.append(Tag(start, start + len(self.get_starttag_text()), tag, attrs, self_closing))

    def handle_data(self, data):
        if self.current_style is not None:
            self.current_style.append(data)

    def handle_endtag(self, tag):
        if tag == "head":
            self.head_end = self.source_position()
        if tag == "style" and self.current_style is not None:
            self.styles.append("".join(self.current_style))
            self.current_style = None


def simple_stylesheet(css: str) -> bool:
    """Allow only normal tag-selector rules, which a generated class outranks."""
    if any(char in css for char in "!@\\<>") or "/*" in css:
        return False
    cursor = 0
    while match := TYPE_RULE.match(css, cursor):
        cursor = match.end()
    return not css[cursor:].strip()


def safe_inline_style(css: str) -> bool:
    if any(char in css for char in "<>{}\\()@!") or "/*" in css:
        return False
    declarations = [item for item in css.split(";") if item.strip()]
    for item in declarations:
        key, separator, value = item.partition(":")
        key = key.strip().lower()
        if not separator or not VALUE.fullmatch(value.strip()):
            return False
        if key not in STYLE_PROPERTIES and not re.fullmatch(r"mso-[a-z-]+", key):
            return False
    return bool(declarations)


def optimize(original: bytes) -> tuple[bytes, str]:
    text = original.decode("utf-8")
    doc = MailMarkup(text)
    if not doc.archive or doc.head_end is None or doc.unsupported or doc.current_style is not None:
        return original, "unsupported"
    if not all(simple_stylesheet(css) for css in doc.styles):
        return original, "complex-css"

    attributes = [(tag, dict(tag.attrs)) for tag in doc.tags]
    used_names = set(
        name for _, attrs in attributes for name in (attrs.get("class") or "").split()
    )
    counts = Counter(
        attrs["style"] for tag, attrs in attributes
        if tag.name in STYLE_TAGS and attrs.get("style") and safe_inline_style(attrs["style"])
    )
    rules = []
    names = {}
    sequence = 0
    for css, count in counts.most_common():
        if count < 2:
            break
        while (name := f"tr{sequence:x}") in used_names:
            sequence += 1
        rule = f".{name}{{{css}}}"
        old_bytes = len(f' style="{escape(css, quote=True)}"'.encode("utf-8"))
        new_bytes = len(f' class="{name}"'.encode("utf-8"))
        if count * (old_bytes - new_bytes) > len(rule.encode("utf-8")):
            names[css] = name
            rules.append(rule)
            sequence += 1

    edits = []
    # Existing stylesheets can contain rules using class names. Keep their classes
    # even for simple sheets to avoid an unnecessary markup change.
    drop_classes = not doc.styles
    for tag, attrs in attributes:
        old = attrs.copy()
        if drop_classes:
            attrs.pop("class", None)
        if tag.name in STYLE_TAGS and (name := names.get(attrs.get("style"))):
            attrs.pop("style")
            classes = attrs.get("class") or ""
            attrs["class"] = f"{classes} {name}" if classes else name
        if attrs != old:
            edits.append((tag.start, tag.end, tag.render(attrs)))
    if rules:
        edits.append((doc.head_end, doc.head_end, "<style>" + "".join(rules) + "</style>"))

    parts = []
    cursor = 0
    for start, end, replacement in sorted(edits):
        if start < cursor:
            return original, "unsupported"
        parts.extend((text[cursor:start], replacement))
        cursor = end
    parts.append(text[cursor:])
    optimized = "".join(parts).encode("utf-8")
    return (optimized, "reduced") if len(optimized) < len(original) else (original, "unchanged")


def apply_change(path: Path, original: bytes, optimized: bytes, backup_dir: Path) -> None:
    backup = backup_dir / path.name
    with backup.open("xb") as stream:
        stream.write(original)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".tr-html-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(optimized)
        if path.read_bytes() != original:
            raise OSError(f"File changed while processing: {path}")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path, help="HTML body directory inside Gmail_Archive")
    cli.add_argument("--apply", action="store_true", help="back up and replace changed files")
    cli.add_argument("--backup-dir", type=Path, help="new backup directory for --apply")
    args = cli.parse_args()
    if not args.folder.is_dir():
        cli.error(f"Not a directory: {args.folder}")
    if args.backup_dir and not args.apply:
        cli.error("--backup-dir requires --apply")

    folder = args.folder.resolve()
    files = sorted(p for p in folder.glob("*.html") if p.is_file() and not p.is_symlink())
    backup_dir = None
    stats = Counter()
    saved = 0
    errors = 0
    last_percent = 0
    for i, path in enumerate(files, 1):
        try:
            original = path.read_bytes()
            optimized, status = optimize(original)
            if status == "reduced":
                if args.apply:
                    if backup_dir is None:
                        if args.backup_dir:
                            args.backup_dir.mkdir(parents=True)
                            backup_dir = args.backup_dir.resolve()
                        else:
                            backup_dir = Path(mkdtemp(prefix="html-backup-", dir=folder.parent))
                        print(f"Backup: {backup_dir}", flush=True)
                    apply_change(path, original, optimized, backup_dir)
                saved += len(original) - len(optimized)
            stats[status] += 1
        except (OSError, ValueError) as exc:
            print(f"[ERROR] {path.name}: {exc}", flush=True)
            errors += 1
        percent = (100 * i // len(files)) // 5 * 5
        if percent > last_percent:
            print(f"{i:,}/{len(files):,} ({percent}%)", flush=True)
            last_percent = percent

    mode = "Applied" if args.apply else "Dry run"
    print(f"{mode}: {stats['reduced']:,}/{len(files):,} files, {saved:,} bytes saved")
    print(f"Skipped: {stats['complex-css']:,} complex CSS, {stats['unsupported']:,} unsupported; "
          f"{stats['unchanged']:,} unchanged; {errors:,} errors")
    return int(errors > 0)


if __name__ == "__main__":
    raise SystemExit(main())
