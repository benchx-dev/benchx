Feature: UC-02 Compare two function variants with interleaved rounds
  A contributor compares two implementations via a benchmark parameter on the same revision and environment.

  Scenario: Measure mode runs the loop in one command and equals read mode
    Given a clean "pyperf-1p" repo
    When I measure variants with --rounds 3 --min-rounds 3 --json
    Then it exits 0
    And the comparison is clean with sides "'baseline'" vs "'variant'" and positive effect
    And varying is "coordinates.workload.parameters.role" with 3 rounds and local_only false
    And the units are "bench_truncate"
    And stderr includes "varying: role (the only parameter)"
    And stderr includes "round 3/3 role='variant'"
    When I compare variants with --baseline "'baseline'" --min-rounds 3 --json
    Then it exits 0
    And the comparison document matches the previous one

  Scenario Outline: Interleaved single-parameter loop compares baseline and variant
    Given a clean "<suite>" repo
    And a 3-round interleaved "<adapter>" loop by case
    When I compare variants with --baseline "'baseline'" --min-rounds 3 --json
    Then it exits 0
    And the comparison is clean with sides "'baseline'" vs "'variant'" and positive effect
    And varying is "coordinates.workload.parameters.role" with 3 rounds and local_only false
    And the units are "<workload>"
    And stderr includes "varying: role (the only parameter)"

    Examples:
      | suite     | adapter | workload            |
      | pyperf-1p | pyperf  | bench_truncate      |
      | asv-1p    | asv     | trunc.time_truncate |

  Scenario: Reversing the baseline flips the regression direction in read mode
    Given a clean "pyperf-1p" repo
    And a 3-round interleaved "pyperf" loop by case
    When I compare variants with --baseline "'variant'" --min-rounds 3 --json
    Then it exits 0
    And the comparison is clean with sides "'variant'" vs "'baseline'" and negative effect

  Scenario: Measure mode takes an explicit baseline parameter value
    Given a clean "pyperf-1p" repo
    When I measure variants with --rounds 3 --min-rounds 3 --baseline "'variant'" --json
    Then it exits 0
    And the comparison is clean with sides "'variant'" vs "'baseline'" and negative effect

  Scenario: Unquoted baseline value is refused with the recorded values
    Given a clean "pyperf-1p" repo
    And a 2-round interleaved "pyperf" loop by case
    When I compare variants with --baseline baseline --min-rounds 2 --json
    Then it exits 2
    And no comparison document was written to stdout
    And stderr includes "'baseline'"
    And stderr includes "'variant'"

  Scenario: Measure mode refuses an unknown baseline value before running benchmarks
    Given a clean "pyperf-1p" repo
    When I measure variants with --rounds 3 --min-rounds 3 --baseline variant --json
    Then it exits 2
    And no comparison document was written to stdout
    And stderr includes "baseline 'variant' is not a value of role; use one of: 'baseline', 'variant'"
    And the results directory only contains "bx.log"

  Scenario Outline: Second workload parameter requires --vary and produces one unit per value
    Given a clean "<suite>" repo
    And a 2-round interleaved "<adapter>" loop by filter
    When I compare variants with --baseline "'baseline'" --min-rounds 2 --json
    Then it exits 2
    And stderr includes "several workload parameters (role, size): give --vary NAME"
    When I compare variants with --baseline "'baseline'" --vary role --min-rounds 2 --json
    Then it exits 0
    And the comparison is clean with positive effect
    And the units are "<workload>" with "size" values "10, 100"
    And stderr omits "varying:"
    When I compare variants with --baseline "'baseline'" --vary role --min-rounds 2
    Then it exits 0
    And stdout includes "<workload> [size=10]"
    And stdout includes "<workload> [size=100]"

    Examples:
      | suite     | adapter | workload            |
      | pyperf-2p | pyperf  | bench_truncate      |
      | asv-2p    | asv     | trunc.time_truncate |

  Scenario: A --vary naming an absent parameter fails the sides invariant
    Given a clean "pyperf-1p" repo
    And a 2-round interleaved "pyperf" loop by case
    When I compare variants with --baseline "'baseline'" --vary size --min-rounds 2 --json
    Then it exits 0
    And invariant "sides" fails mentioning "no workload parameter size"

  Scenario: Single non-alternating bench call fails the alternating-slots invariant
    Given a clean "pyperf-1p" repo
    And a single non-alternating bx bench call
    When I compare variants with --baseline "'baseline'" --min-rounds 3 --json
    Then it exits 0
    And invariant "alternating-slots" fails mentioning "--round and --slot"
    And invariant "alternating-slots" fails mentioning "bx compare TARGET --profile variants"

  Scenario: Writing per-call output directories inside the tree keeps the repository clean
    Given a clean "pyperf-1p" repo
    And a 3-round interleaved "pyperf" loop by case with per-call out dirs
    When I compare variants with --baseline "'baseline'" --min-rounds 3 --json
    Then it exits 0
    And directories "out/call-0" and "out/call-5" exist
    And the comparison is clean with 1 unit and local_only false

  Scenario: An uncommitted edit in the tree is compared and marked with dirty caveats
    Given a clean "pyperf-1p" repo
    And I edit "mod.py"
    And a 2-round interleaved "pyperf" loop by case
    When I compare variants with --baseline "'baseline'" --min-rounds 2 --json
    Then it exits 0
    And the comparison is clean
    And local_only is true
    And dirty tree caveats appear on both sides

  Scenario: Side-by-side tables name each side by its parameter value
    Given a clean "pyperf-1p" repo
    And a 3-round interleaved "pyperf" loop by case
    When I compare variants with --baseline "'baseline'" --min-rounds 3 --tables --all
    Then it exits 0
    And stdout includes "role='baseline' (3 rounds):"
    And stdout includes "role='variant' (3 rounds):"
    And stdout includes "Before ['baseline']"
    And stdout includes "After ['variant']"
    And stdout includes "bench_truncate" after "Before"
