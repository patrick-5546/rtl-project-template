"""What the flow's modules share.

The defaults, finding DUTs and their configurations (:func:`discover_duts`,
:func:`hdl_configs`), the build directory layout (:func:`default_build_dir`), the
waveform layouts (:func:`waveform_layout`), the ``make`` commands that error hints
suggest (:func:`make_target_command`), and running tools and checking their versions
(:func:`run`, :func:`require_tool_version`). It imports no other module of the flow,
so each of them can import it.
"""

import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]

# Default simulator and SV filelist. Each is duplicated only by the matching
# Makefile variable (``SIM``/``SV_SOURCES_FILE``): these copies are the single
# source the CLI argparse defaults and the runner share, and the fallback used
# when the flow runs without the Makefile (e.g. a bare ``uv run pytest``).
# ``SV_SOURCES_FILE`` may name several filelists separated by whitespace (each
# handed to the simulator with its own ``-f``); ``DEFAULT_SOURCES_FILE`` is the
# single fallback when it is unset. There is no default DUT: without one, the
# flow CLI selects every DUT that has a ``tests/test_<module>.py`` harness.
DEFAULT_SIM = "verilator"
DEFAULT_SOURCES_FILE = "rtl/sources.vf"

CONFIG_MANIFEST = Path("tests") / "cocotb_configs.py"
# The one configuration, with no parameter overrides, of a DUT that has no named
# configurations in CONFIG_MANIFEST, so every DUT has at least one.
DEFAULT_CONFIG = "default"
EXECUTED_CASES_FILE_ENV = "COCOTB_EXECUTED_CASES_FILE"


