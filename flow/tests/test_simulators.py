import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from flow.runner import RunConfig
from flow.simulators import (
    TIMESCALE,
    VERILATOR_CONTROL_FILE,
    QuestaProfile,
    VcsProfile,
    VerilatorProfile,
    add_lcov_line_totals,
)


def config(
    tmp_path: Path,
    *,
    waves: bool = False,
    coverage: bool = False,
    cm_hier: Path | None = None,
) -> RunConfig:
    return RunConfig(
        hdl_coverage=coverage,
        waves=waves,
        coverage_dat=tmp_path / "coverage.dat",
        wave_path=tmp_path / "wave",
        questa_args=[],
        cm_hier=cm_hier,
        build_dir=tmp_path,
        hdl_toplevel="top",
        sources_files=[tmp_path / "sources.vf"],
    )


@pytest.mark.parametrize(
    ("waves", "coverage"),
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_verilator_configure_modes(
    tmp_path: Path,
    waves: bool,
    coverage: bool,
) -> None:
    profile = VerilatorProfile()
    with patch.object(profile, "require_version"):
        args = profile.configure(config(tmp_path, waves=waves, coverage=coverage))
    assert "--timing" in args.build_args
    assert ("--trace-fst" in args.build_args) is waves
    assert ("--coverage" in args.build_args) is coverage
    assert bool(args.plusargs) is coverage


@pytest.mark.parametrize(
    ("platform", "installed", "found"),
    [("darwin", True, True), ("darwin", False, False), ("linux", True, False)],
)
def test_verilator_fst_builds_find_homebrews_lz4_on_macos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    installed: bool,
    found: bool,
) -> None:
    lz4 = tmp_path / "homebrew" / "opt" / "lz4"
    if installed:
        (lz4 / "include").mkdir(parents=True)
        (lz4 / "include" / "lz4.h").touch()
    monkeypatch.setenv("HOMEBREW_PREFIX", str(tmp_path / "homebrew"))
    monkeypatch.setattr(sys, "platform", platform)
    profile = VerilatorProfile()
    with patch.object(profile, "require_version"):
        args = profile.configure(config(tmp_path, waves=True))
    flags = ["-CFLAGS", f"-I{lz4 / 'include'}", "-LDFLAGS", f"-L{lz4 / 'lib'}"]
    assert (args.build_args[-4:] == flags) is found


def test_verilator_makes_only_the_top_levels_ports_public(tmp_path: Path) -> None:
    profile = VerilatorProfile()
    with patch.object(profile, "require_version"):
        args = profile.configure(config(tmp_path))
    ports = tmp_path / "cocotb_ports.vlt"
    assert args.build_args[-2:] == ["--no-public-flat-rw", str(ports)]
    assert 'public_flat_rw -module "top" -port "*"' in ports.read_text(encoding="utf-8")


def test_rtlbrowse_run_elaborates_the_design_like_the_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    def record(command: list[str], **_: object) -> None:
        commands.append(command)

    monkeypatch.setattr("flow.simulators.run", record)
    monkeypatch.delenv("NO_RTLBROWSE", raising=False)
    profile = VerilatorProfile()
    with patch.object(profile, "require_version"):
        build_args = profile.configure(config(tmp_path)).build_args
    profile.prepare_waves(
        tmp_path,
        tmp_path,
        "top",
        [tmp_path / "sources.vf"],
        defines={"ABV": 1},
        parameters={"WIDTH": 8},
    )
    for args in (build_args, commands[0]):
        assert args[args.index("--timescale") + 1] == TIMESCALE
        assert str(VERILATOR_CONTROL_FILE) in args
    assert {"-DABV=1", "-GWIDTH=8"} <= set(commands[0])


def test_every_verilator_build_needs_its_minimum_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verilator = tmp_path / "verilator"
    verilator.write_text("#!/bin/sh\necho 'Verilator 5.052 2026-09-05 rev v5.052'\n", "utf-8")
    verilator.chmod(0o755)
    monkeypatch.setenv("VERILATOR", str(verilator))
    with pytest.raises(SystemExit, match=r"Verilator 5\.054\+ is required"):
        VerilatorProfile().configure(config(tmp_path))


def test_questa_preserves_filelist_macros_and_timescale(tmp_path: Path) -> None:
    args = QuestaProfile().configure(config(tmp_path, waves=True, coverage=True))
    assert args.build_args[2:5] == ["-mfcu", "-timescale", "1ns/1ps"]
    assert "-voptargs=+acc" in args.test_args
    assert "-coverage" in args.test_args


@pytest.mark.parametrize("coverage", [True, False])
def test_questa_saves_coverage_on_exit_only_when_collecting_it(
    tmp_path: Path, coverage: bool
) -> None:
    args = QuestaProfile().configure(config(tmp_path, coverage=coverage))
    expected = [f"coverage save -onexit {tmp_path / 'coverage.dat'}"] if coverage else None
    assert args.pre_cmd == expected


