"""Building the RTL and running its cocotb tests.

:func:`build_and_test` is what each DUT's pytest harness calls: it builds the DUT
in one HDL configuration with cocotb's Python runner, with the arguments that
the simulator's profile in :mod:`flow.simulators` adds, and then runs the
harness's cocotb tests. Everything else it reads from the environment, as the
Makefile and the flow CLI set it (``SIM``, ``ABV``, ``WAVES``, ``HDL_COVERAGE``,
``TEST``, ``REBUILD``, ...).
"""

import json
import logging
import os
import re
import select
import shlex
import shutil
import sys
import termios
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, TextIO, override

import cocotb_tools.runner as cocotb_runner
from cocotb_tools.runner import get_runner

from flow.build_inputs import filelist_dependencies, files_digest
from flow.common import (
    DEFAULT_CONFIG,
    DEFAULT_SIM,
    DEFAULT_SOURCES_FILE,
    EXECUTED_CASES_FILE_ENV,
    PROJECT_DIR,
    artifact_build_mode,
    default_build_dir,
    dut_from_test_module,
    env_flag,
    env_str,
    hdl_configs,
    optional_path_from_env,
    require,
    resolve_project_path,
    validate_config_name,
)
from flow.simulators import SIMULATORS, RunConfig, SimArgs, SimulatorProfile

if TYPE_CHECKING:
    from _pytest.mark.structures import ParameterSet

# What each build directory's last build was made from, for REBUILD=0.
BUILD_RECORD = "flow-build.json"
# What each build directory's last run printed, without color (tee_output).
RUN_LOG = "test.log"
# An ANSI escape sequence, such as a color, which tee_output leaves out of a log.
_ANSI_ESCAPE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")


def active_parameter(name: str, default: int) -> int:
    """Return an integer HDL parameter exported to the cocotb subprocess."""
    return int(os.environ.get(f"COCOTB_PARAM_{name}", default))


def build_jobs() -> int:
    """Return how many C++ files a Verilator build compiles at once.

    ``BUILD_JOBS`` sets it, capped at the CPUs that this process may use, which
    are also the default (cocotb's own default is 4). When harnesses run in
    parallel, the flow CLI sets ``BUILD_JOBS`` to each one's share of the CPUs.
    """
    cpus = os.process_cpu_count() or 1
    value = os.environ.get("BUILD_JOBS")
    if not value or not value.strip():
        return cpus
    return max(1, min(int(value), cpus))


def expose_tool_on_path(name: str) -> None:
    """Prepend the directory of an overridden simulator executable to ``PATH``."""
    value = os.environ.get(name)
    if not value:
        return
    executable = Path(value).expanduser()
    if executable.parent == Path():
        return
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    directory = str(executable.parent.resolve())
    os.environ["PATH"] = os.pathsep.join(
        [directory, *(entry for entry in path_entries if entry != directory)]
    )


class _CommandEchoFormatter(logging.Formatter):
    """Render cocotb runner command logs in the project's ``+ <cmd>`` style.

    cocotb's runner logs every subprocess it launches as
    ``"Running command %s in directory %s"`` (the command is the first log
    argument); reformat those to match the ``+ <cmd>`` echoes :func:`run`
    already prints for the coverage/waveform tools. Any other record (e.g.
    ``"Removing: ..."``) is passed through unchanged, so a future cocotb wording
    change still prints the command rather than hiding it.
    """

    @override
    def format(self, record: logging.LogRecord) -> str:
        if (
            record.msg == "Running command %s in directory %s"
            and isinstance(record.args, tuple)
            and record.args
        ):
            return f"+ {record.args[0]}"
        return record.getMessage()


class _StdoutHandler(logging.StreamHandler[TextIO]):
    """Write each record to ``sys.stdout`` as it is then.

    :func:`tee_output` replaces ``sys.stdout`` for each harness's run, so a
    stream fixed when the handler was attached would be the first run's, since
    closed.
    """

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


