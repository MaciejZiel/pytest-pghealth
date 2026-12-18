"""A baseline: the findings a project accepted when it turned the checks on.

A schema that has grown for years can have hundreds of findings on the
first run. Writing them to a baseline file lets a project turn the checks on
at once and fail only on new findings: a finding in the baseline is
reported as ignored. A fixed finding leaves a stale entry behind, which the
report lists until the baseline is written again.

The file is JSON with one finding per line, sorted, so that it diffs well
in review::

    {
      "format": 1,
      "tool": "pytest-pghealth",
      "findings": [
        {"check": "foreign_key_without_index", "target": "public.item.item_owner_id_fkey"}
      ]
    }

A finding matches an entry when its check and its target
(``schema.table`` or ``schema.table.object``) are the same.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from pytest_pghealth.checks import CHECKS
from pytest_pghealth.config import ConfigError
from pytest_pghealth.findings import Finding, Report

#: Bumped when the file's keys change meaning or disappear.
BASELINE_FORMAT_VERSION = 1

Entry = tuple[str, str]  # (check, target)


@dataclass(frozen=True)
class Baseline:
    """The entries of one baseline file; an ignore like those of the configuration."""

    path: str
    entries: frozenset[Entry]

    @property
    def reason(self) -> str:
        return "in the baseline: accepted when the baseline was written"

    @property
    def source(self) -> str:
        return f"baseline {display_path(self.path)}"

    def matches(self, finding: Finding) -> bool:
        return (finding.check, finding.target) in self.entries


def display_path(path: str | os.PathLike[str]) -> str:
    """``path`` relative to the working directory when it is below it."""
    absolute = Path(path).absolute()
    try:
        return str(absolute.relative_to(Path.cwd()))
    except ValueError:
        return str(absolute)


def load_baseline(path: str | os.PathLike[str]) -> Baseline:
    """Read a baseline file; :class:`ConfigError` says what is wrong with it."""
    shown = display_path(path)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"baseline {shown} does not exist: write it with "
            "--pghealth-update-baseline (pytest) or --update-baseline (pghealth)"
        ) from None
    except OSError as error:
        raise ConfigError(f"cannot read the baseline {shown}: {error}") from error
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"baseline {shown} is not valid JSON: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ConfigError(f"baseline {shown} has no list of findings")
    if data.get("format") != BASELINE_FORMAT_VERSION:
        raise ConfigError(
            f"baseline {shown} has format {data.get('format')!r}; this version of "
            f"pytest-pghealth reads format {BASELINE_FORMAT_VERSION}"
        )
    entries = set()
    for position, item in enumerate(data["findings"], 1):
        if not (
            isinstance(item, dict)
            and isinstance(item.get("check"), str)
            and isinstance(item.get("target"), str)
        ):
            raise ConfigError(
                f"baseline {shown}: finding #{position} needs a check and a target"
            )
        if item["check"] not in CHECKS:
            # it would never match, and never be reported as stale either
            raise ConfigError(
                f"baseline {shown}: finding #{position}: unknown check {item['check']!r}"
            )
        entries.add((item["check"], item["target"]))
    return Baseline(str(path), frozenset(entries))


def visible_to(report: Report) -> Callable[[Entry], bool]:
    """Whether the run behind ``report`` could have found an entry's finding.

    It could not for a check that did not run or failed, or for a schema
    outside the run's ``schemas``.
    """
    ran = set(report.checks) - {error.check for error in report.errors}

    def visible(entry: Entry) -> bool:
        check, target = entry
        return check in ran and (
            report.schemas is None
            or any(target.startswith(f"{schema}.") for schema in report.schemas)
        )

    return visible


def stale_entries(baseline: Baseline, report: Report) -> list[Entry]:
    """The entries no finding of ``report`` matched, among those its run could see.

    A finding that an ignore of the configuration accepted first still
    counts as matched: its entry is redundant, not stale.
    """
    matched = {
        (i.finding.check, i.finding.target)
        for i in report.ignored
        if baseline.matches(i.finding)
    }
    visible = visible_to(report)
    return sorted(e for e in baseline.entries - matched if visible(e))


def baseline_text(entries: Iterable[Entry]) -> str:
    """The baseline file for ``entries``: sorted, one finding per line."""
    entries = sorted(set(entries))
    lines = [
        "{",
        f'  "format": {BASELINE_FORMAT_VERSION},',
        '  "tool": "pytest-pghealth",',
    ]
    if not entries:
        lines.append('  "findings": []')
    else:
        lines.append('  "findings": [')
        lines.extend(
            f"    {json.dumps({'check': check, 'target': target}, ensure_ascii=False)}"
            + ("," if position < len(entries) else "")
            for position, (check, target) in enumerate(entries, 1)
        )
        lines.append("  ]")
    lines.append("}")
    return "\n".join(lines) + "\n"


def save_baseline(path: str | os.PathLike[str], entries: Iterable[Entry]) -> int:
    """Write a baseline file of ``entries``; return how many it has."""
    unique = set(entries)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(baseline_text(unique), encoding="utf-8")
    return len(unique)


def update_baseline(path: str | os.PathLike[str], report: Report) -> tuple[int, int]:
    """Write the baseline from ``report``'s findings.

    The entries of the file that this run could not see (a check turned
    off, a schema outside ``schemas``) are kept, so a narrower run does not
    drop them. Returns the number of entries written and how many of them
    were kept that way.
    """
    kept: set[Entry] = set()
    if Path(path).is_file():
        visible = visible_to(report)
        kept = {e for e in load_baseline(path).entries if not visible(e)}
    found = {(f.check, f.target) for f in report.findings}
    return save_baseline(path, kept | found), len(kept - found)


__all__ = [
    "BASELINE_FORMAT_VERSION",
    "Baseline",
    "baseline_text",
    "display_path",
    "load_baseline",
    "save_baseline",
    "stale_entries",
    "update_baseline",
    "visible_to",
]
