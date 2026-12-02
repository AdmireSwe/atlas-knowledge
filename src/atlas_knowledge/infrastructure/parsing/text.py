"""Text, HTML, CommonMark and structured JSON readers."""

import json
import re
from collections.abc import Iterator
from html.parser import HTMLParser

from atlas_knowledge.application.indexing import DocumentLimitExceeded, MalformedDocument

from .limits import MAX_JSON_DEPTH, MAX_SECTIONS

type Passage = tuple[str, int | None, dict[str, str]]


def plain_text(payload: bytes) -> Iterator[Passage]:
    text = payload.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    for paragraph in re.split(r"\n[^\S\n]*\n", text):
        yield paragraph, None, {}


class _VisibleText(HTMLParser):
    blocks = frozenset(
        "address article aside blockquote br caption dd div dl dt figcaption figure footer form "
        "h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table td th tr ul".split()
    )
    ignored = frozenset({"script", "style", "template", "noscript", "svg"})
    void = frozenset("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.paragraphs: list[str] = []
        self.title: list[str] = []
        self.in_head = False
        self.in_title = False
        self.in_pre = False
        self.skipped: list[str] = []

    def _flush(self) -> None:
        raw = "".join(self.parts)
        self.parts.clear()
        text = raw if self.in_pre else " ".join(raw.split())
        if text.strip():
            if len(self.paragraphs) >= MAX_SECTIONS:
                raise DocumentLimitExceeded("Too many HTML blocks.")
            self.paragraphs.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if self.skipped or tag in self.ignored or "hidden" in values:
            if tag not in self.void:
                self.skipped.append(tag)
            return
        if tag == "head":
            self.in_head = True
        elif tag == "body":
            self.in_head = False
        elif tag == "title":
            self.in_title = True
        elif tag in self.blocks:
            self._flush()
            if tag == "pre":
                self.in_pre = True
        elif tag == "img" and values.get("alt"):
            self.parts.append(values["alt"] or "")

    def handle_data(self, data: str) -> None:
        if self.skipped:
            return
        if self.in_title:
            self.title.append(data)
        elif not self.in_head:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if tag == "title":
            self.in_title = False
        elif tag == "head":
            self.in_head = False
        elif tag in self.blocks:
            self._flush()
            if tag == "pre":
                self.in_pre = False

    def passages(self) -> Iterator[Passage]:
        self.close()
        self._flush()
        title = " ".join("".join(self.title).split())
        for paragraph in self.paragraphs:
            yield paragraph, None, {"title": title} if title else {}


def html_text(payload: bytes, *, markdown: bool = False) -> Iterator[Passage]:
    text = payload.decode("utf-8-sig")
    if markdown:
        from markdown_it import MarkdownIt

        text = MarkdownIt("commonmark").render(text)
    reader = _VisibleText()
    reader.feed(text)
    yield from reader.passages()


def _unique_object(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise MalformedDocument("Duplicate JSON object key.")
    return result


def _reject_constant(value: str) -> None:
    raise MalformedDocument("JSON numeric constants must be finite.")


def _leaves(value: object, pointer: str, depth: int) -> Iterator[Passage]:
    if depth > MAX_JSON_DEPTH:
        raise DocumentLimitExceeded("JSON nesting exceeds the limit.")
    if isinstance(value, dict):
        for key, child in value.items():
            token = key.replace("~", "~0").replace("/", "~1")
            yield from _leaves(child, f"{pointer}/{token}", depth + 1)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _leaves(child, f"{pointer}/{index}", depth + 1)
    elif value is not None:
        text = value if isinstance(value, str) else json.dumps(value, allow_nan=False)
        yield text, None, {"json_pointer": pointer}


def json_text(payload: bytes) -> Iterator[Passage]:
    root = json.loads(
        payload.decode("utf-8-sig"),
        object_pairs_hook=_unique_object,
        parse_int=str,
        parse_float=str,
        parse_constant=_reject_constant,
    )
    if not isinstance(root, dict | list):
        raise MalformedDocument("JSON document must have an object or array root.")
    yield from _leaves(root, "", 0)