def env_flag(name: str, *, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def env_str(name: str, default: str) -> str:
    """Return environment variable *name*, or *default* when unset/empty.

    Used by the simulator and viewer profiles to make tool executables (``VSIM``,
    ``VERDI``, ``GTKWAVE``, ``HTML_VIEWER``, ...) overridable from the
    environment (e.g. ``make ... VERDI=/path/to/verdi``).
    """
    value = os.environ.get(name)
    return value or default


def make_target_command(
    action: str,
    *,
    simulator: str,
    dut: str,
    config: str,
    waves: bool = False,
    hdl_coverage: bool = False,
) -> str:
    """Return an executable template Make command for an artifact workflow."""
    cmd = ["make", action, f"SIM={simulator}", f"DUT={dut}"]
    if config != DEFAULT_CONFIG:
        cmd.append(f"CONFIG={config}")
    if waves:
        cmd.append("WAVES=1")
    if hdl_coverage:
        cmd.append("HDL_COVERAGE=1")
    return shlex.join(cmd)


def artifact_build_mode(*, waves: bool, hdl_coverage: bool) -> str:
    """Return the build-path component for the enabled instrumentation."""
    if waves and hdl_coverage:
        return "waves-coverage"
    if waves:
        return "waves"
    if hdl_coverage:
        return "coverage"
    return "normal"


def run(cmd: list[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None) -> None:
    """Echo and run *cmd*, with *env* added to its environment, raising
    :class:`SystemExit` on a non-zero exit.

    Shared by the simulator/viewer profiles and the CLI to drive external tools
    (coverage reporters, waveform viewers) the way the old Makefile recipes did.
    """
    assignments = [f"{name}={value}" for name, value in (env or {}).items()]
    print("+ " + shlex.join([*assignments, *cmd]), flush=True)
    try:
        result = subprocess.run(
            cmd, cwd=cwd, check=False, env={**os.environ, **env} if env else None
        )
    except FileNotFoundError:
        raise SystemExit(f"{cmd[0]}: command not found") from None
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def require_tool_version(executable: str, minimum: str, *, tool_name: str) -> None:
    """Require *executable* to report at least *minimum* from ``--version``."""
    try:
        result = subprocess.run(
            [executable, "--version"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        raise SystemExit(f"{executable}: command not found") from None
    output = "\n".join(filter(None, (result.stdout.strip(), result.stderr.strip())))
    if result.returncode != 0:
        detail = f": {output}" if output else ""
        raise SystemExit(f"Could not query {tool_name} version from {executable}{detail}")
    match = re.search(r"\b(\d+)\.(\d+)(?:\.(\d+))?\b", output)
    if match is None:
        raise SystemExit(f"Could not parse {tool_name} version from {executable}: {output!r}")
    actual_parts = tuple(int(part or 0) for part in match.groups())
    minimum_match = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?", minimum)
    if minimum_match is None:
        raise ValueError(f"Invalid minimum version: {minimum!r}")
    minimum_parts = tuple(int(part or 0) for part in minimum_match.groups())
    if actual_parts < minimum_parts:
        raise SystemExit(
            f"{tool_name} {minimum}+ is required; {executable} reports {match.group(0)}."
        )


def require(path: Path, hint: str, *, kind: str = "file") -> None:
    """Exit with a helpful message when *path* (a file or directory) is missing."""
    ok = path.is_dir() if kind == "dir" else path.is_file()
    if not ok:
        raise SystemExit(f"{path} not found. {hint}")


def html_viewer() -> str:
    """The program that opens HTML files: ``$HTML_VIEWER``, or the platform's opener.

    That is ``open`` on macOS; on WSL, wslview (from wslu), which opens a file in
    Windows' default browser, when it is installed; and ``xdg-open`` elsewhere.
    """
    if viewer := env_str("HTML_VIEWER", ""):
        return viewer
    if sys.platform == "darwin":
        return "open"
    on_wsl = sys.platform == "linux" and "microsoft" in platform.release().lower()
    if on_wsl and shutil.which("wslview"):
        return "wslview"
    return "xdg-open"


def open_html(index: Path, *, hint: str) -> None:
    """Open an HTML report *index* with :func:`html_viewer`."""
    require(index, hint)
    viewer = html_viewer()
    if shutil.which(viewer) is None:
        raise SystemExit(
            f"{viewer}: command not found. Open {index} in a browser, or set HTML_VIEWER "
            "to a program that opens it."
        )
    run([viewer, str(index)])


def resolve_project_path(value: str | None, project_dir: Path, default: Path) -> Path:
    """Resolve *value* (or *default* when empty) against *project_dir*.

    A relative path is taken relative to *project_dir* (the repo root); an
    absolute path is used unchanged. Shared by the ``$VAR`` environment lookups
    (:func:`project_path_from_env`) and the flow CLI's path flags (e.g.
    ``--sources-file``).
    """
    path = Path(value) if value else default
    return path if path.is_absolute() else project_dir / path


def project_path_from_env(name: str, project_dir: Path, default: Path) -> Path:
    return resolve_project_path(os.environ.get(name), project_dir, default)


def optional_path_from_env(name: str, project_dir: Path) -> Path | None:
    """Resolve an optional project-relative environment path."""
    value = os.environ.get(name)
    if not value:
        return None
    return resolve_project_path(value, project_dir, project_dir)


def dut_from_test_module(test_module: str) -> str:
    """The DUT module a test file targets, by filename convention.

    ``tests/test_<module>__<variant>.py`` (and plain ``test_<module>.py``) target
    ``<module>``: the stem between the ``test_`` prefix and the first ``__``
    variant separator (or the end). RTL module names use single underscores, so
    splitting on ``__`` keeps the module unambiguous even for names like
    ``uart_rx_fifo``.
    """
    return test_module.removeprefix("test_").split("__", 1)[0]


def discover_duts(tests_dir: Path) -> list[str]:
    """Sorted, de-duplicated DUT modules discovered from ``tests/test_*.py``.

    Each ``test_*.py`` maps to its module via :func:`dut_from_test_module`;
    several files (e.g. ``test_top.py`` and ``test_top__smoke.py``) may share one
    module. Used for the ``DUT`` validation and selection in the flow CLI and its
    ``list-duts`` command.
    """
    modules = {dut_from_test_module(path.stem) for path in tests_dir.glob("test_*.py")}
    return sorted(modules)


def validate_config_name(config: str) -> str:
    """Validate and return a configuration name safe for use in paths."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", config):
        raise ValueError(
            "config must start with an alphanumeric character and contain only "
            "alphanumerics, '.', '_', or '-'"
        )
    return config


def discover_configs(project_dir: Path, dut: str) -> dict[str, dict[str, object]]:
    """Return named HDL parameter configurations from ``tests/cocotb_configs.py``."""
    manifest = project_dir / CONFIG_MANIFEST
    if not manifest.is_file():
        return {}
    spec = spec_from_file_location("_flow_cocotb_configs", manifest)
    if spec is None or spec.loader is None:
        raise ValueError(f"Unable to load configuration manifest {manifest}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    all_configs = getattr(module, "HDL_CONFIGS", None)
    if not isinstance(all_configs, Mapping):
        raise TypeError(f"{manifest}: HDL_CONFIGS must be a mapping")
    dut_configs = all_configs.get(dut, {})
    if not isinstance(dut_configs, Mapping):
        raise TypeError(f"{manifest}: HDL_CONFIGS[{dut!r}] must be a mapping")

    result: dict[str, dict[str, object]] = {}
    for config, parameters in dut_configs.items():
        if not isinstance(config, str):
            raise TypeError(f"{manifest}: configuration names must be strings")
        validate_config_name(config)
        if not isinstance(parameters, Mapping):
            raise TypeError(f"{manifest}: parameters for {dut}/{config} must be a mapping")
        result[config] = dict(parameters)
    return result


def hdl_configs(project_dir: Path, dut: str) -> dict[str, dict[str, object]]:
    """*dut*'s named HDL configurations, or its one :data:`DEFAULT_CONFIG` without them."""
    return discover_configs(project_dir, dut) or {DEFAULT_CONFIG: {}}


def default_build_dir(
    project_dir: Path,
    dut: str,
    simulator: str,
    config: str,
    artifact: str = "normal",
) -> Path:
    """Return a config- and instrumentation-isolated simulator build path.

    ``$BUILD_DIR`` relocates the ``build/`` root; the layout below it stays the
    same, so builds of different DUTs and simulators never share a directory.
    """
    root = project_path_from_env("BUILD_DIR", project_dir, project_dir / "build")
    return root / dut / simulator / validate_config_name(config) / validate_config_name(artifact)


def waveform_layout(variable: str, project_dir: Path, dut: str, config: str, suffix: str) -> Path:
    """The waveform layout, ending in *suffix*, of *dut*'s *config*: ``$variable``, or
    ``waves/<dut>/<config><suffix>`` when it exists, else ``waves/<dut>/default<suffix>``.

    :data:`DEFAULT_CONFIG` is the only configuration of a DUT without named ones, and
    its layout serves each named configuration that has none of its own. One needs its
    own when it shows other signals, or when its parameters change the width of a
    vector that the layout names with its range, as GTKWave's and Verdi's layouts do.
    """
    layouts = project_dir / "waves" / dut
    own = layouts / f"{config}{suffix}"
    return project_path_from_env(
        variable, project_dir, own if own.is_file() else layouts / f"{DEFAULT_CONFIG}{suffix}"
    )


def vsim_exe() -> str:
    """The ``vsim`` executable, overridable via ``$VSIM``."""
    return env_str("VSIM", "vsim")


def verdi_command() -> list[str]:
    """``verdi`` plus ``$VERDI_ARGS`` (default ``-nologo``) as a command prefix."""
    return [env_str("VERDI", "verdi"), *shlex.split(env_str("VERDI_ARGS", "-nologo"))]
