# Deploy notes — GitHubContributionAttestation

> **Version note (settlement-safety revision).** This version binds
> the sources to the bounty: `request_attestation` takes no URL from
> the caller, and the contract builds the exact GitHub API endpoint
> and the PR HTML page itself, in that fixed order, so the prompt's
> identification of the first source as the API endpoint always
> holds. The API endpoint must load successfully or the round fails
> closed — the HTML page alone can never settle anything. An early
> negative reading before the deadline only records an observation
> and stays retryable, so a PR that merges later still pays;
> settlement becomes final in the 7-day grace window after the
> deadline, and a merge timestamp after the deadline does not
> qualify. The sponsor can no longer cancel after an attestation
> observation or after the deadline, and expiry opens after the
> grace window. (v2, 2026-12-07, had the contract fill
> `sources_loaded` / `sources_failed` in from its own fetches instead
> of asking the model; that is kept.) Deploy this version fresh and
> run the checklist below; the direct tests cover the sequences a
> live PR cannot stage on demand (an unmerged PR merging between two
> attestations of the same bounty, the API failing while the HTML
> page loads).

## Constructor

The constructor takes **no arguments**. Deploy with the constructor
fields empty. The first bounty created will be id 1.

Target network: **StudioNet** (GenLayer testnet), via
https://studio.genlayer.com/contracts. Use testnet GEN only.

## Example bounties for the checklist

Use small bounties so every step is cheap to verify. Amounts are
integer GEN (1 GEN = 10^18 atto GEN). The contributor address below
is a placeholder: use a wallet you control so you can verify the
payout landing.

For every bounty, set the deadline about a week out — for example,
deploying on 2026-12-15, use `2026-12-22T00:00:00Z` (unix
`1797897600`) — and attach the reward in whole GEN: 5 GEN is
`5000000000000000000` atto GEN. The merged PR below merged on
2026-12-06, before any such deadline, so it qualifies.

### Merged PR (expect PAID)

Verified against the public GitHub API on 2026-12-07 — a merged PR
never unmerges, so these facts are stable:

- Repo: `python/cpython`
- PR number: `136279`
- Author login: `KentaroJay` (enter it as shown; the contract stores
  it lowercased and compares case-insensitively)
- Bound sources the contract builds:
  `https://api.github.com/repos/python/cpython/pulls/136279` first,
  `https://github.com/python/cpython/pull/136279` second
- API facts: `"merged": true`, `"merged_at": "2026-12-06T17:03:34Z"`,
  `"user": {"login": "KentaroJay"}`

Confirm the API URL still shows `merged: true` before step 3 — open
it in a browser and check the three fields.

### Closed, unmerged PR (expect an observation, still OPEN)

Verified against the public GitHub API on 2026-12-07:

- Repo: `python/cpython`
- PR number: `163244`
- Author login: `viftode4`
- API facts: state `closed`, `"merged_at": null` (so `merged` is
  `false`)

### Author mismatch (expect an observation, still OPEN)

Reuse the merged PR above (`python/cpython`, PR `136279`) but name
the expected author `hubot` instead of `KentaroJay`.

### Nonexistent PR (expect the round to fail closed)

Repo `python/cpython`, PR number `999999999`, any author login. The
bound API endpoint answers 404, so attestation must fail without
settling anything.

The GitHub API is unauthenticated-public (60 requests per hour per
IP), so the attestation calls below are cheap. No token is needed.

## Checklist

Run the steps in order, from the sponsor wallet unless stated
otherwise. After each step, check the state with the view noted.

### 1. `create_bounty` — happy path (merged PR)

Call with the merged-PR values above, reward 5 GEN, your deadline,
attached value 5 GEN.

- Expected: returns bounty id `1`, `status` `OPEN`, `reward`
  `5000000000000000000`, `locked` `5000000000000000000`.
- Verify with `get_bounty(1)`: `sponsor` is your wallet, `repo` is
  `python/cpython`, `pr_number` is `136279`, `author_login` is
  `kentarojay` (lowercased), `contributor` is the wallet you passed,
  `reward` and `locked` are `5000000000000000000`, `status` is
  `OPEN`, `merged` is `false`, `merged_at` is `""`,
  `observed_author_login` is `""`, `settle_reason` is `""`,
  `attempts` is `0`, `has_observation` is `false`.
- Verify with `list_bounties()`: one bounty, id `1`.
- Verify with `stats()`: `bounties` is `1`, `open` is `1`, `paid` is
  `0`, `no_payout` is `0`, `total_paid` is `0`.

