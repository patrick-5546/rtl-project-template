# Workflows

How to run the tests, add RTL and tests, and use named configurations,
assertions, coverage and waveforms. `make help` lists every target and variable.

## Running tests

`make test` runs the cocotb tests, through pytest, of every DUT that has a
`tests/test_<module>.py` harness, in each of its HDL configurations. Select one
DUT with `DUT=<module>`, one of its configurations with `CONFIG=<name>`
(`make configs` lists them), one cocotb test with `TEST=<name>`, or the tests
whose names match a regex with `TEST_FILTER=<regex>`. The run fails unless every
selected configuration ran. `make coverage` selects the same way, while the
commands that open one waveform or coverage report (`waves`, `open-waves`,
`open-coverage`, `open-coverage-html`) need `DUT` when there are several DUTs,
and `CONFIG` when the DUT has several configurations. `SIM=questa` or `SIM=vcs`
selects another simulator for the test, coverage and waveform targets.

`make test` and `make coverage` run several harnesses at once: as many as the
CPUs, or the `TEST_JOBS=<n>` that you give. A harness's output then appears only
if it fails, in pytest's summary. `TEST_JOBS=1` runs one harness at a time and
streams each one's output, as a run of one DUT and configuration always does.
Either way, each harness also saves its output in its
[build directory](#build-directories). Each Verilator build compiles with its
share of the CPUs, unless `BUILD_JOBS` sets the jobs per build. Questa and VCS
take a license per simulation, so they run one harness at a time unless
`TEST_JOBS` is set.

`SV_SOURCES_FILE` names the filelists to compile, `rtl/sources.vf` by default;
give several, space-separated, to compile more RTL (e.g.
`make test SV_SOURCES_FILE='rtl/sources.vf rtl/extra.vf'`).

Questa and VCS rebuild on every run unless `REBUILD=0`, which reuses the last
build while its settings and input files are unchanged, and otherwise rebuilds
and says why. Verilator always rebuilds incrementally.

## Adding RTL

- Put new RTL in `rtl/` and list it in `rtl/sources.vf`, the filelist that the
  simulators and the Verilator and slang linters compile; its header describes
  its entries. Verible finds the files to lint and format by itself.
- Put third-party RTL, unmodified, in `rtl/vendor/<ip>/`, with its license: copy
  it there, add it as a Git submodule, or make `rtl/vendor/<ip>` a relative
  symlink to a directory elsewhere in your repository. List the files that the
  design needs in `rtl/sources.vf`, after your own. The flow compiles them, but
  their warnings do not fail `make lint`, and `make format` leaves `rtl/vendor/`
  unchanged.
- Give each module a specification in `docs/design/<module>.md`, with its
  parameters, ports, behavior and verification, and update it with the RTL.
- Name inputs `_i`, outputs `_o` and active-low reset inputs `_ni`. Prefer
  explicit port directions, `logic` signals, and parameterized widths where they
  keep a module reusable.
- A module needs no `` `timescale ``: the flow builds and lints one without it at
  `1ns/1ps`, on every simulator. But a file's `` `timescale `` also applies to
  the files after it in `rtl/sources.vf`, so list those that declare one last.
- Verilator builds and lints with `--timing`, so delays take effect as on Questa
  and VCS. Verilator generates code to schedule each one, though, so a file with
  a delay on every gate, such as a gate-level netlist or a cell library, can
  make Verilator builds many times slower and larger. To ignore that file's
  delays, add `timing_off -file "*/<file>"` to `rtl/verilator.vlt`.

## Writing tests

A module's tests go in `tests/test_<module>.py`, where `<module>` is the RTL top
module that the flow builds for them. The file's pytest function
`test_<module>`, its harness, builds the module and runs the file's cocotb tests
once per HDL configuration. For a module `fifo`, in `tests/test_fifo.py`:

```python
@pytest.mark.parametrize(("config", "parameters"), config_params(Path(__file__).stem))
def test_fifo(config: str, parameters: dict[str, object]) -> None:
    build_and_test(test_module=Path(__file__).stem, config=config, parameters=parameters)
```

The flow runs each selected DUT and configuration by its pytest node ID,
`tests/test_<module>.py::test_<module>[<config>]`, so keep the harness's name. A
bare `uv run pytest` runs every harness in every configuration.

Keep tests deterministic and focused on behavior visible at the module's ports,
and use current cocotb APIs: `unit="ns"`, not the deprecated `units="ns"`.

Draw a test's random stimulus from `random.Random(seed)`, and run the test once
per seed in `tests/seeds.py`:

```python
import random

from tests.seeds import SEEDS


@cocotb.test()
@cocotb.parametrize(seed=SEEDS)
async def random_inputs(dut: Any, seed: int) -> None:
    rng = random.Random(seed)
    ...
```

The `random` module itself would not reproduce a failure: cocotb seeds it from
the clock unless `COCOTB_RANDOM_SEED` is set. cocotb reports each seed's run as
its own test, such as `random_inputs/seed=3`, which
`make test TEST=random_inputs/seed=3` runs again.

With Verilator, a test can reach the top level's ports only. cocotb would build
with `--public-flat-rw`, which lets tests read and write every signal but stops
Verilator from optimizing the design, so the flow turns it off: a large design
then simulates and builds several times faster. To read an internal signal,
add `/*verilator public_flat_rd*/` to its declaration (`public_flat_rw` to also
write it), or a line such as `public_flat_rd -module "fifo" -var "count"` to
`rtl/verilator.vlt`. Other simulators ignore the comment. Waveforms and
coverage include every signal either way.

To split a module's tests across files, put them in `test_<module>__<variant>.py`
files that hold only `@cocotb.test()` functions, and have the harness in
`test_<module>.py` pass their sorted names (e.g. from
`glob("test_<module>__*.py")`) as `test_module`: they then build once and share
one summary. These filename variants only group tests; they have nothing to do
with the named HDL configurations.

## Named HDL configurations

`tests/cocotb_configs.py` maps each DUT's configuration names to top-level
parameter values. It must stay import-safe: the flow reads it without a
simulator.

```python
HDL_CONFIGS = {
    "fifo": {
        "width8": {"WIDTH": 8},
        "width32": {"WIDTH": 32},
    },
}
```

`config_params` turns a DUT's entry into its harness's parameters; a DUT without
one has a single configuration, `default`, with no overrides. A test reads the
value that its build used with `active_parameter("WIDTH", 8)`: the runner
exports the configuration as `COCOTB_CONFIG` and each parameter as
`COCOTB_PARAM_<name>`.

## Assertions

Assertions on a module's ports check its specification, which any
implementation must meet, so they go in a checker module of their own, with the
module's cover properties and covergroups: `<module>_abv` in
`abv/<module>_abv.sv`, which `rtl/sources.vf` lists. The file ends with a `bind`
that instantiates the checker in every instance of the module, and all of it is
inside `` `ifdef ABV ``: `ABV=1` enables the checkers, and `make coverage` does
unless given `ABV=0`. The module's RTL does not refer to its checker, which sees
only the ports and parameters that the bind connects:

```systemverilog
`ifdef ABV

module fifo_abv #(
    parameter int unsigned WIDTH = 8
) (
    input logic clk_i,
    input logic rst_ni,
    input logic rd_ready_i,
    input logic rd_valid_i,
    input logic [WIDTH-1:0] rd_data_i
);

  default clocking cb @(posedge clk_i);
  endclocking
  default disable iff (!rst_ni);

  // A stalled word holds until the reader takes it.
  rd_stall_holds_word_a :
  assert property (rd_valid_i && !rd_ready_i |=> rd_valid_i && $stable(rd_data_i))
  else $fatal(1, "the word changed while the reader stalled");

  rd_stall_c :
  cover property (rd_valid_i && !rd_ready_i);

endmodule

bind fifo fifo_abv #(
    .WIDTH(WIDTH)
) i_fifo_abv (
    .rd_valid_i(rd_valid_o),
    .rd_data_i (rd_data_o),
    .*
);

`endif
```

A checker:

- is a module, not SystemVerilog's `checker`, which Verible cannot parse
  ([verible#2536](https://github.com/chipsalliance/verible/issues/2536));
- takes only the ports, or the bits of a port, that its properties use, since
  Verilator's lint rejects an unused input;
- names each input after the port that it connects to, with an input's `_i`
  suffix, and its instance with an `i_` prefix, as slang-tidy requires; the bind
  connects by name each input whose name differs from its port's, or that takes
  part of a port, and the rest with `.*`;
- gives every property the module's clock and reset with `default clocking` and
  `default disable iff`, and overrides the reset with `disable iff (1'b0)` in a
  property that must hold during reset; a comment between `default disable iff`
  and the first property keeps Verible's formatter from joining that property's
  label onto its line
  ([verible#2665](https://github.com/chipsalliance/verible/issues/2665));
- covers each implication's antecedent, so that a vacuous pass shows as a
  coverage hole: Verilator, unlike Questa and VCS, records no pass, fail or
  vacuous counts for assertions
  ([verilator#9202](https://github.com/verilator/verilator/issues/9202)).

Assertions on a module's internal signals check its implementation, so they go
in its RTL, inside `` `ifdef ABV ``. `rtl/verilator.vlt` keeps the checkers' own
logic out of the code coverage, while their cover properties and covergroups
count, as the RTL's do.

## Coverage

`make coverage` runs the tests with coverage and assertions enabled, then reports
each selected configuration's coverage. With Verilator, that is a summary per
coverage type, LCOV data, and an annotated copy of the sources, which marks each
unhit point with `%00`; `make open-coverage-html CONFIG=<name>` writes and opens
LCOV's HTML report for one configuration, and `COVERAGE_HTML=1` makes
`make coverage` write it for each. With `SIM=questa` or `SIM=vcs`,
`make coverage` writes the simulator's own reports, and `make open-coverage`
opens one in the simulator's coverage GUI. On WSL, HTML reports open in Windows'
browser through wslu's `wslview` when it is installed; `HTML_VIEWER` sets
another program.

The reports fail on missing data or tool errors, but no simulator's report fails
on a coverage hole. [Tools](tools.md#coverage) compares what each simulator
collects.

## Waveforms

`make waves` runs the tests with waveform dumping, then opens the waveform in the
simulator's viewer; `make open-waves` opens the last one again. Each viewer
loads its layout ([Tools](tools.md#waveform-viewers)) from
`waves/<DUT>/<CONFIG>.*`, or from `waves/<DUT>/default.*` when that does not
exist; `make help` lists the variables that select another. With Verilator, the
wave targets also open GTKWave's RTLBrowse window, which annotates the source
with the waveform's values; `NO_RTLBROWSE=1` skips it.

A DUT without named configurations needs only `default` layouts. A named
configuration needs its own when it shows other signals, or when its parameters
change the range of a vector that a GTKWave or Verdi layout names, since those
viewers leave out a vector whose range differs. So configurations that change a
port's width each need their own GTKWave and Verdi layouts, but can share a
Questa layout, which names a vector without its range.

## Build directories

Each DUT, simulator, configuration and instrumentation builds in its own
directory, so switching between them does not rebuild the others:

```text
build/<dut>/<sim>/<config>/normal/
build/<dut>/<sim>/<config>/waves/
build/<dut>/<sim>/<config>/coverage/
build/<dut>/<sim>/<config>/waves-coverage/
```

Each directory also holds its run's waveform, coverage data and reports, which
the run deletes first, so a build that fails leaves no older ones behind. Its
`test.log` has everything that the last run's build and tests printed, without
color. `tail -f` on it follows a run that is still going. A waveform or
coverage database can also come from a `WAVES=1 HDL_COVERAGE=1` run,
in `waves-coverage/`: `open-waves`, `open-coverage` and `open-coverage-html`
then use the newer of the two and say which, unless `HDL_COVERAGE` (for a
waveform) or `WAVES` (for coverage) selects one. `make waves` and
`make coverage` always open what their own run made.

`BUILD_DIR=<path>` moves the root of this tree. `make clean` removes `build/`,
but not a moved root.
