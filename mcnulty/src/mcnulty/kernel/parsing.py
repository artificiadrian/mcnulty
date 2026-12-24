"""The helpers that read JSON and HTML: `as_json`, `find_links` and `find_forms`."""

import json
from html.parser import HTMLParser
from typing import cast, final, override
from urllib.parse import urljoin

from mcnulty.kernel.shell import Result


def text_of(value: object) -> str:
    """The text of a string, bytes, an `sh` Result's stdout or an HTTP response's body."""
    if isinstance(value, Result):
        return value.stdout
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode(errors="replace")
    text = getattr(value, "text", None)
    if isinstance(text, str):
        return text
    message = f"expected text, bytes, a Result or an HTTP response, not {type(value).__name__}"
    raise TypeError(message)


def as_json(value: object) -> object:
    """Parse JSON from text, bytes, an `sh` Result's stdout or an HTTP response's body."""
    return cast("object", json.loads(text_of(value)))


SUBMITS = frozenset(("submit", "button", "image", "reset"))


@final
class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.forms: list[dict[str, object]] = []
        self.fields: dict[str, str] = {}
        self.options: dict[str, list[str]] = {}
        self.buttons: list[str] = []
        self.select: str | None = None
        self.textarea: str | None = None
        self.in_form = False

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        found = {name: value or "" for name, value in attrs}
        for attribute in ("href", "src", "action"):
            if found.get(attribute):
                self.links.append(found[attribute])
        name = found.get("name")
        if tag == "form":
            self.in_form = True
            self.fields, self.options, self.buttons = {}, {}, []
            self.forms.append({
                "action": found.get("action", ""),
                "method": found.get("method", "get").lower(),
                "enctype": found.get("enctype", "application/x-www-form-urlencoded"),
                "fields": self.fields,
                "options": self.options,
                "buttons": self.buttons,
            })  # fmt: skip
        elif tag == "option" and self.select is not None:
            value = found.get("value", "")
            self.options[self.select].append(value)
            if "selected" in found or not self.options[self.select][:-1]:
                self.fields[self.select] = value
        elif not self.in_form or name is None:
            return
        elif tag == "button" or (tag == "input" and found.get("type", "text").lower() in SUBMITS):
            self.buttons.append(f"{name}={found.get('value', '')}")
        elif tag == "input":
            kind = found.get("type", "text").lower()
            toggle = kind in ("checkbox", "radio")
            if not toggle or "checked" in found:
                _ = self.fields.setdefault(name, found.get("value", "on" if toggle else ""))
        elif tag == "select":
            self.select = name
            self.options[name] = []
            _ = self.fields.setdefault(name, "")
        elif tag == "textarea":
            self.textarea = name
            self.fields[name] = ""

    @override
    def handle_data(self, data: str):
        if self.textarea is not None:
            self.fields[self.textarea] += data

    @override
    def handle_endtag(self, tag: str):
        if tag == "form":
            self.in_form = False
        elif tag == "select":
            self.select = None
        elif tag == "textarea":
            self.textarea = None


def parse_page(value: object):
    parser = PageParser()
    parser.feed(text_of(value))
    parser.close()
    base = cast("object", getattr(value, "url", None))
    if base is not None and not isinstance(value, str | bytes | bytearray | Result):
        # A response knows where it came from, so its links can be absolute.
        parser.links = [urljoin(str(base), link) for link in parser.links]
        for form in parser.forms:
            form["action"] = urljoin(str(base), cast("str", form["action"]))
    return parser


def find_links(value: object) -> list[str]:
    """Every href, src and form action in an HTML page, in page order. Absolute when given a response."""
    return parse_page(value).links


def find_forms(value: object) -> list[dict[str, object]]:
    """Each form in an HTML page: action, lowercase method, enctype, fields with their initial values,
    each select's option values and the submit buttons as name=value."""
    return parse_page(value).forms
