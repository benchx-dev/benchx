Feature: UC-03 Compare two revisions across builds
  A contributor compares prepared baseline and contender builds to detect regressions.

  Scenario: Compare two clean revisions and detect a regression
    Given two prepared google-benchmark revision builds with a 2x slowdown on "BM_Quiet/1024"
    When I run revisions comparison across both builds for 4 rounds
    Then the command succeeds with exit code 0
    And the output is a valid comparison document
    And unit "BM_Quiet/1024" has verdict "regressed" and local_only is false

  Scenario: Uncommitted changes mark a revision comparison as local-only
    Given two prepared google-benchmark revision builds with a 2x slowdown on "BM_Quiet/1024"
    And the contender checkout has uncommitted changes
    When I run revisions comparison across both builds for 4 rounds
    Then the command succeeds with exit code 0
    And the output is a valid comparison document
    And the comparison marks local_only as true
