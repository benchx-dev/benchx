Feature: UC-04 Compare two environments in alternating rounds
  A contributor compares two distinct runtime environments using labeled bench calls and a collector.

  Scenario: Compare two environments distinguished by a context collector
    Given a pyperf project configured with an environment collector on "mod.py"
    And alternating labeled bench calls for "v1" ("1.0") and "v2" ("2.0") over 3 rounds under "bdd-uc04"
    When I compare environments run "bdd-uc04" with label "env" and baseline "v1"
    Then the command succeeds with exit code 0
    And the stdout output reports differing context "coordinates.environment.system.deps" without failed invariants

  Scenario: Identical environments fail the sides-differ invariant
    Given a pyperf project configured with an environment collector on "mod.py"
    And alternating labeled bench calls for "v1" ("1.0") and "v2" ("1.0") over 1 round under "bdd-uc04-same"
    When I compare environments run "bdd-uc04-same" with label "env" and baseline "v1"
    Then the command succeeds with exit code 0
    And the stdout output includes "sides-differ"
