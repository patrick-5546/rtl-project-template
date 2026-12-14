# RTL Project Template

A template for SystemVerilog RTL projects. cocotb tests run through pytest on
Verilator by default, with Questa and VCS profiles; Verible, Verilator and slang
lint and format the RTL; the flow collects code and functional coverage and
opens waveforms with reusable layouts. A Makefile is the front end to a small
Python package, `flow/`, that drives the tools.

## Layout

- `rtl/`: the RTL and its filelists.
  - `top.sv`: a parameterized counter, the example design.
  - `sources.vf`: the compilation filelist (the default `SV_SOURCES_FILE`).
  - `verilator.vlt`: Verilator's lint waivers and other settings.
- `abv/`: the assertion checkers, which `bind` attaches to the RTL when
  `ABV=1`.
  - `top_abv.sv`: `top`'s assertions, cover properties and covergroup.
- `tests/`: the cocotb tests, launched by pytest.
  - `test_top.py`: tests for `top`.
  - `cocotb_configs.py`: named HDL parameter configurations.
  - `seeds.py`: the seeds that each randomized test runs once with.
- `flow/`: the build, run and view flow that the Makefile calls, with its own
  unit tests in `flow/tests/` and its README.
- `waves/`: the waveform viewers' layouts, by DUT and configuration.
- `docs/`: the documentation below: `design/` holds the design's
  specifications, and `flow/` the flow's guides.
- `Makefile`, `pyproject.toml` (uv-managed Python dependencies and tool
  settings), `mise.toml` and `mise.lock` (the tools that mise installs),
  `.slang-tidy` (slang-tidy's checks), `.slang/server.json` (the slang language
  server's settings), and `AGENTS.md` (instructions for coding agents).

Generated artifacts are ignored by Git and stay under `build/`.

## Quick start

Install [mise](https://mise.jdx.dev/getting-started.html), which installs the
external tools at the versions that CI uses; [Tools](docs/flow/tools.md) has
the details, and the little that mise does not install.

```text
mise trust   # trust the checkout's mise.toml
mise install # install its tools
make doctor  # check the installed tools and their versions
make test    # run the cocotb regression of every DUT
make lint    # run all lint and type checks
make help    # list every target, override variable and simulator
```

## Start a project from this template

Create a repository from this template (on GitHub, **Use this template**), make
it yours, then delete this section:

1. Rename the project: `name` and `description` in `pyproject.toml`, then run
   `uv lock`; and this README's title, overview and layout.
2. Replace the example design, `top`, with your own
   ([Workflows](docs/flow/workflows.md) describes each part):
   - the RTL in `rtl/`, listed in `rtl/sources.vf`, with third-party RTL in
     `rtl/vendor/`;
   - a test file per top module, `tests/test_<module>.py`, with the module's
     named configurations in `tests/cocotb_configs.py`;
   - a specification per module in `docs/design/`, linked from this README;
   - the assertion checkers in `abv/`, listed in `rtl/sources.vf`, and the
     waveform layouts in `waves/`, which are optional.
3. Run `make doctor`, `make lint`, `make test` and `make coverage`, then push:
   CI runs the same checks.

## Documentation

The design:

- [top](docs/design/top.md): the example counter's specification.

The flow:

- [Workflows](docs/flow/workflows.md): running tests, adding RTL and tests,
  named configurations, assertions, coverage and waveforms.
- [Tools](docs/flow/tools.md): installing the simulators, linters and
  viewers, how they compare, the language servers for editors, and the versions
  this template was verified with.
- [Development](docs/flow/development.md): conventions, linting, CI and
  updating dependencies.
- [flow/README.md](flow/README.md): how the flow package works, its tests, and
  adding a simulator or viewer.