def echo_runner_commands(runner_log: logging.Logger) -> None:
    """Make cocotb's actual build/sim subprocess commands print to stdout.

    cocotb logs each command it runs (verilator, make, the simulator
    executable, vsim, vcs/simv) at ``INFO``, but with no INFO handler configured
    those records are dropped by Python's default WARNING-only "last resort"
    handler (and pytest's log capture hides them too). Attach a stdout handler
    so every shell command is visible, and in the run's log, matching the
    ``+ <cmd>`` echoes used for the coverage and waveform tools. ``propagate``
    is disabled so the records bypass pytest's capture and are not printed
    twice.

    Idempotent: cocotb's per-simulator loggers are process-global singletons and
    :func:`build_and_test` runs once per test file, so only one handler is ever
    attached.
    """
    marker = "_flow_command_echo"
    if any(getattr(handler, marker, False) for handler in runner_log.handlers):
        return
    handler = _StdoutHandler(sys.stdout)
    setattr(handler, marker, True)
    handler.setFormatter(_CommandEchoFormatter())
    runner_log.addHandler(handler)
    runner_log.propagate = False


@contextmanager
def tee_output(log: Path) -> Generator[None]:
    """Copy everything printed in the ``with`` block to stdout and to *log*.

    Python's ``sys.stdout`` and ``sys.stderr``, and the processes started in the
    block, write to a pseudo-terminal. A thread copies what they write to the
    real stdout as it comes, and to *log* without color. On a pipe or a file, a
    program's C library holds its stdout back in a buffer, so a simulator's
    ``$display`` output would come late, and after its stderr; on a terminal, it
    sends each line as it is written.
    """
    with log.open("wb") as log_file:
        reader, writer = os.openpty()
        attributes = termios.tcgetattr(writer)
        attributes[1] &= ~termios.ONLCR  # pass "\n" on, not "\r\n"
        termios.tcsetattr(writer, termios.TCSANOW, attributes)
        sys.stdout.flush()
        sys.stderr.flush()
        stdout, stderr = os.dup(1), os.dup(2)
        finished = threading.Event()
        copier = threading.Thread(
            target=_copy_output, args=(reader, stdout, log_file, finished), daemon=True
        )
        copier.start()
        try:
            os.dup2(writer, 1)
            os.dup2(writer, 2)
            with (
                open(
                    1, "w", buffering=1, encoding="utf-8", errors="replace", closefd=False
                ) as stream,
                redirect_stdout(stream),
                redirect_stderr(stream),
            ):
                yield
        finally:
            os.dup2(stdout, 1)
            os.dup2(stderr, 2)
            os.close(writer)
            finished.set()
            copier.join()
            for fd in (reader, stdout, stderr):
                os.close(fd)


def _copy_output(reader: int, stdout: int, log: BinaryIO, finished: threading.Event) -> None:
    """Copy what *reader* receives to *stdout*, and to *log* line by line without color.

    Ends at the end of the output, or once *finished* is set and no more comes,
    in case a process that the block started still holds the pseudo-terminal open.
    """
    to_stdout = True
    line = b""
    while True:
        if not select.select([reader], [], [], 0.05)[0]:
            if finished.is_set():
                break
            continue
        try:
            data = os.read(reader, 65536)
        except OSError:  # Linux reports EIO at the end of the output
            break
        if not data:
            break
        if to_stdout:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(stdout, view) :]
            except OSError:  # e.g. `make test | head` has exited: keep logging
                to_stdout = False
        *lines, line = (line + data).split(b"\n")
        log.writelines(_ANSI_ESCAPE.sub(b"", complete) + b"\n" for complete in lines)
        log.flush()
    log.write(_ANSI_ESCAPE.sub(b"", line))


