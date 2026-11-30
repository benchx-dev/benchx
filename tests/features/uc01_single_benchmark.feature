Feature: UC-01 Run a single parametrized benchmark
  A contributor runs a parametrized benchmark in the local environment and inspects its summary table.

  Scenario: Run a parametrized pyperf benchmark and inspect stored results
    Given a clean git repository with a parametrized pyperf benchmark "mod.py"
    When I run bx bench on "mod.py" with pyperf fast flags
    Then the command succeeds with exit code 0
    And the stdout table includes parameter combinations "bench_scale [size=10]" and "bench_scale [size=100]"
    And the local store holds 4 results

  Scenario: Run a benchmark with uncommitted changes
    Given a clean git repository with a parametrized pyperf benchmark "mod.py"
    And I make an uncommitted edit to "mod.py"
    When I run bx bench on "mod.py" with pyperf fast flags
    Then the command succeeds with exit code 0
    And the stdout output includes "dirty-subject-tree"
