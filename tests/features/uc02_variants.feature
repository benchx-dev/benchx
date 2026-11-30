Feature: UC-02 Compare two function variants with interleaved rounds
  A contributor compares two implementations via a benchmark parameter on the same revision and environment.

  Scenario: Compare two function variants in measure mode
    Given a clean git repository with variant benchmark "mod.py"
    When I run variants measure comparison on "mod.py" for 3 rounds
    Then the command succeeds with exit code 0
    And the output is a valid comparison document
    And the comparison is clean with no failed invariants and positive regression effect

  Scenario: Single non-alternating bench call fails the alternating-slots invariant
    Given a clean git repository with variant benchmark "mod.py"
    And I run a single non-alternating bx bench call on "mod.py" with run key "bdd-uc02-single"
    When I compare run "bdd-uc02-single" under profile variants with baseline "'baseline'"
    Then the command succeeds with exit code 0
    And the comparison fails invariant "alternating-slots" mentioning "--round and --slot"
