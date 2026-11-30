Feature: UC-02 Compare two function variants with interleaved rounds
  A contributor compares two implementations via a benchmark parameter on the same revision and environment.

  Scenario: Measure mode runs the loop in one command and equals read mode
    Given a clean git repository with variant benchmark "mod.py"
    When I run variants measure comparison on "mod.py" with run key "bdd-uc02-measure" for 3 rounds
    Then the command succeeds with exit code 0
    And the output is a valid comparison document
    And the comparison is clean with no failed invariants, sides "'baseline'" and "'variant'", varying "coordinates.workload.parameters.role", workload "bench_truncate", rounds 3, positive regression effect, and local_only false
    And the stderr output includes "varying: role (the only parameter)"
    And the stderr output includes "round 3/3 role='variant'"
    When I compare run "bdd-uc02-measure" under profile variants with baseline "'baseline'" for 3 rounds as json
    Then the command succeeds with exit code 0
    And the JSON document matches the previous comparison document

  Scenario: Read-mode loop compares baseline and variant values
    Given a clean git repository with variant benchmark "mod.py"
    And I run a 3-round interleaved pyperf loop on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-loop"
    When I compare run "bdd-uc02-loop" under profile variants with baseline "'baseline'" for 3 rounds as json
    Then the command succeeds with exit code 0
    And the output is a valid comparison document
    And the comparison is clean with no failed invariants, sides "'baseline'" and "'variant'", varying "coordinates.workload.parameters.role", workload "bench_truncate", rounds 3, positive regression effect, and local_only false
    And the stderr output includes "varying: role (the only parameter)"

  Scenario: Reversing the baseline flips the regression direction in read mode
    Given a clean git repository with variant benchmark "mod.py"
    And I run a 3-round interleaved pyperf loop on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-rev"
    When I compare run "bdd-uc02-rev" under profile variants with baseline "'variant'" for 3 rounds as json
    Then the command succeeds with exit code 0
    And the comparison is clean with no failed invariants, sides "'variant'" and "'baseline'", and negative regression effect

  Scenario: Measure mode takes an explicit baseline parameter value
    Given a clean git repository with variant benchmark "mod.py"
    When I run variants measure comparison on "mod.py" with baseline "'variant'" and run key "bdd-uc02-mrev" for 3 rounds
    Then the command succeeds with exit code 0
    And the comparison is clean with no failed invariants, sides "'variant'" and "'baseline'", and negative regression effect

  Scenario: Unquoted baseline value is refused with the recorded values
    Given a clean git repository with variant benchmark "mod.py"
    And I run a 2-round interleaved pyperf loop on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-unquoted"
    When I compare run "bdd-uc02-unquoted" under profile variants with baseline "baseline" for 2 rounds as json
    Then the command succeeds with exit code 2
    And no comparison document was written to stdout
    And the stderr output includes "'baseline'"
    And the stderr output includes "'variant'"

  Scenario: Measure mode refuses an unknown baseline value before running benchmarks
    Given a clean git repository with variant benchmark "mod.py"
    When I run variants measure comparison on "mod.py" with baseline "variant" and run key "bdd-uc02-bad-base" for 3 rounds
    Then the command succeeds with exit code 2
    And the stderr output includes "baseline 'variant' is not a value of role; use one of: 'baseline', 'variant'"
    And the results directory only contains "bx.log"

  Scenario: A second workload parameter requires --vary and produces one unit per value
    Given a clean git repository with two-parameter variant benchmark "mod.py"
    And I run a 2-round interleaved pyperf loop on "mod.py" by filter for "'baseline'" and "'variant'" under "bdd-uc02-2param"
    When I compare run "bdd-uc02-2param" under profile variants with baseline "'baseline'" for 2 rounds as json
    Then the command succeeds with exit code 2
    And the stderr output includes "several workload parameters (role, size): give --vary NAME"
    When I compare run "bdd-uc02-2param" under profile variants with baseline "'baseline'", vary "role", and 2 min rounds as json
    Then the command succeeds with exit code 0
    And the comparison is clean with no failed invariants and positive regression effects for workload "bench_truncate" with "size" values "10, 100"
    And the stderr output omits "varying:"
    When I compare run "bdd-uc02-2param" under profile variants with baseline "'baseline'", vary "role", and 2 min rounds as text
    Then the command succeeds with exit code 0
    And the stdout output includes "bench_truncate [size=10]"
    And the stdout output includes "bench_truncate [size=100]"

  Scenario: A --vary naming an absent parameter fails the sides invariant
    Given a clean git repository with variant benchmark "mod.py"
    And I run a 2-round interleaved pyperf loop on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-bad-vary"
    When I compare run "bdd-uc02-bad-vary" under profile variants with baseline "'baseline'", vary "size", and 2 min rounds as json
    Then the command succeeds with exit code 0
    And the comparison has empty units and fails invariant "sides" mentioning "no workload parameter size"

  Scenario: Single non-alternating bench call fails the alternating-slots invariant
    Given a clean git repository with variant benchmark "mod.py"
    And I run a single non-alternating bx bench call on "mod.py" with run key "bdd-uc02-single"
    When I compare run "bdd-uc02-single" under profile variants with baseline "'baseline'"
    Then the command succeeds with exit code 0
    And the comparison fails invariant "alternating-slots" mentioning "--round and --slot" and "bx compare TARGET --profile variants"

  Scenario: Writing per-call output directories inside the tree keeps the repository clean
    Given a clean git repository with variant benchmark "mod.py"
    And I run a 3-round interleaved pyperf loop with out directories on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-out"
    When I compare run "bdd-uc02-out" under profile variants with baseline "'baseline'" for 3 rounds as json
    Then the command succeeds with exit code 0
    And per-call output directories "out/call-0" through "out/call-5" exist
    And the comparison has no failed invariants, 1 unit, and local_only false

  Scenario: An uncommitted edit in the tree is compared and marked with dirty caveats
    Given a clean git repository with variant benchmark "mod.py"
    And I make an uncommitted edit to "mod.py"
    And I run a 2-round interleaved pyperf loop on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-dirty"
    When I compare run "bdd-uc02-dirty" under profile variants with baseline "'baseline'" for 2 rounds as json
    Then the command succeeds with exit code 0
    And the comparison has no failed invariants, local_only true, and dirty tree caveats on both sides

  Scenario: Interleaved ASV suite compares one parameter and names units by module
    Given a clean git repository with ASV one-parameter benchmark
    And I run a 3-round interleaved asv loop by case for "'baseline'" and "'variant'" under "bdd-uc02-asv1"
    When I compare run "bdd-uc02-asv1" under profile variants with baseline "'baseline'" for 3 rounds as json
    Then the command succeeds with exit code 0
    And the comparison has no failed invariants, single workload "trunc.time_truncate" with positive effect
    And the stderr output includes "varying: role (the only parameter)"

  Scenario: Interleaved ASV suite with a second parameter splits units by parameter value
    Given a clean git repository with ASV two-parameter benchmark
    And I run a 2-round interleaved asv loop by filter for "'baseline'" and "'variant'" under "bdd-uc02-asv2"
    When I compare run "bdd-uc02-asv2" under profile variants with baseline "'baseline'", vary "role", and 2 min rounds as json
    Then the command succeeds with exit code 0
    And the comparison is clean with no failed invariants and positive regression effects for workload "trunc.time_truncate" with "size" values "10, 100"

  Scenario: Side-by-side tables name each side by its parameter value
    Given a clean git repository with variant benchmark "mod.py"
    And I run a 3-round interleaved pyperf loop on "mod.py" by case for "'baseline'" and "'variant'" under "bdd-uc02-tables"
    When I compare run "bdd-uc02-tables" under profile variants with baseline "'baseline'", min rounds 3, and flags "--tables --all" as text
    Then the command succeeds with exit code 0
    And the stdout output includes "role='baseline' (3 rounds):"
    And the stdout output includes "role='variant' (3 rounds):"
    And the stdout output includes "Before ['baseline']"
    And the stdout output includes "After ['variant']"
    And the stdout output includes "bench_truncate" after "Before"
