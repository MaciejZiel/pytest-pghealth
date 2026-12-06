import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from fakedb import FK_ROW, NO_PK_ROW, FakeConnection
from pytest_pghealth import ConfigError, Finding, Ignore, run_checks
from pytest_pghealth.baseline import (
    baseline_text,
    load_baseline,
    save_baseline,
    update_baseline,
)
from pytest_pghealth.config import load_pyproject

FAKEDB = (Path(__file__).parent / "fakedb.py").read_text()

FK = ("foreign_key_without_index", "public.orders.orders_customer_id_fkey")
NO_PK = ("table_without_primary_key", "public.events")


def both() -> FakeConnection:
    return FakeConnection(
        {
            "foreign_key_without_index": [FK_ROW],
            "table_without_primary_key": [NO_PK_ROW],
        }
    )


def finding(check: str, target: str) -> Finding:
    schema, table, *rest = target.split(".", 2)
    return Finding(check, schema, table, rest[0] if rest else None, "m", "f")


def test_file_is_sorted_one_finding_per_line_and_reads_back(tmp_path):
    path = tmp_path / "sub" / "baseline.json"
    assert save_baseline(path, [NO_PK, FK, FK]) == 2
    text = path.read_text()
    assert text == (
        "{\n"
        '  "format": 1,\n'
        '  "tool": "pytest-pghealth",\n'
        '  "findings": [\n'
        f'    {{"check": "{FK[0]}", "target": "{FK[1]}"}},\n'
        f'    {{"check": "{NO_PK[0]}", "target": "{NO_PK[1]}"}}\n'
        "  ]\n"
        "}\n"
    )
    assert load_baseline(path).entries == {FK, NO_PK}
    assert json.loads(baseline_text([]))["findings"] == []


def test_odd_names_round_trip(tmp_path):
    path = tmp_path / "baseline.json"
    odd = ("foreign_key_without_index", 'public.zamówienia.fk "quoted", odd')
    save_baseline(path, [odd])
    assert load_baseline(path).entries == {odd}


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "does not exist: write it with --pghealth-update-baseline"),
        ("{", "is not valid JSON"),
        ('{"format": 1}', "has no list of findings"),
        ('{"format": 2, "findings": []}', "has format 2"),
        (
            '{"format": 1, "findings": [{"check": "x"}]}',
            "#1 needs a check and a target",
        ),
        (
            '{"format": 1, "findings": [{"check": "fk_without_index", "target": "a.b"}]}',
            "#1: unknown check 'fk_without_index'",
        ),
    ],
)
def test_bad_files(tmp_path, content, message):
    path = tmp_path / "baseline.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(ConfigError, match=message):
        load_baseline(path)


def test_baseline_findings_are_ignored_and_fixed_ones_are_stale(tmp_path):
    path = tmp_path / "baseline.json"
    gone = ("duplicate_index", "public.orders.orders_copy_idx")
    save_baseline(path, [FK, gone])
    report = run_checks(both(), baseline=str(path))
    assert [f.target for f in report.findings] == ["public.events"]
    assert [(i.finding.target, i.source) for i in report.ignored] == [
        (FK[1], f"baseline {path}")
    ]
    assert report.ignored[0].reason.startswith("in the baseline")
    assert report.stale_baseline == [gone]
    assert report.summary().endswith("1 problem, 1 ignored, 1 stale baseline entry")
    text = report.format()
    assert "1 baseline entry no longer found (fixed?)" in text
    assert f"  {gone[0]}: {gone[1]}" in text
    data = json.loads(report.to_json())
    assert data["stale_baseline"] == [{"check": gone[0], "target": gone[1]}]


def test_entries_this_run_cannot_see_are_not_stale(tmp_path):
    path = tmp_path / "baseline.json"
    entries = [
        ("duplicate_index", "public.orders.orders_copy_idx"),  # check disabled
        ("invalid_index", "billing.invoices.ix"),  # schema not checked
        ("unlogged_table", "public.cache"),  # check failed
    ]
    save_baseline(path, entries)
    connection = FakeConnection(failing=("unlogged_table",))
    report = run_checks(
        connection,
        baseline=str(path),
        schemas=["public"],
        disable=["duplicate_index"],
    )
    assert report.stale_baseline == []


def test_a_configured_ignore_comes_before_the_baseline(tmp_path):
    path = tmp_path / "baseline.json"
    save_baseline(path, [FK])
    report = run_checks(
        both(),
        baseline=str(path),
        ignore=[Ignore("foreign_key_without_index", "public.orders", "parents stay")],
    )
    assert report.ignored[0].reason == "parents stay"
    # the entry matched a finding: not stale, only redundant
    assert report.stale_baseline == []


