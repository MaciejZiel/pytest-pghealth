"""The pytest plugin: options, the ``pghealth`` fixtures and the session check."""

from __future__ import annotations

import os
from collections.abc import Generator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from pytest_pghealth.baseline import display_path, load_baseline, update_baseline
from pytest_pghealth.config import (
    ConfigError,
    Settings,
    describe,
    load_pyproject,
)
from pytest_pghealth.findings import Report
from pytest_pghealth.runner import run_checks

SETTINGS_KEY = pytest.StashKey[Settings]()
STATE_KEY = pytest.StashKey["_SessionState"]()

URL_ENVIRONMENT_VARIABLE = "PGHEALTH_URL"


@dataclass
class _SessionState:
    targets: list[Any] = field(default_factory=list)
    fixtures: dict[str, Any] = field(default_factory=dict)
    ran: bool = False
    report: Report | None = None
    # --pghealth-update-baseline: the entries written, and how many of them
    # were kept from the file because this run could not check them
    baseline_written: tuple[int, int] | None = None
    source: str | None = None
    error: str | None = None
    # why nothing was checked, and whether that fails the run
    skipped: str | None = None
    skip_fails: bool = False
    # under pytest-xdist, the controller collects each worker's result here
    worker_results: list[dict[str, Any]] = field(default_factory=list)

    def to_worker_output(self) -> dict[str, Any]:
        return {
            "report": self.report.to_dict() if self.report is not None else None,
            "source": self.source,
            "error": self.error,
            "skipped": self.skipped,
            "skip_fails": self.skip_fails,
        }