def build_changes(record: Path, build: Mapping[str, object]) -> str:
    """Say how *build* differs from the build that *record* describes, or ``""``.

    ``REBUILD=0`` reuses a build only when its inputs -- simulator, executable,
    top level, sources, build arguments, defines, parameters, waveform tracing
    and input files -- are the ones it was made from.
    """
    try:
        previous = json.loads(record.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return "its inputs were not recorded"
    if not isinstance(previous, dict):
        return "its inputs were not recorded"
    current = json.loads(json.dumps(build))
    changed = sorted(
        key for key in current.keys() | previous.keys() if previous.get(key) != current.get(key)
    )
    return f"its {', '.join(changed)} changed" if changed else ""


def resolve_sources_files(value: str | None, project_dir: Path) -> list[Path]:
    """Resolve a whitespace-separated *value* of filelists against *project_dir*.

    ``SV_SOURCES_FILE`` (and the flow CLI's ``--sources-file``) may name several
    SystemVerilog filelists separated by whitespace; each entry is resolved like
    :func:`resolve_project_path` (relative paths against the repo root, absolute
    paths unchanged), and every list is handed to the simulator with its own
    ``-f``. An empty/unset *value* falls back to the single
    :data:`DEFAULT_SOURCES_FILE`. Individual paths therefore cannot contain
    spaces, matching the absolute-path convention of ``rtl/sources.vf``.
    """
    default = project_dir / DEFAULT_SOURCES_FILE
    tokens: list[str] = value.split() if value else []
    if not tokens:
        return [default]
    return [resolve_project_path(token, project_dir, default) for token in tokens]


def config_params(test_module: str, project_dir: Path = PROJECT_DIR) -> list[ParameterSet]:
    """One pytest parameter set per HDL configuration of *test_module*'s DUT.

    A harness parameterizes its ``(config, parameters)`` arguments with these and
    passes both to :func:`build_and_test`; each set's id is its configuration name.
    """
    import pytest

    configs = hdl_configs(project_dir, dut_from_test_module(test_module))
    return [pytest.param(name, parameters, id=name) for name, parameters in configs.items()]


def default_coverage_dat(build_dir: Path, profile: SimulatorProfile | None) -> Path:
    """Return the profile's canonical coverage artifact under *build_dir*."""
    return profile.coverage_data_path(build_dir) if profile else build_dir / "coverage.dat"


def default_sources_files(project_dir: Path) -> list[Path]:
    """``$SV_SOURCES_FILE`` overrides (whitespace-separated), or ``rtl/sources.vf``.

    The flow CLI sets ``SV_SOURCES_FILE`` in the regression subprocess from its
    ``--sources-file`` flag (the channel the Makefile passes ``SV_SOURCES_FILE``
    through), so this resolves the same list(s) the SV lint/format targets parse.
    Several filelists may be given, separated by whitespace; each is handed to
    the simulator with its own ``-f``.
    """
    return resolve_sources_files(os.environ.get("SV_SOURCES_FILE"), project_dir)


def build_and_test(
    test_module: str | list[str],
    *,
    config: str = DEFAULT_CONFIG,
    parameters: Mapping[str, object] | None = None,
) -> None:
    """Build RTL and run the cocotb tests in *test_module* for its DUT.

    *test_module* is a single module name or a list of them. A list is built
    once and run together in one simulator process, so every test shares one
    build and lands in a single end-of-test summary (and one waveform) -- this
    is how a ``test_<module>`` aggregator can run its
    ``test_<module>__<variant>`` modules together.

    The DUT is derived from *test_module* (the first entry, for a list) by
    filename convention (:func:`dut_from_test_module`):
    ``test_<module>__<variant>`` -> ``<module>``.
    *config* names the HDL configuration and *parameters* holds its top-level
    parameter overrides; a harness passes each pair that :func:`config_params`
    yields. Each configuration builds in its own directory. The flow CLI selects
    DUTs and configurations by running harnesses by their pytest node IDs, so
    this function runs whatever pytest calls it with. The derived module drives
    the build dir, the GTKWave stems, and the waveform layouts
    (:func:`waveform_layout`).

    All other configuration (SIM, BUILD_DIR, TEST, ABV, HDL_COVERAGE, etc.) is
    read from environment variables, matching the Makefile-driven workflow.
    Per-simulator defaults (coverage-artifact path, build/test arguments) come
    from the matching profile in :mod:`flow.simulators`.

    Everything that the build and the tests print also goes to ``test.log`` in
    the build directory (:func:`tee_output`).
    """
    first_module = test_module if isinstance(test_module, str) else test_module[0]
    hdl_toplevel = dut_from_test_module(first_module)
    parameters = dict(parameters or {})
    validate_config_name(config)
    invalid_parameters = [
        name for name in parameters if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name)
    ]
    if invalid_parameters:
        raise ValueError(f"invalid HDL parameter names: {invalid_parameters}")

    executed_cases_file = os.environ.get(EXECUTED_CASES_FILE_ENV) or None

    project_dir = PROJECT_DIR
    # The filelists anchor their paths at ``${PROJECT_ROOT}``, which the
    # simulators expand. The Makefile sets it; a bare ``pytest`` run does not.
    os.environ.setdefault("PROJECT_ROOT", str(project_dir))
    test_dir = project_dir / "tests"
    simulator = env_str("SIM", DEFAULT_SIM)
    profile = SIMULATORS.get(simulator)
    hdl_coverage = env_flag("HDL_COVERAGE", default=False)
    waves_enabled = env_flag("WAVES", default=False)
    artifact = artifact_build_mode(waves=waves_enabled, hdl_coverage=hdl_coverage)
    build_dir = default_build_dir(project_dir, hdl_toplevel, simulator, config, artifact)
    wave_path = profile.wave_path(build_dir) if profile else build_dir / "dump.vcd"
    cm_hier = optional_path_from_env("CM_HIER", project_dir)
    # The cocotb sim subprocess loads the test module from ``test_dir`` and must
    # also import the ``flow`` package (via ``project_dir``); expose both.
    pythonpath = os.pathsep.join(
        filter(None, [str(project_dir), str(test_dir), os.environ.get("PYTHONPATH", "")])
    )
    selected_test = os.environ.get("TEST") or None
    test_filter = os.environ.get("TEST_FILTER") or None
    rebuild = env_flag("REBUILD", default=True)
    abv = env_flag("ABV", default=False)
    coverage_dat = default_coverage_dat(build_dir, profile)
    sources_files = default_sources_files(project_dir)
    for sources_file in sources_files:
        require(sources_file, "Set SV_SOURCES_FILE to a valid filelist (see rtl/sources.vf).")
    if selected_test and test_filter:
        raise ValueError("Set either TEST or TEST_FILTER, not both.")
    if selected_test:
        test_filter = rf"(^|.*\.){re.escape(selected_test)}$"
    if hdl_coverage and not (profile and profile.supports_coverage):
        supported = ", ".join(sorted(n for n, p in SIMULATORS.items() if p.supports_coverage))
        raise ValueError(f"HDL_COVERAGE=1 is supported for these simulators: {supported}.")

    sources: list[Path] = []
    defines: dict[str, object] = {}
    if abv:
        defines["ABV"] = 1

    if hdl_coverage:
        coverage_dat.parent.mkdir(parents=True, exist_ok=True)
    sim_args = (
        profile.configure(
            RunConfig(
                hdl_coverage=hdl_coverage,
                waves=waves_enabled,
                coverage_dat=coverage_dat,
                wave_path=wave_path,
                questa_args=shlex.split(os.environ.get("QUESTA_ARGS", "")),
                cm_hier=cm_hier,
                build_dir=build_dir,
                hdl_toplevel=hdl_toplevel,
                sources_files=sources_files,
            )
        )
        if profile
        else SimArgs(build_args=[arg for f in sources_files for arg in ("-f", str(f))])
    )
    build_args = sim_args.build_args
    plusargs = sim_args.plusargs
    test_args = sim_args.test_args
    pre_cmd = sim_args.pre_cmd
    sources.extend(sim_args.sources)

    executable_override = {
        "verilator": "VERILATOR",
        "questa": "VSIM",
        "vcs": "VCS",
    }.get(simulator)
    if executable_override:
        expose_tool_on_path(executable_override)
    # cocotb's REBUILD=0 checks only what it is given: VCS reuses simv when it is
    # newer than ``sources``, which leaves out the RTL that the filelists name,
    # and Questa compiles with -incr whatever the defines. So record what each
    # build was made from, including a digest of its input files -- the RTL that
    # the filelists reach and the files that build arguments name -- and rebuild
    # when any of it changes.
    build_record = build_dir / BUILD_RECORD
    input_files = [
        *filelist_dependencies(sources_files, project_dir),
        *(Path(argument) for argument in build_args if Path(argument).is_file()),
    ]
    build_inputs = {
        "simulator": simulator,
        "executable": os.environ.get(executable_override, "") if executable_override else "",
        "top level": hdl_toplevel,
        "sources": [str(source) for source in sources],
        "build arguments": build_args,
        "defines": {name: str(value) for name, value in defines.items()},
        "parameters": {name: str(value) for name, value in parameters.items()},
        "waveform tracing": waves_enabled,
        "input files": files_digest(input_files),
    }
    extra_env = {
        "PYTHONPATH": pythonpath,
        **{f"COCOTB_PARAM_{name}": str(value) for name, value in parameters.items()},
    }
    extra_env["COCOTB_CONFIG"] = config
    # cocotb colors its output when its stdout is a terminal, which tee_output's
    # pseudo-terminal always is and Questa's transcript never is, so the real
    # stdout decides, unless COCOTB_ANSI_OUTPUT or NO_COLOR already does.
    if "COCOTB_ANSI_OUTPUT" not in os.environ and not os.environ.get("NO_COLOR"):
        extra_env["COCOTB_ANSI_OUTPUT"] = "1" if sys.stdout.isatty() else "0"
    build_dir.mkdir(parents=True, exist_ok=True)
    with tee_output(build_dir / RUN_LOG):
        if not rebuild and (changes := build_changes(build_record, build_inputs)):
            print(f"REBUILD=0: rebuilding {build_dir}, because {changes}.", flush=True)
            rebuild = True
        if rebuild:
            build_record.unlink(missing_ok=True)
        for output in profile.run_outputs(build_dir, rebuild=rebuild) if profile else []:
            if output.is_dir():
                shutil.rmtree(output)
            else:
                output.unlink(missing_ok=True)
        runner = get_runner(simulator)
        echo_runner_commands(runner.log)
        cocotb_runner.MAX_PARALLEL_BUILD_JOBS = build_jobs()
        runner.build(
            sources=sources,
            includes=[],
            defines=defines,
            build_args=build_args,
            hdl_toplevel=hdl_toplevel,
            build_dir=build_dir,
            always=rebuild,
            waves=waves_enabled,
            parameters=parameters,
        )
        build_record.write_text(json.dumps(build_inputs, indent=2) + "\n", encoding="utf-8")
        if waves_enabled and profile:
            profile.prepare_waves(
                project_dir,
                build_dir,
                hdl_toplevel,
                sources_files,
                defines=defines,
                parameters=parameters,
            )
        runner.test(
            hdl_toplevel=hdl_toplevel,
            hdl_toplevel_lang="verilog",
            test_module=test_module,
            test_filter=test_filter,
            build_dir=build_dir,
            waves=waves_enabled,
            extra_env=extra_env,
            test_args=test_args,
            plusargs=plusargs,
            pre_cmd=pre_cmd,
        )
    if executed_cases_file:
        # Parallel harnesses append to the same file. Each writes its line at
        # once, in append mode, so the lines do not interleave.
        with Path(executed_cases_file).open("a", encoding="utf-8") as stream:
            stream.write(f"{hdl_toplevel}\t{config}\n")
