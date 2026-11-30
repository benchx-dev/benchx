Feature: UC-03 Compare two revisions across builds
  A contributor compares prepared baseline and contender builds to detect regressions.

  Background:
    Given two prepared google-benchmark revision builds with a 2x slowdown on "BM_Quiet/1024"

  Scenario: Compare two clean revisions and detect a regression
    When I compare revisions for 4 rounds
    Then it exits 0
    And the comparison is clean
    And unit "BM_Quiet/1024" has verdict "regressed"
    And local_only is false

  Scenario: Uncommitted changes mark a revision comparison as local-only
    Given the contender checkout has uncommitted changes
    When I compare revisions for 4 rounds
    Then it exits 0
    And the comparison is clean
    And local_only is true