def test_vcs_coverage_filters_constants_and_honors_cm_hier(tmp_path: Path) -> None:
    cm_hier = tmp_path / "top_cm_hier.cfg"
    cm_hier.touch()
    args = VcsProfile().configure(config(tmp_path, coverage=True, cm_hier=cm_hier))
    assert "-cm_noconst" in args.build_args
    assert "-cm_seqnoconst" in args.build_args
    assert args.build_args[-2:] == ["-cm_hier", str(cm_hier)]


def test_profile_wave_paths_are_canonical(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WAVE", "wrong.fst")
    monkeypatch.setenv("QUESTA_WAVE", "wrong.wlf")
    monkeypatch.setenv("VCS_WAVE", "wrong.fsdb")
    build_dir = tmp_path / "build"
    assert VerilatorProfile().wave_path(build_dir) == build_dir / "dump.fst"
    assert QuestaProfile().wave_path(build_dir) == build_dir / "vsim.wlf"
    assert VcsProfile().wave_path(build_dir) == build_dir / "dump.fsdb"


def test_verilator_html_report_has_no_percentage_gate(tmp_path: Path) -> None:
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    (build_dir / "coverage.info").touch()
    with (
        patch("flow.simulators.run") as run,
        patch("flow.simulators.open_html"),
    ):
        VerilatorProfile().open_coverage_html(
            tmp_path,
            build_dir,
            dut="top",
            config="width4",
        )
    command = run.call_args.args[0]
    assert "--fail-under-lines" not in command
    assert "--fail-under-branches" not in command


@pytest.mark.parametrize(
    ("platform", "preset", "env"),
    [
        ("darwin", None, {"LCOV_PURE_PERL": "1"}),
        ("darwin", "0", {}),
        ("linux", None, {}),
    ],
)
def test_genhtml_skips_lcovs_cpp_extension_on_macos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    preset: str | None,
    env: dict[str, str],
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    if preset is None:
        monkeypatch.delenv("LCOV_PURE_PERL", raising=False)
    else:
        monkeypatch.setenv("LCOV_PURE_PERL", preset)
    with patch("flow.simulators.run") as run:
        VerilatorProfile().write_coverage_html(tmp_path, tmp_path)
    assert run.call_args.kwargs["env"] == env


def test_verilator_lcov_info_gets_line_totals(tmp_path: Path) -> None:
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    (build_dir / "coverage.dat").touch()
    written = (
        "TN:verilator_coverage\n"
        "SF:top.sv\nDA:12,94\nDA:13,0\nDA:13,7\nDA:14,0\nBRF:0\nBRH:0\nend_of_record\n"
        "SF:has_totals.sv\nDA:1,1\nLF:1\nLH:1\nend_of_record\n"
        "SF:no_lines.sv\nBRF:0\nBRH:0\nend_of_record\n"
    )

    write_info: list[str] = []

    def fake_run(cmd: list[str], **_: object) -> None:
        if "--write-info" in cmd:
            write_info.extend(cmd)
            Path(cmd[cmd.index("--write-info") + 1]).write_text(written, encoding="utf-8")

    profile = VerilatorProfile()
    with (
        patch.object(profile, "require_version"),
        patch("flow.simulators.run", side_effect=fake_run),
    ):
        profile.report_coverage(
            tmp_path, build_dir, build_dir / "coverage.dat", dut="top", config="width4"
        )
    # Verilator's own totals count a point as hit at one hit, as LCOV does.
    assert write_info[write_info.index("--annotate-min") + 1] == "1"
    info = build_dir / "coverage.info"
    expected = written.replace(
        "BRH:0\nend_of_record\nSF:has", "BRH:0\nLF:3\nLH:2\nend_of_record\nSF:has", 1
    )
    assert info.read_text(encoding="utf-8") == expected
    add_lcov_line_totals(info)
    assert info.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize("rebuild", [False, True])
def test_vcs_keeps_its_coverage_database_with_its_build(tmp_path: Path, rebuild: bool) -> None:
    outputs = VcsProfile().run_outputs(tmp_path, rebuild=rebuild)
    assert (tmp_path / "coverage.vdb" in outputs) is rebuild


@pytest.mark.parametrize("coverage_html", [None, "1"])
def test_verilator_report_writes_html_on_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coverage_html: str | None,
) -> None:
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    (build_dir / "coverage.dat").touch()
    monkeypatch.delenv("GENHTML", raising=False)
    if coverage_html is None:
        monkeypatch.delenv("COVERAGE_HTML", raising=False)
    else:
        monkeypatch.setenv("COVERAGE_HTML", coverage_html)
    tools: list[str] = []

    def fake_run(cmd: list[str], **_: object) -> None:
        tools.append(cmd[0])
        if "--write-info" in cmd:
            Path(cmd[cmd.index("--write-info") + 1]).write_text("end_of_record\n", encoding="utf-8")

    profile = VerilatorProfile()
    with (
        patch.object(profile, "require_version"),
        patch("flow.simulators.run", side_effect=fake_run),
    ):
        profile.report_coverage(
            tmp_path, build_dir, build_dir / "coverage.dat", dut="top", config="width4"
        )
    assert ("genhtml" in tools) is (coverage_html == "1")