def test_update_baseline_runs_without_it(tmp_path):
    path = tmp_path / "baseline.json"
    save_baseline(path, [FK])
    report = run_checks(both(), baseline=str(path), update_baseline=True)
    assert {f.check for f in report.findings} == {FK[0], NO_PK[0]}
    assert report.stale_baseline == []


def test_update_keeps_the_entries_this_run_cannot_see(tmp_path):
    path = tmp_path / "baseline.json"
    unseen = [
        ("duplicate_index", "public.orders.orders_copy_idx"),  # check disabled
        ("invalid_index", "billing.invoices.ix"),  # schema not checked
    ]
    fixed = ("unlogged_table", "public.cache")
    save_baseline(path, [*unseen, fixed, FK])
    report = run_checks(
        both(), schemas=["public"], disable=["duplicate_index"], update_baseline=True
    )
    assert update_baseline(path, report) == (4, 2)
    assert load_baseline(path).entries == {*unseen, FK, NO_PK}
    # no file yet: just the findings
    assert update_baseline(tmp_path / "new.json", report) == (2, 0)


def test_pyproject_path_is_relative_to_the_file(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pghealth]\nbaseline = "db/pghealth-baseline.json"\n'
    )
    monkeypatch.chdir(tmp_path.parent)
    settings = load_pyproject(tmp_path / "pyproject.toml")
    assert settings.baseline == str(tmp_path / "db" / "pghealth-baseline.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "pyproject.toml").write_text('[tool.pghealth]\nbaseline = "~/b.json"\n')
    settings = load_pyproject(tmp_path / "pyproject.toml")
    assert settings.baseline == str(tmp_path / "home" / "b.json")
    with pytest.raises(ConfigError, match="baseline must be a non-empty string"):
        (tmp_path / "pyproject.toml").write_text("[tool.pghealth]\nbaseline = 1\n")
        load_pyproject(tmp_path / "pyproject.toml")


# --- the pghealth command


@pytest.fixture
def database(monkeypatch, tmp_path):
    from pytest_pghealth import cli
    from pytest_pghealth.runner import connect

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PGHEALTH_URL", raising=False)
    state = {"connection": both()}

    @contextmanager
    def fake_connect(dsn):
        with connect(state["connection"]) as fetch:
            yield fetch

    monkeypatch.setattr(cli, "connect", fake_connect)
    return state


def test_cli_update_then_check(database, tmp_path, capsys):
    from pytest_pghealth import cli

    assert cli.main(["db", "--baseline", "b.json"]) == 2
    assert "b.json does not exist" in capsys.readouterr().err

    assert cli.main(["db", "--baseline", "b.json", "--update-baseline"]) == 0
    out = capsys.readouterr().out
    assert "2 problems" in out
    assert "wrote 2 finding(s) to the baseline b.json" in out
    assert load_baseline(tmp_path / "b.json").entries == {FK, NO_PK}

    assert cli.main(["db", "--baseline", "b.json"]) == 0
    assert "0 problems, 2 ignored" in capsys.readouterr().out

    database["connection"] = FakeConnection({"foreign_key_without_index": [FK_ROW]})
    assert cli.main(["db", "--baseline", "b.json"]) == 0
    out = capsys.readouterr().out
    assert "0 problems, 1 ignored, 1 stale baseline entry" in out
    assert f"  {NO_PK[0]}: {NO_PK[1]}" in out


def test_cli_baseline_from_pyproject(database, tmp_path, capsys):
    from pytest_pghealth import cli

    (tmp_path / "pyproject.toml").write_text('[tool.pghealth]\nbaseline = "b.json"\n')
    assert cli.main(["db", "--update-baseline"]) == 0
    assert (tmp_path / "b.json").is_file()
    assert cli.main(["db", "--list-checks"]) == 0
    assert "\nbaseline: b.json\n" in capsys.readouterr().out


def test_cli_update_writes_the_json_report_too(database, tmp_path):
    from pytest_pghealth import cli

    args = ["db", "--baseline", "b.json", "--update-baseline", "--json", "r.json"]
    assert cli.main(args) == 0
    data = json.loads((tmp_path / "r.json").read_text())
    assert len(data["findings"]) == 2


def test_cli_update_needs_a_path_and_every_check(database, capsys):
    from pytest_pghealth import cli

    assert cli.main(["db", "--update-baseline"]) == 2
    assert "--update-baseline needs a baseline file" in capsys.readouterr().err
    database["connection"] = FakeConnection(failing=("invalid_index",))
    assert cli.main(["db", "--baseline", "b.json", "--update-baseline"]) == 2
    assert "the baseline was not written" in capsys.readouterr().err
    assert not Path("b.json").exists()


# --- the pytest plugin

CONFTEST = """
import pytest
from fakedb import FakeConnection, FK_ROW, NO_PK_ROW

ROWS = {"foreign_key_without_index": [FK_ROW], "table_without_primary_key": [NO_PK_ROW]}

@pytest.fixture(scope="session", autouse=True)
def database(pghealth_session):
    connection = FakeConnection(ROWS)
    pghealth_session.register(connection)
    yield connection
"""


@pytest.fixture
def project(pytester):
    pytester.makepyfile(fakedb=FAKEDB)
    pytester.makeconftest(CONFTEST)
    pytester.makepyfile(test_x="def test_ok(): pass")
    return pytester


def test_plugin_update_then_check(project):
    project.makepyprojecttoml(
        '[tool.pghealth]\nsession = true\nbaseline = "pghealth-baseline.json"\n'
    )
    result = project.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR  # no baseline yet
    result.stderr.fnmatch_lines(
        [
            "*pghealth-baseline.json does not exist: write it with --pghealth-update-baseline*"
        ]
    )

    result = project.runpytest("--pghealth-update-baseline")
    assert result.ret == 0
    result.stdout.fnmatch_lines(
        [
            "*= pghealth =*",
            "*2 problems (registered target)",
            "wrote 2 finding(s) to the baseline pghealth-baseline.json; from now on *",
        ]
    )
    assert "fix:" not in result.stdout.str()
    entries = load_baseline(project.path / "pghealth-baseline.json").entries
    assert entries == {FK, NO_PK}

    result = project.runpytest()
    assert result.ret == 0
    result.stdout.fnmatch_lines(
        [
            "pghealth: session check on, 16 checks, with the baseline *.json",
            "*0 problems, 2 ignored (registered target)",
        ]
    )

    # a fixed finding: the run passes and lists the stale entry
    project.makeconftest(
        CONFTEST.replace(', "table_without_primary_key": [NO_PK_ROW]', "")
    )
    result = project.runpytest()
    assert result.ret == 0
    result.stdout.fnmatch_lines(
        [
            "*0 problems, 1 ignored, 1 stale baseline entry (registered target)",
            "1 baseline entry no longer found (fixed?)*",
            f"  {NO_PK[0]}: {NO_PK[1]}",
        ]
    )


def test_plugin_new_finding_fails_despite_the_baseline(project):
    save_baseline(project.path / "b.json", [FK])
    result = project.runpytest("--pghealth", "--pghealth-baseline", "b.json")
    assert result.ret == 1
    result.stdout.fnmatch_lines(
        ["*1 problem, 1 ignored (registered target)", f"{NO_PK[0]}: {NO_PK[1]}"]
    )


def test_plugin_update_needs_a_path(project):
    result = project.runpytest("--pghealth-update-baseline")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*--pghealth-update-baseline needs a baseline file*"])


def test_plugin_update_turns_the_session_check_on_and_fails_without_a_target(
    pytester,
):
    pytester.makepyfile(test_x="def test_ok(): pass")
    result = pytester.runpytest(
        "--pghealth-update-baseline", "--pghealth-baseline", "b.json"
    )
    # asked for on the command line, so checking nothing fails the run
    assert result.ret == 1
    result.stdout.fnmatch_lines(["*nothing to check*"])
    assert not (pytester.path / "b.json").exists()


def test_fixture_on_the_first_update_has_no_baseline_yet(project):
    project.makepyfile(
        test_x="""
        def test_schema(pghealth, database):
            assert len(pghealth.check(database).findings) == 2
        """
    )
    result = project.runpytest(
        "--pghealth-baseline", "b.json", "--pghealth-update-baseline"
    )
    assert result.ret == 0
    result.assert_outcomes(passed=1)
    assert (project.path / "b.json").is_file()


def test_fixture_keeps_the_baseline_while_it_is_updated(project):
    save_baseline(project.path / "b.json", [FK, NO_PK])
    project.makepyfile(
        test_x="""
        def test_schema(pghealth, database):
            assert pghealth.assert_healthy(database).ignored
        """
    )
    result = project.runpytest(
        "--pghealth-baseline", "b.json", "--pghealth-update-baseline"
    )
    assert result.ret == 0
    result.assert_outcomes(passed=1)
