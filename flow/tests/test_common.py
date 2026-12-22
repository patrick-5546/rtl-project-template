import platform
import shutil
import sys
from pathlib import Path

import pytest

from flow.common import (
    artifact_build_mode,
    default_build_dir,
    discover_configs,
    discover_duts,
    html_viewer,
    make_target_command,
    run,
    validate_config_name,
    waveform_layout,
)


def test_run_adds_its_environment_and_echoes_it(capsys: pytest.CaptureFixture[str]) -> None:
    check = "import os, sys; sys.exit(os.environ.get('FLOW_TEST') != '1')"
    run([sys.executable, "-c", check], env={"FLOW_TEST": "1"})
    assert capsys.readouterr().out.startswith("+ FLOW_TEST=1 ")


def test_a_configuration_without_its_own_layout_gets_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GTKWAVE_SAVE", raising=False)
    default = tmp_path / "waves" / "top" / "default.gtkw"
    own = tmp_path / "waves" / "top" / "width4.gtkw"
    assert waveform_layout("GTKWAVE_SAVE", tmp_path, "top", "width4", ".gtkw") == default
    own.parent.mkdir(parents=True)
    own.touch()
    assert waveform_layout("GTKWAVE_SAVE", tmp_path, "top", "width4", ".gtkw") == own
    assert waveform_layout("GTKWAVE_SAVE", tmp_path, "top", "width8", ".gtkw") == default
    monkeypatch.setenv("GTKWAVE_SAVE", "mine.gtkw")
    assert waveform_layout("GTKWAVE_SAVE", tmp_path, "top", "width4", ".gtkw") == (
        tmp_path / "mine.gtkw"
    )


@pytest.mark.parametrize(
    ("system", "release", "wslview", "viewer"),
    [
        ("darwin", "25.1.0", None, "open"),
        ("linux", "6.8.0-48-generic", "/usr/bin/wslview", "xdg-open"),
        ("linux", "5.15.167.4-microsoft-standard-WSL2", "/usr/bin/wslview", "wslview"),
        ("linux", "5.15.167.4-microsoft-standard-WSL2", None, "xdg-open"),
    ],
)
def test_html_reports_open_with_the_platforms_opener(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    release: str,
    wslview: str | None,
    viewer: str,
) -> None:
    def which(name: str) -> str | None:
        return wslview if name == "wslview" else None

    monkeypatch.delenv("HTML_VIEWER", raising=False)
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(platform, "release", lambda: release)
    monkeypatch.setattr(shutil, "which", which)
    assert html_viewer() == viewer
    monkeypatch.setenv("HTML_VIEWER", "firefox")
    assert html_viewer() == "firefox"


@pytest.mark.parametrize(
    ("waves", "coverage", "expected"),
    [
        (False, False, "normal"),
        (True, False, "waves"),
        (False, True, "coverage"),
        (True, True, "waves-coverage"),
    ],
)
def test_artifact_build_mode(waves: bool, coverage: bool, expected: str) -> None:
    assert artifact_build_mode(waves=waves, hdl_coverage=coverage) == expected


def test_default_build_dir_isolates_config_and_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BUILD_DIR", raising=False)
    assert default_build_dir(tmp_path, "top", "verilator", "width4", "waves") == (
        tmp_path / "build" / "top" / "verilator" / "width4" / "waves"
    )


def test_build_dir_override_relocates_only_the_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BUILD_DIR", "custom")
    assert default_build_dir(tmp_path, "top", "verilator", "width8", "coverage") == (
        tmp_path / "custom" / "top" / "verilator" / "width8" / "coverage"
    )


@pytest.mark.parametrize("name", ["width4", "default", "fast.debug-1"])
def test_validate_config_name_accepts_safe_names(name: str) -> None:
    assert validate_config_name(name) == name


@pytest.mark.parametrize("name", ["", "../bad", "/absolute", "bad name"])
def test_validate_config_name_rejects_unsafe_names(name: str) -> None:
    with pytest.raises(ValueError, match="config must start"):
        validate_config_name(name)


def test_discover_configs_loads_manifest(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "cocotb_configs.py").write_text(
        "HDL_CONFIGS = {'top': {'width4': {'WIDTH': 4}, 'width8': {'WIDTH': 8}}}\n"
    )
    assert discover_configs(tmp_path, "top") == {
        "width4": {"WIDTH": 4},
        "width8": {"WIDTH": 8},
    }


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("HDL_CONFIGS = []\n", "HDL_CONFIGS must be a mapping"),
        ("HDL_CONFIGS = {'top': []}\n", r"HDL_CONFIGS\['top'\] must be a mapping"),
        ("HDL_CONFIGS = {'top': {1: {}}}\n", "configuration names must be strings"),
        ("HDL_CONFIGS = {'top': {'width4': 4}}\n", "parameters for top/width4"),
    ],
)
def test_discover_configs_rejects_invalid_manifest(
    tmp_path: Path,
    body: str,
    message: str,
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "cocotb_configs.py").write_text(body)
    with pytest.raises((TypeError, ValueError), match=message):
        discover_configs(tmp_path, "top")


def test_discover_duts_deduplicates_filename_variants(tmp_path: Path) -> None:
    for name in ("test_top.py", "test_top__smoke.py", "test_other.py"):
        (tmp_path / name).touch()
    assert discover_duts(tmp_path) == ["other", "top"]


def test_make_target_command_retains_selectors() -> None:
    assert (
        make_target_command(
            "waves",
            simulator="verilator",
            dut="top",
            config="width4",
            hdl_coverage=True,
        )
        == "make waves SIM=verilator DUT=top CONFIG=width4 HDL_COVERAGE=1"
    )
