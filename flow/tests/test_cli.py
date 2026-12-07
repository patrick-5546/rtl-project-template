import argparse
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from flow import cli
from flow.simulators import SimulatorProfile


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Path]:
    """A project with DUT ``top`` in two configurations and an unconfigured ``other``."""
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "cocotb_configs.py").write_text(
        "HDL_CONFIGS = {'top': {'width4': {'WIDTH': 4}, 'width8': {'WIDTH': 8}}}\n",
        encoding="utf-8",
    )
    for harness in ("test_top.py", "test_top__smoke.py", "test_other.py"):
        (tests / harness).touch()
    with patch.object(cli, "PROJECT_DIR", tmp_path), patch.object(cli, "TESTS_DIR", tests):
        yield tmp_path


@pytest.mark.parametrize(
    ("dut", "config", "expected"),
    [
        ("top", None, [("top", "width4"), ("top", "width8")]),
        ("top", "width8", [("top", "width8")]),
        (None, None, [("other", "default"), ("top", "width4"), ("top", "width8")]),
    ],
)
@pytest.mark.usefixtures("project")
def test_selected_cases(
    dut: str | None, config: str | None, expected: list[tuple[str, str]]
) -> None:
    assert cli._selected_cases(dut, config) == expected


@pytest.mark.parametrize(
    ("dut", "config", "message"),
    [
        (None, "width4", "Set DUT with CONFIG, to one of: other, top"),
        ("top", "width16", "Unknown CONFIG 'width16'"),
        ("nope", None, "Unknown DUT 'nope'"),
    ],
)
@pytest.mark.usefixtures("project")
def test_selected_cases_reject(dut: str | None, config: str | None, message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        cli._selected_cases(dut, config)


@pytest.mark.usefixtures("project")
def test_single_case_takes_the_only_config() -> None:
    assert cli._single_case("other", None) == ("other", "default")


def test_a_project_with_one_dut_needs_no_dut(project: Path) -> None:
    (project / "tests" / "test_other.py").unlink()
    assert cli._selected_cases(None, "width8") == [("top", "width8")]
    assert cli._single_case(None, "width4") == ("top", "width4")


@pytest.mark.parametrize(
    ("dut", "message"),
    [("top", "multiple configurations"), (None, "Set DUT to one of: other, top")],
)
@pytest.mark.usefixtures("project")
def test_single_case_requires_one(dut: str | None, message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        cli._single_case(dut, None)


@pytest.mark.usefixtures("project")
def test_lint_cases_override_each_configs_parameters(capsys: pytest.CaptureFixture[str]) -> None:
    cli.cmd_lint_cases(argparse.Namespace())
    assert capsys.readouterr().out == "top -GWIDTH=4\ntop -GWIDTH=8\n"


@pytest.mark.parametrize(
    ("hdl_coverage", "written", "expected"),
    [
        (None, ("waves", "waves-coverage"), "waves-coverage"),
        (None, ("waves-coverage", "waves"), "waves"),
        ("0", ("waves", "waves-coverage"), "waves"),
        (None, (), "waves"),
    ],
)
def test_artifact_dir_opens_the_newest_waveform_unless_pinned(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    hdl_coverage: str | None,
    written: tuple[str, ...],
    expected: str,
) -> None:
    monkeypatch.delenv("BUILD_DIR", raising=False)
    if hdl_coverage is None:
        monkeypatch.delenv("HDL_COVERAGE", raising=False)
    else:
        monkeypatch.setenv("HDL_COVERAGE", hdl_coverage)
    config_dir = project / "build" / "top" / "verilator" / "width4"
    for age, mode in enumerate(reversed(written)):
        wave = config_dir / mode / "dump.fst"
        wave.parent.mkdir(parents=True)
        wave.touch()
        os.utime(wave, (1000 - age, 1000 - age))
    assert cli._artifact_dir(
        "verilator",
        "top",
        "width4",
        instrumentation="waves",
        artifact=lambda build_dir: build_dir / "dump.fst",
    ) == (config_dir / expected)


def test_viewer_rejects_simulator_without_one() -> None:
    with (
        patch.object(cli, "_sim"),
        pytest.raises(SystemExit, match="SIM=icarus has no waveform viewer"),
    ):
        cli._viewer("icarus")


def record_cases(cases: str) -> MagicMock:
    """A fake pytest run whose build_and_test calls ran *cases*."""

    def run_and_record(
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        check: bool,
    ) -> subprocess.CompletedProcess[list[str]]:
        del command, cwd, check
        Path(env["COCOTB_EXECUTED_CASES_FILE"]).write_text(cases, encoding="utf-8")
        return subprocess.CompletedProcess(args=[], returncode=0)

    return MagicMock(side_effect=run_and_record)


@pytest.mark.parametrize(
    ("dut", "config", "ran", "missing"),
    [
        ("top", "width4", "", r"top\.width4"),
        (None, None, "top\twidth4\nother\tdefault\n", r"top\.width8"),
    ],
)
@pytest.mark.usefixtures("project")
def test_regression_requires_every_selected_case(
    dut: str | None, config: str | None, ran: str, missing: str
) -> None:
    with (
        patch.object(cli, "_sim"),
        patch.object(cli.subprocess, "run", record_cases(ran)),
        pytest.raises(SystemExit, match=rf"No build_and_test call ran: {missing}\."),
    ):
        cli.run_regression(
            "verilator", dut=dut, sources_file="rtl/sources.vf", config=config, jobs="1"
        )


@pytest.mark.usefixtures("project")
def test_regression_runs_each_selected_case_by_node_id() -> None:
    run = record_cases("top\twidth4\ntop\twidth8\n")
    with patch.object(cli, "_sim"), patch.object(cli.subprocess, "run", run):
        cli.run_regression(
            "verilator", dut="top", sources_file="rtl/sources.vf", config=None, jobs="1"
        )
    assert run.call_args.args[0][-2:] == [
        "tests/test_top.py::test_top[width4]",
        "tests/test_top.py::test_top[width8]",
    ]


@pytest.mark.usefixtures("project")
def test_regression_explains_a_missing_harness(capsys: pytest.CaptureFixture[str]) -> None:
    not_found = subprocess.CompletedProcess(args=[], returncode=cli.PYTEST_USAGE_ERROR)
    with (
        patch.object(cli, "_sim"),
        patch.object(cli.subprocess, "run", return_value=not_found),
        pytest.raises(SystemExit) as error,
    ):
        cli.run_regression(
            "verilator", dut="other", sources_file="rtl/sources.vf", config=None, jobs="1"
        )
    assert error.value.code == cli.PYTEST_USAGE_ERROR
    assert "test_<dut> in tests/test_<dut>.py" in capsys.readouterr().err


def profile_with_test_jobs(default_test_jobs: str) -> MagicMock:
    """A simulator profile whose ``default_test_jobs`` is *default_test_jobs*."""
    profile = MagicMock(spec=SimulatorProfile)
    profile.default_test_jobs = default_test_jobs
    return profile


@pytest.mark.parametrize(
    ("jobs", "default", "questa_gui", "expected"),
    [
        ("", "auto", None, 3),
        ("2", "auto", None, 2),
        ("", "1", None, 1),
        ("auto", "1", None, 3),
        ("", "auto", "1", 1),
    ],
)
def test_test_workers(
    monkeypatch: pytest.MonkeyPatch,
    jobs: str,
    default: str,
    questa_gui: str | None,
    expected: int,
) -> None:
    monkeypatch.setattr(cli.os, "process_cpu_count", lambda: 8)
    if questa_gui is None:
        monkeypatch.delenv("QUESTA_GUI", raising=False)
    else:
        monkeypatch.setenv("QUESTA_GUI", questa_gui)
    assert cli._test_workers(jobs, profile_with_test_jobs(default), cases=3) == expected


@pytest.mark.parametrize("jobs", ["0", "-2", "many"])
def test_test_workers_rejects_other_values(jobs: str) -> None:
    with pytest.raises(SystemExit, match="TEST_JOBS must be a positive integer or auto"):
        cli._test_workers(jobs, profile_with_test_jobs("auto"), cases=3)


@pytest.mark.parametrize(("build_jobs", "expected_build_jobs"), [(None, "2"), ("5", "5")])
@pytest.mark.usefixtures("project")
def test_regression_runs_harnesses_in_parallel_with_their_share_of_the_cpus(
    monkeypatch: pytest.MonkeyPatch, build_jobs: str | None, expected_build_jobs: str
) -> None:
    monkeypatch.setattr(cli.os, "process_cpu_count", lambda: 8)
    monkeypatch.delenv("QUESTA_GUI", raising=False)
    if build_jobs is None:
        monkeypatch.delenv("BUILD_JOBS", raising=False)
    else:
        monkeypatch.setenv("BUILD_JOBS", build_jobs)
    run = record_cases("other\tdefault\ntop\twidth4\ntop\twidth8\n")
    with (
        patch.object(cli, "_sim", return_value=profile_with_test_jobs("auto")),
        patch.object(cli.subprocess, "run", run),
    ):
        cli.run_regression(
            "verilator", dut=None, sources_file="rtl/sources.vf", config=None, jobs=""
        )
    command = run.call_args.args[0]
    assert command[3:8] == ["-n", "3", "--dist", "worksteal", "-v"]
    assert "-s" not in command
    assert run.call_args.kwargs["env"]["BUILD_JOBS"] == expected_build_jobs


@pytest.mark.usefixtures("project")
def test_report_coverage_attempts_every_case() -> None:
    def coverage_data_path(build_dir: Path) -> Path:
        return build_dir / "coverage.dat"

    profile = MagicMock(spec=SimulatorProfile)
    profile.name = "verilator"
    profile.supports_coverage = True
    profile.coverage_data_path.side_effect = coverage_data_path
    profile.report_coverage.side_effect = [SystemExit(3), None]
    args = argparse.Namespace(sim="verilator", dut="top", config=None)
    with (
        patch.object(cli, "_sim", return_value=profile),
        pytest.raises(SystemExit) as error,
    ):
        cli.cmd_report_coverage(args)
    assert error.value.code == 3
    assert profile.report_coverage.call_count == 2
