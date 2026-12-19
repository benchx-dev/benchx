# 0.4.0 (unreleased)

New features:
- The pyperf, ASV and pytest-benchmark adapters can wait after each call for
  JAX results, a CuPy stream, a Torch CUDA device or a custom completion condition.
  See [Timing asynchronous work](docs/benchx.md#timing-asynchronous-work).
- `bx bench PATH --adapter pytest-benchmark` runs tests written for pytest-benchmark,
  collected by pytest and timed by pyperf, including `benchmark.pedantic` with `setup`/`teardown`;
  PATH may be a node id, as for pytest. The project's pytest configuration is not read; its
  conftest.py files are (#88).
- `bx compare TARGET --profile variants --adapter pytest-benchmark --suite PATH`
  can run and compare two values of a parametrized test or fixture.

Bug fixes:
- `bx bench PATH --adapter asv` with PATH the top of a git checkout takes that checkout as
  the tree, not the directory above it (#88).

Changes which may require action from users:
- New Python benchmark results record the clock and synchronization strategy.
  Default history distinguishes strategies, meters and reported resources.
  The three run profiles now warn about different meters and resources and
  reject comparisons between per-call and per-batch waits.
- The pyperf, asv and pytest-benchmark adapters time calls with one loop (`benchx_params.timed_loop`); the pyperf
  adapter hands it to `bench_time_func` instead of using `bench_func`. The asv adapter no longer
  unpacks the arguments at every call, so a very fast benchmark reads a few ns lower without params
  and about 15 ns higher with them (a call through `functools.partial`).
- The garbage collector is off while calls are timed in the pyperf, asv and pytest-benchmark adapters. `adapter.precision.gc` in
  `benchx.conf.json` (`"disabled"`, the default, or `"enabled"`) sets it; there is no flag. The work
  order's precision has a new optional `gc`, which Google Benchmark refuses. pyperf-adapter results
  made before recorded `gc: enabled`, so they do not compare with new ones unless the config says
  `"enabled"`.

# 0.3.0 (12/07/2026)

This release makes `bx compare` more reliable, and makes the examples executable.

Changes which may require action from users:
- `bx compare --run` is renamed to `--run-key`, matching `bx bench` (#175);
- `pyperf` is now a required dependency (#163);
- `bx compare` defaults to 6 rounds and needs at least 4 for a verdict (was 3) (#149);
- the significance threshold now comes from the t distribution, so comparisons with few
  rounds raise far fewer false alarms (comparison method v2) (#150).

Other improvements:
- `bx compare` counterbalances the order of the sides, and accepts AB/BA runs (#148);
- `bx compare` warns when both sides import the same build (#189);
- `--exclude REGEX` leaves cases out of `bx bench` and `bx compare` (#194);
- `bx view` charts render offline, with a vendored uPlot (#155, #162);
- user-facing errors share one hierarchy and are reported consistently (#169, #170);
- the examples in the documentation are executed in CI, so their output is real
  (#147, #164);
- multiple documentation fixes and CI hardening.

The following users contributed to this release (listed alphabetically):

Evgeni Burovski,
Marco Edward Gorelli,
Rok Mihevc

# 0.2.0 (11/24/2026)

This release adds multiple improvements to `benchx`:

- `pyarrow` is an now optional dependency;
- `bx view` builts a static web view for computed benchmark results;
- internal workings of comparators have been rationalized and made more extensible;
- multiple fixes for benchx internals and reporting, to improve user experience.

The following users contributed to this release (listed alphabetically):

Maanas Arora,
Evgeni Burovski,
Raúl Cumplido,
Ralf Gommers,
Marco Edward Gorelli,
Rok Mihevc


# 0.1.0 (11/06/2026)

Initial release of `benchx`: most major features are implemented, and the project is
ready for user testing. Please give it a spin on your benchmarking needs and let us
know what is suboptimal or missing!

The following users contributed to this release (listed alphabetically):

Maanas Arora,
Evgeni Burovski,
Raúl Cumplido,
Ralf Gommers,
Marco Edward Gorelli,
Rok Mihevc