class PgHealth:
    """What the ``pghealth`` fixture returns.

    Both methods take the target to check (a URL, a SQLAlchemy engine,
    connection or session, a Django connection, or a DB-API connection) and
    keyword overrides of the project settings: ``enable``, ``disable``,
    ``schemas``, ``ignore``, ``ignore_framework_tables``,
    ``sequence_remaining_percent`` and ``baseline``.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def check(self, target: Any, **overrides: Any) -> Report:
        """Run the checks and return the report without failing."""
        return run_checks(target, self.settings, **overrides)

    def assert_healthy(self, target: Any, **overrides: Any) -> Report:
        """Run the checks and fail the test if any of them finds a problem."""
        report = self.check(target, **overrides)
        if not report.ok:
            pytest.fail(report.format(), pytrace=False)
        return report


class PgHealthSession:
    """What the ``pghealth_session`` fixture returns."""

    def __init__(self, state: _SessionState) -> None:
        self._state = state

    def register(self, target: Any) -> None:
        """Check ``target`` at the end of the session, before fixtures tear down.

        The session check runs only when it is enabled (``--pghealth`` or
        ``session = true`` in ``[tool.pghealth]``).
        """
        if not any(known is target for known in self._state.targets):
            self._state.targets.append(target)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup(
        "pghealth", "PostgreSQL schema health checks (pytest-pghealth)"
    )
    group.addoption(
        "--pghealth",
        action="store_true",
        default=None,
        help="check the test database's schema at the end of the session",
    )
    group.addoption(
        "--no-pghealth",
        action="store_false",
        dest="pghealth",
        help="do not run the session check, even if pyproject.toml enables it",
    )
    group.addoption(
        "--pghealth-url",
        metavar="URL",
        help=f"database to check (default: url in [tool.pghealth], then ${URL_ENVIRONMENT_VARIABLE})",
    )
    group.addoption(
        "--pghealth-enable",
        metavar="CHECKS",
        help="comma-separated checks to run in addition to the defaults (or 'all')",
    )
    group.addoption(
        "--pghealth-disable",
        metavar="CHECKS",
        help="comma-separated checks not to run",
    )
    group.addoption(
        "--pghealth-json",
        metavar="PATH",
        help="write the session check's report as JSON to PATH",
    )
    group.addoption(
        "--pghealth-baseline",
        metavar="PATH",
        help="accept the findings listed in this baseline file (default: baseline in [tool.pghealth])",
    )
    group.addoption(
        "--pghealth-update-baseline",
        action="store_true",
        default=False,
        help="run the session check and write its findings to the baseline file, "
        "instead of failing on them",
    )
    group.addoption(
        "--pghealth-list-checks",
        action="store_true",
        default=False,
        help="list the checks, whether each runs with this configuration, and exit",
    )
    group.addoption(
        "--pghealth-warn",
        action="store_true",
        default=None,
        help="report the session check's findings without failing the run",
    )


def _pyproject_path(config: pytest.Config) -> Path:
    inipath = config.inipath
    if inipath is not None and inipath.name == "pyproject.toml":
        return inipath
    return config.rootpath / "pyproject.toml"


def _settings_from(config: pytest.Config) -> Settings:
    settings = load_pyproject(_pyproject_path(config))
    option = config.option
    baseline = option.pghealth_baseline
    update = option.pghealth_update_baseline
    if update and not (baseline or settings.baseline):
        raise ConfigError(
            "--pghealth-update-baseline needs a baseline file: "
            "baseline in [tool.pghealth] or --pghealth-baseline PATH"
        )
    return settings.with_command_line(
        option.pghealth_enable, option.pghealth_disable
    ).with_overrides(
        # updating the baseline is a session check that was asked for
        session=True if update else option.pghealth,
        url=option.pghealth_url,
        json=option.pghealth_json,
        warn_only=option.pghealth_warn,
        # relative to the directory pytest was started in, as --pghealth-json
        baseline=(
            str(config.invocation_params.dir / Path(baseline).expanduser())
            if baseline
            else None
        ),
        update_baseline=update or None,
    )


def pytest_configure(config: pytest.Config) -> None:
    try:
        settings = _settings_from(config)
        if settings.baseline and not settings.update_baseline:
            load_baseline(settings.baseline)  # a missing or broken file stops here
        config.stash[SETTINGS_KEY] = settings
    except ConfigError as error:
        raise pytest.UsageError(f"pytest-pghealth: {error}") from error
    config.stash[STATE_KEY] = _SessionState()


@pytest.fixture
def pghealth(pytestconfig: pytest.Config) -> PgHealth:
    """Run the schema checks from a test: ``pghealth.assert_healthy(engine)``."""
    # --pghealth-update-baseline rewrites the baseline from the session
    # check; a test's own check keeps using the baseline as it is, if there
    # is one yet
    settings = pytestconfig.stash[SETTINGS_KEY]
    if settings.update_baseline:
        exists = settings.baseline is not None and Path(settings.baseline).is_file()
        settings = replace(
            settings,
            update_baseline=False,
            baseline=settings.baseline if exists else None,
        )
    return PgHealth(settings)


@pytest.fixture(scope="session")
def pghealth_session(pytestconfig: pytest.Config) -> PgHealthSession:
    """Register a database for the end-of-session check."""
    return PgHealthSession(pytestconfig.stash[STATE_KEY])


def pytest_report_header(config: pytest.Config) -> str | None:
    settings = config.stash.get(SETTINGS_KEY, None)
    if settings is None or not settings.session:
        return None
    header = f"pghealth: session check on, {len(settings.checks)} checks"
    if settings.baseline:
        verb = "updating" if settings.update_baseline else "with"
        header += f", {verb} the baseline {display_path(settings.baseline)}"
    return header


_DJANGO_FIXTURES = ("django_db_setup", "django_db_blocker")


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[Any], request: Any
) -> Generator[None, Any, Any]:
    # Remember the values the session check may need: the fixture named in
    # [tool.pghealth] and pytest-django's database fixtures.
    value = yield
    config = request.config
    settings = config.stash.get(SETTINGS_KEY, None)
    if settings is not None and settings.session:
        name = fixturedef.argname
        if name == settings.fixture or name in _DJANGO_FIXTURES:
            config.stash[STATE_KEY].fixtures[name] = value
    return value


def pytest_fixture_post_finalizer(
    fixturedef: pytest.FixtureDef[Any], request: Any
) -> None:
    state = request.config.stash.get(STATE_KEY, None)
    if state is not None:
        state.fixtures.pop(fixturedef.argname, None)


def _uses_xdist(config: pytest.Config) -> bool:
    return getattr(config.option, "dist", "no") != "no"


def _skip(state: _SessionState, reason: str, *, fails: bool) -> None:
    state.skipped = reason
    state.skip_fails = fails


def _session_url(settings: Settings) -> str | None:
    return settings.url or os.environ.get(URL_ENVIRONMENT_VARIABLE) or None


def _asked_on_command_line(config: pytest.Config) -> bool:
    """Whether ``--pghealth`` was typed for this run (not in addopts or pyproject.toml).

    Such a run asks for a check, so checking nothing fails it. Enabled by
    ``session = true`` or addopts, a run of a subset of the tests that never
    touches the database only says so. ``--pghealth-update-baseline`` asks
    for a check as well.
    """
    args = config.invocation_params.args
    return "--pghealth" in args or "--pghealth-update-baseline" in args


def merge_reports(reports: list[Report]) -> Report:
    """One report from several of the same schema; each finding is kept once.

    The first report wins for a finding seen more than once, so callers pass
    the reports in a stable order.
    """
    merged = Report()
    seen: set[tuple[str, ...]] = set()

    def first(key: tuple[str, ...]) -> bool:
        if key in seen:
            return False
        seen.add(key)
        return True

    for report in reports:
        merged.server_version = merged.server_version or report.server_version
        merged.schemas = report.schemas
        merged.checks = report.checks
        merged.findings.extend(
            f for f in report.findings if first(("f", f.check, f.target))
        )
        merged.ignored.extend(
            i for i in report.ignored if first(("i", i.finding.check, i.finding.target))
        )
        merged.errors.extend(e for e in report.errors if first(("e", e.check, e.error)))
    # a baseline entry is stale only if no report has its finding
    stale = [set(report.stale_baseline) for report in reports]
    merged.stale_baseline = sorted(set.intersection(*stale)) if stale else []
    return merged


def _run_session_check(session: pytest.Session) -> None:
    config = session.config
    settings = config.stash[SETTINGS_KEY]
    state = config.stash[STATE_KEY]
    url = _session_url(settings)
    explicit = _asked_on_command_line(config)

    if url:
        state.source = "url"
        state.report = run_checks(url, settings)
        return
    if _uses_xdist(config):
        _merge_worker_results(state, explicit)
        return
    if state.targets:
        state.source = "registered target"
        state.report = merge_reports([run_checks(t, settings) for t in state.targets])
        return
    if settings.fixture:
        if settings.fixture not in state.fixtures:
            _skip(
                state,
                f"fixture {settings.fixture!r} was not alive at the end of the session "
                "(no test used it, or it is not session-scoped), so the schema was not checked",
                fails=explicit,
            )
            return
        state.source = f"fixture {settings.fixture}"
        state.report = run_checks(state.fixtures[settings.fixture], settings)
        return
    if config.pluginmanager.hasplugin("django"):
        blocker = state.fixtures.get("django_db_blocker")
        if "django_db_setup" not in state.fixtures or blocker is None:
            _skip(
                state,
                "no test used the Django test database in this run, "
                "so the schema was not checked",
                fails=explicit,
            )
            return
        from django.db import connections

        state.source = f"Django database {settings.django_alias!r}"
        with blocker.unblock():
            state.report = run_checks(connections[settings.django_alias], settings)
        return
    # No source at all. A registered target counts as none when no selected
    # test set up the fixture that registers it, so this is a warning unless
    # the check was asked for on the command line.
    _skip(
        state,
        "nothing to check: set url or fixture in [tool.pghealth], pass --pghealth-url, "
        "or register a target with the pghealth_session fixture",
        fails=explicit,
    )


def _merge_worker_results(state: _SessionState, explicit: bool) -> None:
    """Combine the pytest-xdist workers' results into the controller's state.

    Every worker checks its own database (with pytest-django, a copy per
    worker), so the same finding usually arrives once per worker: it is kept
    once, from the lowest-numbered worker, so the result does not depend on
    which worker finished first.
    """
    results = sorted(
        state.worker_results, key=lambda r: _worker_number(r.get("worker"))
    )
    reports = [r for r in results if r["report"] is not None]
    errors = list(dict.fromkeys(r["error"] for r in results if r["error"]))
    if errors:
        state.error = "; ".join(errors)
    if reports:
        state.report = merge_reports([Report.from_dict(r["report"]) for r in reports])
        sources = ", ".join(sorted({r["source"] for r in reports if r["source"]}))
        count = len(reports)
        state.source = (
            f"{sources}, from {count} xdist worker{'s' if count != 1 else ''}"
        )
        return
    if state.error is None:
        skipped = [r for r in results if r["skipped"]]
        if skipped:
            _skip(state, skipped[0]["skipped"], fails=explicit)
        else:
            _skip(state, "no pytest-xdist worker ran the check", fails=explicit)


def _worker_number(worker: Any) -> tuple[int, str]:
    text = str(worker or "")
    digits = "".join(ch for ch in text if ch.isdigit())
    return (int(digits) if digits else 1 << 30, text)


def _session_check_once(session: pytest.Session) -> None:
    config = session.config
    settings = config.stash.get(SETTINGS_KEY, None)
    if settings is None or not settings.session or config.option.collectonly:
        return
    worker = hasattr(config, "workerinput")
    if worker and _session_url(settings):
        return  # the controller checks the URL once
    state = config.stash[STATE_KEY]
    if state.ran:
        return
    state.ran = True
    try:
        _run_session_check(session)
    except Exception as error:  # noqa: BLE001 - reported in the summary, the run fails
        state.error = f"{type(error).__name__}: {error}"
    if worker:
        # the controller reports, writes the JSON and sets the exit code
        output = state.to_worker_output()
        output["worker"] = config.workerinput.get("workerid")  # type: ignore[attr-defined]
        config.workeroutput["pghealth"] = output  # type: ignore[attr-defined]
        return
    if state.report is not None and settings.json:
        # relative to the directory pytest was started in, as --junitxml is
        path = config.invocation_params.dir / settings.json
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(state.report.to_json(), encoding="utf-8")
        except OSError as error:
            state.error = f"cannot write the JSON report: {error}"
    if state.report is not None and settings.update_baseline and settings.baseline:
        _update_baseline(state, state.report, settings.baseline)


def _update_baseline(state: _SessionState, report: Report, path: str) -> None:
    if state.error is not None or report.errors:
        # a baseline without the findings of a failed check (or of a failed
        # xdist worker) would report them all as new next time
        state.error = "the baseline was not written: " + (
            state.error or f"{len(report.errors)} check(s) failed to run"
        )
        return
    try:
        state.baseline_written = update_baseline(path, report)
    except (OSError, ConfigError) as error:
        state.error = f"cannot write the baseline: {error}"


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    """pytest-xdist: a worker finished; keep its session check result."""
    output = getattr(node, "workeroutput", None) or {}
    result = output.get("pghealth")
    state = node.config.stash.get(STATE_KEY, None)
    if result is not None and state is not None:
        state.worker_results.append(result)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(
    item: pytest.Item, nextitem: pytest.Item | None
) -> Generator[None]:
    # The last test's teardown also tears down the session-scoped fixtures,
    # so the check runs before it, while the database fixtures are alive.
    if nextitem is None:
        _session_check_once(item.session)
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> Generator[None]:
    # A run stopped early (-x, --maxfail) never reaches the last test's
    # teardown: its session fixtures are torn down by pytest's own
    # pytest_sessionfinish, inside this wrapper, so they are still alive here.
    state = session.config.stash.get(STATE_KEY, None)
    # under xdist, -x and --maxfail end the run as INTERRUPTED, but the
    # workers have checked already: their results are still reported
    if exitstatus in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED) or (
        state is not None and state.worker_results
    ):
        _session_check_once(session)
    config = session.config
    settings = config.stash.get(SETTINGS_KEY, None)
    state = config.stash.get(STATE_KEY, None)
    if (
        settings is not None
        and state is not None
        and state.ran
        and not hasattr(config, "workerinput")
    ):
        failed = (
            state.error is not None
            or (state.skipped is not None and state.skip_fails)
            or (
                state.report is not None
                and not state.report.ok
                and not settings.warn_only
                # the findings were just written to the baseline
                and state.baseline_written is None
            )
        )
        if failed and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    return (yield)


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> int | None:
    if not config.option.pghealth_list_checks:
        return None
    try:
        settings = _settings_from(config)
    except ConfigError as error:
        raise pytest.UsageError(f"pytest-pghealth: {error}") from error
    print(describe(settings))
    return 0


def pytest_terminal_summary(terminalreporter: Any, config: pytest.Config) -> None:
    state = config.stash.get(STATE_KEY, None)
    settings = config.stash.get(SETTINGS_KEY, None)
    if state is None or settings is None:
        return
    write = terminalreporter
    if state.error is not None:
        write.section("pghealth", sep="=", red=True, bold=True)
        write.line(f"the session check failed: {state.error}", red=True)
        if state.report is None:
            return
    if state.skipped is not None:
        if state.skip_fails:
            write.section("pghealth", sep="=", red=True, bold=True)
            write.line(state.skipped, red=True)
        else:
            write.section("pghealth", sep="=", yellow=True)
            write.line(state.skipped, yellow=True)
        return
    report = state.report
    if report is None:
        return
    if state.baseline_written is not None and settings.baseline:
        written, kept = state.baseline_written
        write.section("pghealth", sep="=", green=True)
        write.line(f"{report.summary()} ({state.source})", green=True)
        write.line(
            f"wrote {written} finding(s) to the baseline "
            f"{display_path(settings.baseline)}; from now on they are reported as ignored",
            green=True,
        )
        if kept:
            write.line(
                f"({kept} of them kept from the file: their check or schema "
                "was not part of this run)",
                green=True,
            )
        return
    if report.ok:
        write.section("pghealth", sep="=", green=True)
        write.line(f"{report.summary()} ({state.source})", green=True)
        for line in report.format().splitlines()[1:]:
            write.line(line)  # stale baseline entries, if any
        return
    colour = {"yellow": True} if settings.warn_only else {"red": True}
    write.section("pghealth", sep="=", bold=True, **colour)
    write.line(f"{report.summary()} ({state.source})", bold=True, **colour)
    for line in report.format().splitlines()[1:]:
        write.line(line)
    if settings.json:
        write.line(f"JSON report: {settings.json}")
