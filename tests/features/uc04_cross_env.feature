Feature: UC-04 Compare two environments in alternating rounds
  A contributor compares two distinct runtime environments using labeled bench calls and a collector or setup file.

  Scenario Outline: Environments distinguished by collector or setup file
    Given an environments project with "<mode>"
    And 3 alternating "<mode>" rounds for "a" ("1.0") and "b" ("2.0")
    When I compare environments with --label env --baseline a
    Then it exits 0
    And stdout omits "failed invariants"
    And stdout includes "differs:"
    And stdout includes "<diff_path>"
    And stdout includes "bench_a"

    Examples:
      | mode      | diff_path                         |
      | collector | coordinates.environment.system.deps  |
      | setup     | coordinates.environment.system.setup |

  Scenario: Identical environments fail the sides-differ invariant with advice
    Given an environments project with "collector"
    And 1 alternating "collector" round for "a" ("1.0") and "b" ("1.0")
    When I compare environments with --label env --baseline a
    Then it exits 0
    And stdout includes "sides-differ"
    And stdout includes "collector"
    And stdout includes "setup file"

  Scenario: Sides that do not alternate fail the alternating-slots invariant with advice
    Given an environments project with "collector"
    And non-alternating calls for "a" ("1.0") then "b" ("2.0")
    When I compare environments with --label env --baseline a
    Then it exits 0
    And stdout includes "alternating-slots"
    And stdout includes "run both sides once in every round"

  Scenario: A label missing on a call is refused with advice
    Given an environments project with "collector"
    And a single call for "a" ("1.0")
    When I compare environments with --label env_name --baseline a
    Then output includes "provenance.labels.env_name"
    And output includes "--label NAME=VALUE"

  Scenario: Failed collector expectation emits a caveat without failing the comparison
    Given an environments project with "expected-1.0"
    And 3 alternating "collector" rounds for "a" ("1.0") and "b" ("2.0")
    When I compare environments with --label env --baseline a
    Then it exits 0
    And caveats include "contender: collector-mismatch"
    And stdout omits "baseline: collector-mismatch"
    And stdout omits "failed invariants"
    And stdout includes "bench_a"

  Scenario: Tables mode names each environment side by its label
    Given an environments project with "collector"
    And 3 alternating "collector" rounds for "a" ("1.0") and "b" ("2.0")
    When I compare environments with --label env --baseline a --tables
    Then it exits 0
    And stdout includes "env=a"
    And stdout includes "env=b"
    And stdout includes "(3 rounds):" 2 times
    And stdout matches either "Before [a]" or "No benchmark changed"
