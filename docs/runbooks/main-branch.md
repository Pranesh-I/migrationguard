# Merging to main

Use a pull request for every change to `main` after the initial repository bootstrap. Require the current PR commit to pass `backend`, `integration`, `frontend`, and `images`. Resolve every discussion and squash merge. Keep required reviews at zero for a solo repository and require one approval when a second reviewer is available.

On an eligible GitHub plan, enforce these steps with a ruleset targeting `main`. Block force pushes and branch deletion. Limit bypass to the repository owner for recovery and record the reason and follow-up on the related PR. Use CODEOWNERS when actual owners are assigned.

If the private repository's plan does not support enforcement, the repository owner checks the PR manually before merging:

1. Confirm the PR targets `main` and identifies the current head commit.
2. Confirm all four named GitHub Actions checks passed for that commit.
3. Resolve open discussions and obtain the required approval if there is a second reviewer.
4. Verify the changed files and choose **Squash and merge**.

Keep the repository private when applying the fallback. Recheck ruleset eligibility when the plan or organization changes.

GitHub returned HTTP 403 with a plan restriction for this private repository on December 4, 2026. The checklist is the current merge gate. GitHub can enforce the squash merge method on this repository, and the owner verifies the four checks and discussions before merging.