### 2. `create_bounty` — rejection cases (optional, costs gas each)

- Attached 4 GEN for a 5 GEN reward: reverts with
  `[EXPECTED] attached value must equal the reward exactly`.
- Reward 0 GEN: reverts with
  `[EXPECTED] reward must be greater than zero`.
- Repo `python` (no slash): reverts with
  `[EXPECTED] repo must look like owner/repo`.
- Repo `Python/cpython` (uppercase): reverts with
  `[EXPECTED] repo must use only lowercase letters, digits, '.', '-' and '_'`.
- Author login `-octocat` (leading hyphen): reverts with
  `[EXPECTED] author login must not start or end with '-'`.
- Author login 40 characters: reverts with
  `[EXPECTED] author login must be 39 characters or fewer`.
- PR number 0: reverts with
  `[EXPECTED] PR number must be greater than zero`.
- Deadline in the past: reverts with
  `[EXPECTED] deadline must be in the future`.
- Contributor the zero address: reverts with
  `[EXPECTED] contributor must not be the zero address`.

### 3. `request_attestation` — merged PR pays 5 GEN

Call `request_attestation(1)` from any wallet. Note the call takes no
source argument — the sources are bound to the bounty. This is the
consensus call, so it takes longer than the other writes.

- Expected: returns `status` `PAID`, `outcome` `PAID`, `merged`
  `true`, `merged_at` `2026-12-06T17:03:34Z`, `author_login`
  `kentarojay`, `paid` `5000000000000000000`, `reason` `""`,
  `attempts` `1`.
- Verify with `get_bounty(1)`: `status` is `PAID`, `locked` is `0`,
  `reward` is still `5000000000000000000`, `merged` is `true`,
  `merged_at` is `2026-12-06T17:03:34Z`, `observed_author_login` is
  `kentarojay`, `settle_reason` is `""`, `sources_loaded` is `2`,
  `sources_failed` is `0`, `attested_at` is recent, and `sources` is
  exactly
  `["https://api.github.com/repos/python/cpython/pulls/136279", "https://github.com/python/cpython/pull/136279"]`
  — the API endpoint first, built by the contract. No caller-supplied
  or reordered source can appear there.
- Verify with `stats()`: `paid` is `1`, `total_paid` is
  `5000000000000000000`.
- Verify the **contributor wallet balance** increased by 5 GEN.
  (Direct-mode tests cannot check this; Studio is where the transfer
  is real.)
- If the attestation comes back `UNDETERMINED` or keeps failing
  consensus: retry once — consensus rounds occasionally fail on the
  network, and a single retry is the expected path, not a code
  problem. The bounty stays OPEN between retries.
- Negative check: a second `request_attestation(1)` reverts with
  `[EXPECTED] bounty is not open`.
- Negative check: `cancel_bounty(1)` from the sponsor reverts with
  `[EXPECTED] bounty is not open`.
- Negative check: `request_attestation(999)` reverts with
  `[EXPECTED] bounty does not exist`.

### 4. Early negative reading is an observation, not a settlement

Create bounty 2 for the closed, unmerged PR (`python/cpython`, PR
`163244`, author `viftode4`, reward 5 GEN, same deadline), then call
`request_attestation(2)` from any wallet — well before the deadline.

- Expected: returns `outcome` `OBSERVED`, `status` `OPEN`, `merged`
  `false`, `merged_at` `""`, `author_login` `viftode4`, `paid` `0`,
  `reason` `not merged`, `attempts` `1`. The bounty is **not**
  settled: had this PR merged later, a fresh attestation would still
  pay.
- Verify with `get_bounty(2)`: `status` is `OPEN`, `locked` is still
  `5000000000000000000`, `has_observation` is `true`, `attested_at`
  is `0`, `settle_reason` is `not merged`.
- Verify with `stats()`: `no_payout` is still `0`.
- Attest again: still `OBSERVED` / `OPEN`, now `attempts` `2`.
- Negative check: `cancel_bounty(2)` from the sponsor reverts with
  `[EXPECTED] bounty cannot be cancelled after an attestation observation`
  — the sponsor cannot pull the reward back once the PR's state has
  been observed.

### 5. Author mismatch is an observation too

Create bounty 3 for the merged PR (`python/cpython`, PR `136279`)
but with expected author `hubot`, reward 2 GEN, same deadline, then
call `request_attestation(3)`.

