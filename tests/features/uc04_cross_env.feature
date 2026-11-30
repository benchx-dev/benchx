Feature: UC-04 Compare two environments in alternating rounds
  A contributor compares two distinct runtime environments using labeled bench calls and a collector or setup file.

  Scenario: Compare two environments distinguished by a context collector
    Given a pyperf project configured with an environment collector on "mod.py"
    And alternating labeled bench calls for "a" ("1.0") and "b" ("2.0") over 3 rounds under "bdd-uc04-collector"
    When I compare environments run "bdd-uc04-collector" with label "env" and baseline "a"
    Then the command succeeds with exit code 0
    And the stdout output reports differing context "coordinates.environment.system.deps" without failed invariants
    And the stdout output includes "bench_a"

  Scenario: Compare two environments distinguished by a setup file per environment
    Given a pyperf project configured without a collector on "mod.py"
    And alternating labeled bench calls with setup files for "a" ("1.0") and "b" ("2.0") over 3 rounds under "bdd-uc04-setup"
    When I compare environments run "bdd-uc04-setup" with label "env" and baseline "a"
    Then the command succeeds with exit code 0
    And the stdout output reports differing context "coordinates.environment.system.setup" without failed invariants

  Scenario: Identical environments fail the sides-differ invariant with advice
    Given a pyperf project configured with an environment collector on "mod.py"
    And alternating labeled bench calls for "a" ("1.0") and "b" ("1.0") over 1 rounds under "bdd-uc04-same"
    When I compare environments run "bdd-uc04-same" with label "env" and baseline "a"
    Then the command succeeds with exit code 0
    And the stdout output includes "sides-differ"
    And the stdout output includes "collector"
    And the stdout output includes "setup file"

  Scenario: Sides that do not alternate fail the alternating-slots invariant with advice
    Given a pyperf project configured with an environment collector on "mod.py"
    And non-alternating labeled bench calls for "a" ("1.0") then "b" ("2.0") under "bdd-uc04-nonalternating"
    When I compare environments run "bdd-uc04-nonalternating" with label "env" and baseline "a"
    Then the command succeeds with exit code 0
    And the stdout output includes "alternating-slots"
    And the stdout output includes "run both sides once in every round"

  Scenario: A label missing on a call is refused with advice
    Given a pyperf project configured with an environment collector on "mod.py"
    And a single labeled bench call for "a" ("1.0") under "bdd-uc04-missing-label"
    When I compare environments run "bdd-uc04-missing-label" with label "env_name" and baseline "a"
    Then the combined output includes "provenance.labels.env_name"
    And the combined output includes "--label NAME=VALUE"

  Scenario: Failed collector expectation emits a caveat without failing the comparison
    Given a pyperf project configured with an expected dep "1.0" on "mod.py"
    And alternating labeled bench calls for "a" ("1.0") and "b" ("2.0") over 3 rounds under "bdd-uc04-warn"
    When I compare environments run "bdd-uc04-warn" with label "env" and baseline "a"
    Then the command succeeds with exit code 0
    And the stdout output has caveat "contender: collector-mismatch" and not "baseline: collector-mismatch"
    And the stdout output omits "failed invariants"
    And the stdout output includes "bench_a"

  Scenario: Tables mode names each environment side by its label
    Given a pyperf project configured with an environment collector on "mod.py"
    And alternating labeled bench calls for "a" ("1.0") and "b" ("2.0") over 3 rounds under "bdd-uc04-tables"
    When I compare environments run "bdd-uc04-tables" with label "env", baseline "a", and flags "--tables"
    Then the command succeeds with exit code 0
    And the stdout output includes "env=a"
    And the stdout output includes "env=b"
    And the stdout output includes "(3 rounds):" 2 times
    And the stdout output matches either "Before [a]" or "No benchmark changed"
