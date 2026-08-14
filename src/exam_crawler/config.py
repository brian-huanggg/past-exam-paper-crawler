"""Loading and matching of config/targets.yaml."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROC_OFFSET = 1911


def normalize(text: str) -> str:
    """NFKC-normalise and collapse runs of whitespace to a single space.

    Whitespace is collapsed rather than deleted: deleting it would glue
    adjacent table cells together and turn a row id of "1" followed by the year
    "114" into the number "1114".
    """
    if not text:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()


def ad_to_roc(year: int) -> int:
    return year - ROC_OFFSET


def roc_to_ad(year: int) -> int:
    return year + ROC_OFFSET


@dataclass(frozen=True)
class Department:
    key: str
    name: str
    pattern: re.Pattern[str]

    def matches(self, text: str) -> bool:
        return bool(self.pattern.search(normalize(text)))


@dataclass(frozen=True)
class School:
    key: str
    name: str
    pattern: re.Pattern[str]
    departments: tuple[Department, ...]

    def matches(self, text: str) -> bool:
        return bool(self.pattern.search(normalize(text)))

    def match_department(self, text: str) -> Department | None:
        norm = normalize(text)
        for dept in self.departments:
            if dept.pattern.search(norm):
                return dept
        return None


@dataclass(frozen=True)
class Subject:
    key: str
    name: str
    pattern: re.Pattern[str]

    def matches(self, text: str) -> bool:
        return bool(self.pattern.search(normalize(text)))


@dataclass(frozen=True)
class HttpSettings:
    request_delay: float = 1.5
    max_retries: int = 5
    timeout: float = 60.0
    user_agent: str = "exam-crawler/0.1"


@dataclass
class Targets:
    years: tuple[int, ...]
    schools: tuple[School, ...]
    subjects: tuple[Subject, ...]
    http: HttpSettings = field(default_factory=HttpSettings)

    # -- matching helpers -------------------------------------------------

    def match_school(self, text: str) -> School | None:
        norm = normalize(text)
        for school in self.schools:
            if school.pattern.search(norm):
                return school
        return None

    def match_subject(self, text: str) -> Subject | None:
        if not self.subjects:
            return None
        norm = normalize(text)
        for subject in self.subjects:
            if subject.pattern.search(norm):
                return subject
        return None

    def subject_required(self) -> bool:
        return bool(self.subjects)

    def year_labels(self) -> dict[str, int]:
        """Map every plausible on-site year label to its Gregorian year.

        The site labels papers by ROC academic year ("114", "114學年度"), but
        some rows carry the Gregorian year instead, so both are accepted.
        """
        labels: dict[str, int] = {}
        for ad in self.years:
            roc = ad_to_roc(ad)
            for label in (str(roc), f"{roc}學年度", f"{roc}年", str(ad), f"{ad}年"):
                labels[label] = ad
        return labels

    def school_keys(self) -> list[str]:
        return [s.key for s in self.schools]


def _compile(pattern: str, where: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as exc:  # pragma: no cover - config error path
        raise ValueError(f"invalid regex for {where}: {pattern!r} ({exc})") from exc


def load_targets(path: str | Path) -> Targets:
    raw: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}

    years_cfg = raw.get("years") or {}
    if isinstance(years_cfg, list):
        years = tuple(sorted(int(y) for y in years_cfg))
    else:
        start = int(years_cfg.get("start", 2020))
        end = int(years_cfg.get("end", 2025))
        if start > end:
            start, end = end, start
        years = tuple(range(start, end + 1))

    schools: list[School] = []
    for s in raw.get("schools") or []:
        depts = tuple(
            Department(
                key=str(d["key"]),
                name=str(d.get("name", d["key"])),
                pattern=_compile(str(d["pattern"]), f"department {d['key']}"),
            )
            for d in s.get("departments") or []
        )
        schools.append(
            School(
                key=str(s["key"]),
                name=str(s.get("name", s["key"])),
                pattern=_compile(str(s["school_pattern"]), f"school {s['key']}"),
                departments=depts,
            )
        )

    subjects = tuple(
        Subject(
            key=str(x["key"]),
            name=str(x.get("name", x["key"])),
            pattern=_compile(str(x["pattern"]), f"subject {x['key']}"),
        )
        for x in raw.get("subjects") or []
    )

    http_raw = raw.get("http") or {}
    http = HttpSettings(
        request_delay=float(http_raw.get("request_delay", 1.5)),
        max_retries=int(http_raw.get("max_retries", 5)),
        timeout=float(http_raw.get("timeout", 60.0)),
        user_agent=str(http_raw.get("user_agent", "exam-crawler/0.1")),
    )

    if not schools:
        raise ValueError("config defines no schools")

    return Targets(years=years, schools=tuple(schools), subjects=subjects, http=http)