- Expected: returns `outcome` `OBSERVED`, `status` `OPEN`, `merged`
  `true`, `merged_at` `2026-12-06T17:03:34Z`, `author_login`
  `kentarojay`, `paid` `0`, `reason` `author mismatch`.
- Verify with `get_bounty(3)`: `status` is `OPEN`,
  `observed_author_login` is `kentarojay`, `locked` is
  `2000000000000000000`.

### 6. API endpoint must load — nonexistent PR fails closed

Create bounty 4 for the nonexistent PR (`python/cpython`, PR
`999999999`, author `octocat`, reward 2 GEN, same deadline), then
call `request_attestation(4)`.

- Expected: the call reverts with
  `[EXTERNAL] GitHub API endpoint did not load` and nothing settles.
- Verify with `get_bounty(4)`: still `OPEN`, `attempts` is `0`,
  `locked` is `2000000000000000000`. No source the caller could
  offer changes this: the exact API endpoint for the bounty's PR
  must load, and the HTML page alone never settles anything.

### 7. `cancel_bounty` — refund path

Create bounty 5 (any PR, reward 3 GEN, same deadline). Call
`cancel_bounty(5)` from the **sponsor** wallet — before the deadline
and with no attestation observation, so it succeeds.

- Expected: returns `status` `CANCELLED`, `refunded`
  `3000000000000000000`.
- Verify with `get_bounty(5)`: `status` is `CANCELLED`, `locked` is
  `0`, `reward` is still `3000000000000000000`.
- Verify the **sponsor wallet balance** increased by 3 GEN.
- Negative check, cancel from any other wallet (create bounty 6
  first and cancel from a non-sponsor): reverts with
  `[EXPECTED] only the sponsor can cancel a bounty`.
- Negative check, cancel bounty 5 again: reverts with
  `[EXPECTED] bounty is not open`.
- Negative check, cancel unknown bounty id `999`: reverts with
  `[EXPECTED] bounty does not exist`.

### 8. `expire_bounty` — shut until deadline + grace

Bounty 6 from step 7 is still OPEN, with the same deadline.

- Negative check, `expire_bounty(6)` now: reverts with
  `[EXPECTED] bounty has not expired yet`. Expiry stays shut through
  the deadline and its 7-day grace window, so the settlement
  opportunity cannot be cut off.
- Negative check, `expire_bounty(1)` (PAID): reverts with
  `[EXPECTED] bounty cannot expire`.
- After the deadline + 7 days have passed, `expire_bounty(6)` from
  any wallet returns `status` `EXPIRED` and refunds the locked reward
  to the sponsor; bounties 2 and 3 can likewise be attested one last
  time in the grace window (settling `NO_PAYOUT`) or expired after
  it. This part cannot be waited out during the checklist session;
  it is covered by the direct tests named below.

### 9. Views

- `list_bounties()`: six bounties, ids `[1, 2, 3, 4, 5, 6]`, in
  creation order, with statuses `PAID`, `OPEN`, `OPEN`, `OPEN`,
  `CANCELLED`, `OPEN`.
- `stats()`: `bounties` is `6`, `open` is `4`, `paid` is `1`,
  `no_payout` is `0`, `total_paid` is `5000000000000000000`.
- `get_bounty(999)`: reverts with `[EXPECTED] bounty does not exist`.

## Covered by direct tests instead

A live PR cannot be staged to order, so two demonstrations live in
`tests/direct/test_github_contribution_attestation.py`:

- The same bounty attested while unmerged (observation, still OPEN)
  pays in full after the PR merges
  (`test_early_negative_observation_then_later_payout`), and a
  negative reading in the grace window settles `NO_PAYOUT` while a
  merge after the deadline does not pay
  (`test_negative_in_grace_window_settles_no_payout`,
  `test_merged_after_deadline_does_not_pay`).
- The API endpoint failing (503, 403 rate limit, or 404) while the
  HTML page loads settles nothing
  (`test_no_settlement_when_api_fails_despite_html_loading`).

## After deploy

- Record the deployed address and the explorer link for the submission.
- Keep the sponsor wallet funded with a little extra GEN for the
  attestation calls (consensus rounds cost more gas than plain
  writes).
- If an attestation comes back `UNDETERMINED` or keeps failing
  consensus on Studio, check the bound API endpoint first: it must
  return the PR JSON by plain GET. Retry once before concluding
  anything about the contract; the bounty stays OPEN between
  attempts.
