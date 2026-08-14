"""Minimal ASP.NET WebForms client.

List.aspx is a classic WebForms page: the filter dropdowns and the pager are
`__doPostBack` links, and every request must echo back `__VIEWSTATE`,
`__VIEWSTATEGENERATOR` and `__EVENTVALIDATION` exactly as the server last sent
them.  This module keeps that state machine honest without hardcoding any
control id, because the ids change between site revisions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

DOPOSTBACK_RE = re.compile(
    r"""__doPostBack\(\s*['"]([^'"]*)['"]\s*,\s*['"]([^'"]*)['"]\s*\)""")

HIDDEN_STATE_FIELDS = (
    "__VIEWSTATE",
    "__VIEWSTATEGENERATOR",
    "__VIEWSTATEENCRYPTED",
    "__EVENTVALIDATION",
    "__PREVIOUSPAGE",
    "__SCROLLPOSITIONX",
    "__SCROLLPOSITIONY",
)


@dataclass
class SelectControl:
    name: str
    options: list[tuple[str, str]]  # (value, label)
    selected: str | None = None
    auto_postback: bool = False

    def find(self, pattern: re.Pattern[str]) -> tuple[str, str] | None:
        from .config import normalize

        for value, label in self.options:
            if pattern.search(normalize(label)):
                return value, label
        return None

    def labels(self) -> list[str]:
        return [label for _, label in self.options]


@dataclass
class FormState:
    """The single <form runat=server> of a WebForms page."""

    url: str
    action: str
    method: str
    fields: dict[str, str] = field(default_factory=dict)
    selects: dict[str, SelectControl] = field(default_factory=dict)
    submits: dict[str, str] = field(default_factory=dict)  # name -> value
    soup: BeautifulSoup | None = None

    # -- construction -----------------------------------------------------

    @classmethod
    def parse(cls, html: str, url: str) -> "FormState":
        soup = BeautifulSoup(html, "lxml")
        form = soup.find("form")
        if form is None:
            raise ValueError(f"no <form> found at {url}")

        action = urljoin(url, form.get("action") or url)
        method = (form.get("method") or "post").upper()
        state = cls(url=url, action=action, method=method, soup=soup)

        for inp in form.find_all("input"):
            name = inp.get("name")
            if not name:
                continue
            itype = (inp.get("type") or "text").lower()
            if itype in {"submit", "image", "button"}:
                state.submits[name] = inp.get("value") or ""
                continue
            if itype in {"checkbox", "radio"} and not inp.has_attr("checked"):
                continue
            state.fields[name] = inp.get("value") or ""

        for area in form.find_all("textarea"):
            if name := area.get("name"):
                state.fields[name] = area.get_text()

        for sel in form.find_all("select"):
            name = sel.get("name")
            if not name:
                continue
            options: list[tuple[str, str]] = []
            selected: str | None = None
            for opt in sel.find_all("option"):
                value = opt.get("value")
                label = opt.get_text(strip=True)
                if value is None:
                    value = label
                options.append((value, label))
                if opt.has_attr("selected"):
                    selected = value
            if selected is None and options:
                selected = options[0][0]
            onchange = " ".join(
                str(sel.get(attr) or "") for attr in ("onchange", "onclick")
            )
            state.selects[name] = SelectControl(
                name=name,
                options=options,
                selected=selected,
                auto_postback="__doPostBack" in onchange,
            )
            if selected is not None:
                state.fields[name] = selected

        return state

    # -- payload building -------------------------------------------------

    def payload(
        self,
        *,
        event_target: str = "",
        event_argument: str = "",
        overrides: dict[str, str] | None = None,
        submit: str | None = None,
    ) -> dict[str, str]:
        data = dict(self.fields)
        data["__EVENTTARGET"] = event_target
        data["__EVENTARGUMENT"] = event_argument
        if submit is not None:
            data[submit] = self.submits.get(submit, "")
        if overrides:
            data.update(overrides)
        return data

    def set_select(self, name: str, value: str) -> None:
        if name in self.selects:
            self.selects[name].selected = value
        self.fields[name] = value

    def find_select(self, pattern: re.Pattern[str]) -> SelectControl | None:
        """Locate a dropdown whose *name or option labels* match `pattern`."""
        for control in self.selects.values():
            if pattern.search(control.name):
                return control
        for control in self.selects.values():
            if any(pattern.search(label) for label in control.labels()):
                return control
        return None

    def find_submit(self, pattern: re.Pattern[str]) -> str | None:
        for name, value in self.submits.items():
            if pattern.search(name) or pattern.search(value):
                return name
        return None

    # -- postback discovery -----------------------------------------------

    def postback_links(self) -> list[tuple[str, str, str]]:
        """Every `__doPostBack(target, arg)` on the page as (text, target, arg)."""
        results: list[tuple[str, str, str]] = []
        if self.soup is None:
            return results
        for tag in self.soup.find_all(["a", "input", "button", "span"]):
            if not isinstance(tag, Tag):
                continue
            blob = " ".join(
                str(tag.get(attr) or "") for attr in ("href", "onclick", "onchange")
            )
            for match in DOPOSTBACK_RE.finditer(blob):
                results.append((tag.get_text(strip=True), match.group(1), match.group(2)))
        return results

    def schema(self) -> dict[str, object]:
        """Serialisable snapshot for `exam-crawl discover`."""
        return {
            "url": self.url,
            "action": self.action,
            "method": self.method,
            "hidden_state": [f for f in HIDDEN_STATE_FIELDS if f in self.fields],
            "selects": {
                name: {
                    "selected": ctl.selected,
                    "auto_postback": ctl.auto_postback,
                    "options": [
                        {"value": value, "label": label} for value, label in ctl.options
                    ],
                }
                for name, ctl in self.selects.items()
            },
            "submits": self.submits,
            "other_fields": sorted(
                name
                for name in self.fields
                if name not in self.selects and name not in HIDDEN_STATE_FIELDS
            ),
            "postbacks": [
                {"text": text, "target": target, "argument": arg}
                for text, target, arg in self.postback_links()
            ],
        }


def unique(items: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for item in items:
        seen.setdefault(item, None)
    return list(seen)
