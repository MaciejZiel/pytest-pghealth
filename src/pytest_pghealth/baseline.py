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
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pytest_pghealth.config import ConfigError
from pytest_pghealth.findings import Finding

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
        entries.add((item["check"], item["target"]))
    return Baseline(str(path), frozenset(entries))


def baseline_text(findings: Iterable[Finding]) -> str:
    """The baseline file for ``findings``: sorted, one finding per line."""
    entries = sorted({(f.check, f.target) for f in findings})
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


def write_baseline(path: str | os.PathLike[str], findings: Iterable[Finding]) -> int:
    """Write the baseline for ``findings`` to ``path``; return how many entries it has."""
    findings = list(findings)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(baseline_text(findings), encoding="utf-8")
    return len({(f.check, f.target) for f in findings})


__all__ = [
    "BASELINE_FORMAT_VERSION",
    "Baseline",
    "baseline_text",
    "display_path",
    "load_baseline",
    "write_baseline",
]
