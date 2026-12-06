"""Findings and the report of one run of the checks."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

#: Bumped when a key of the JSON report changes or disappears.
JSON_FORMAT_VERSION = 1

BASELINE_DOCS = "https://github.com/MaciejZiel/pytest-pghealth/blob/main/docs/configuration.md#baseline"


@dataclass(frozen=True)
class Finding:
    """One problem found by one check.

    ``schema`` and ``table`` are the raw (unquoted) names; ``object`` is the
    index, constraint, column or sequence the finding is about, or ``None``
    when the finding is about the whole table.
    """

    check: str
    schema: str
    table: str
    object: str | None
    message: str
    fix: str

    @property
    def target(self) -> str:
        """``schema.table`` or ``schema.table.object``: what ignores match."""
        base = f"{self.schema}.{self.table}"
        return f"{base}.{self.object}" if self.object else base

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "schema": self.schema,
            "table": self.table,
            "object": self.object,
            "target": self.target,
            "message": self.message,
            "fix": self.fix,
        }


@dataclass(frozen=True)
class IgnoredFinding:
    """A finding an ignore accepted; ``source`` says where that ignore is defined."""

    finding: Finding
    reason: str
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {**self.finding.to_dict(), "reason": self.reason, "source": self.source}


@dataclass(frozen=True)
class CheckError:
    """A check whose query failed (for example, missing privileges)."""

    check: str
    error: str


@dataclass
class Report:
    """The result of running the checks against one database."""

    server_version: str = ""
    schemas: tuple[str, ...] | None = None
    checks: tuple[str, ...] = ()
    findings: list[Finding] = field(default_factory=list)
    ignored: list[IgnoredFinding] = field(default_factory=list)
    errors: list[CheckError] = field(default_factory=list)
    #: ``(check, target)`` entries of the baseline that matched no finding
    #: of a check that ran: fixed since the baseline was written.
    stale_baseline: list[tuple[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when no check found a problem and no check failed."""
        return not self.findings and not self.errors

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Report:
        """The inverse of :meth:`to_dict`."""

        def finding(item: dict[str, Any]) -> Finding:
            return Finding(
                check=item["check"],
                schema=item["schema"],
                table=item["table"],
                object=item["object"],
                message=item["message"],
                fix=item["fix"],
            )

        schemas = data.get("schemas")
        return cls(
            server_version=data.get("server_version", ""),
            schemas=tuple(schemas) if schemas is not None else None,
            checks=tuple(data.get("checks", ())),
            findings=[finding(item) for item in data.get("findings", [])],
            ignored=[
                IgnoredFinding(finding(i), i["reason"], i.get("source", ""))
                for i in data.get("ignored", [])
            ],
            errors=[CheckError(e["check"], e["error"]) for e in data.get("errors", [])],
            stale_baseline=[
                (e["check"], e["target"]) for e in data.get("stale_baseline", [])
            ],
        )

    def to_dict(self) -> dict[str, Any]:
        from pytest_pghealth import __version__

        return {
            "format": JSON_FORMAT_VERSION,
            "tool": "pytest-pghealth",
            "tool_version": __version__,
            "server_version": self.server_version,
            "schemas": list(self.schemas) if self.schemas is not None else None,
            "checks": list(self.checks),
            "ok": self.ok,
            "findings": [f.to_dict() for f in self.findings],
            "ignored": [i.to_dict() for i in self.ignored],
            "errors": [{"check": e.check, "error": e.error} for e in self.errors],
            "stale_baseline": [
                {"check": check, "target": target}
                for check, target in self.stale_baseline
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    def summary(self) -> str:
        """One line: what ran and what it found."""
        schemas = ", ".join(self.schemas) if self.schemas else "all user schemas"
        parts = [
            f"{len(self.checks)} checks",
            _plural(len(self.findings), "problem"),
        ]
        if self.ignored:
            parts.append(f"{len(self.ignored)} ignored")
        if self.errors:
            parts.append(_plural(len(self.errors), "failed check"))
        if self.stale_baseline:
            parts.append(
                _plural(
                    len(self.stale_baseline),
                    "stale baseline entry",
                    "stale baseline entries",
                )
            )
        version = f"PostgreSQL {self.server_version}, " if self.server_version else ""
        return f"{version}{schemas}: {', '.join(parts)}"

    def format(self) -> str:
        """The findings as plain text, each with its fix."""
        lines = [f"pghealth: {self.summary()}"]
        for finding in self.findings:
            lines.append("")
            lines.append(f"{finding.check}: {finding.target}")
            lines.append(f"  {finding.message}")
            lines.extend(_indent_fix(finding.fix))
        for error in self.errors:
            lines.append("")
            lines.append(f"{error.check}: the check failed: {error.error}")
        if self.stale_baseline:
            lines.append("")
            lines.append(
                f"{_plural(len(self.stale_baseline), 'baseline entry', 'baseline entries')} "
                "no longer found (fixed?); write the baseline again to drop them:"
            )
            lines.extend(
                f"  {check}: {target}" for check, target in self.stale_baseline
            )
        if self.findings:
            first = self.findings[0]
            lines.append("")
            lines.append(
                "To accept a finding, add an ignore with a reason to pyproject.toml:"
            )
            lines.append("  [[tool.pghealth.ignore]]")
            lines.append(f"  check = {json.dumps(first.check)}")
            lines.append(f"  object = {json.dumps(_glob_escape(first.target))}")
            lines.append('  reason = "why this is fine here"')
            if len(self.findings) > 1:
                lines.append(
                    "or accept every current finding with a baseline file: "
                    f"{BASELINE_DOCS}"
                )
        return "\n".join(lines)


def _glob_escape(text: str) -> str:
    """Escape the pattern characters of ``fnmatch``: ``a*b`` -> ``a[*]b``."""
    return "".join(f"[{ch}]" if ch in "*?[" else ch for ch in text)


def _indent_fix(fix: str) -> list[str]:
    fix_lines = fix.splitlines() or [""]
    out = [f"  fix: {fix_lines[0]}"]
    out.extend(f"       {line}" for line in fix_lines[1:])
    return out


def _plural(count: int, word: str, plural: str | None = None) -> str:
    if count == 1:
        return f"{count} {word}"
    return f"{count} {plural or word + 's'}"
