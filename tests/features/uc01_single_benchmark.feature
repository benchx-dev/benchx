Feature: UC-01 Run a single parametrized benchmark
  A contributor runs a parametrized benchmark in the local environment and inspects its summary table.

  Background:
    Given a clean "pyperf-scale" repo

  Scenario: Run a parametrized pyperf benchmark and inspect stored results
    When I run bx bench on "mod.py"
    Then it exits 0
    And stdout includes "bench_scale [size=10]"
    And stdout includes "bench_scale [size=100]"
    And the local store holds 4 results

  Scenario: Run a benchmark with uncommitted changes
    Given I edit "mod.py"
    When I run bx bench on "mod.py"
    Then it exits 0
    And stdout includes "dirty-subject-tree"
