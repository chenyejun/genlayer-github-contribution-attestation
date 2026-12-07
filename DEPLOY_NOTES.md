# Deploy notes — GitHubContributionAttestation

> v2 (2026-12-07): the contract fills `sources_loaded` /
> `sources_failed` in from its own source fetches instead of asking
> the model to report them, so a round with one failing source
> reaches consensus. The checklist below is unchanged; deploy v2.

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

### Merged PR (expect PAID)

Verified against the public GitHub API on 2026-12-07 — a merged PR
never unmerges, so these facts are stable:

- Repo: `python/cpython`
- PR number: `136279`
- Author login: `KentaroJay` (enter it as shown; the contract stores
  it lowercased and compares case-insensitively)
- API endpoint: `https://api.github.com/repos/python/cpython/pulls/136279`
- HTML page: `https://github.com/python/cpython/pull/136279`
- API facts: `"merged": true`, `"merged_at": "2026-12-06T17:03:34Z"`,
  `"user": {"login": "KentaroJay"}`

Confirm the API URL still shows `merged: true` before step 4 — open
it in a browser and check the three fields.

### Closed, unmerged PR (expect NO_PAYOUT, reason "not merged")

Verified against the public GitHub API on 2026-12-07:

- Repo: `python/cpython`
- PR number: `163244`
- Author login: `viftode4`
- API endpoint: `https://api.github.com/repos/python/cpython/pulls/163244`
- HTML page: `https://github.com/python/cpython/pull/163244`
- API facts: state `closed`, `"merged_at": null` (so `merged` is
  `false`)

### Author mismatch (expect NO_PAYOUT, reason "author mismatch")

Reuse the merged PR above (`python/cpython`, PR `136279`) but name
the expected author `hubot` instead of `KentaroJay`.

For every bounty, set the deadline at least a few days out, for
example `2026-12-14T00:00:00Z` (unix `1797206400`), and attach the
reward in whole GEN: 5 GEN is `5000000000000000000` atto GEN.

The GitHub API is unauthenticated-public (60 requests per hour per
IP), so the attestation calls below are cheap. No token is needed.

## Checklist

Run the steps in order, from the sponsor wallet unless stated
otherwise. After each step, check the state with the view noted.

### 1. `create_bounty` — happy path (merged PR)

Call with the merged-PR values above, reward 5 GEN, deadline
`1797206400`, attached value 5 GEN.

- Expected: returns bounty id `1`, `status` `OPEN`, `reward`
  `5000000000000000000`, `locked` `5000000000000000000`.
- Verify with `get_bounty(1)`: `sponsor` is your wallet, `repo` is
  `python/cpython`, `pr_number` is `136279`, `author_login` is
  `kentarojay` (lowercased), `contributor` is the wallet you passed,
  `reward` and `locked` are `5000000000000000000`, `status` is `OPEN`,
  `deadline` is `1797206400`, `merged` is `false`, `merged_at` is `""`,
  `observed_author_login` is `""`, `settle_reason` is `""`.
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

### 3. `request_attestation` — source validation

Call from any wallet on bounty 1 with fewer than 2 sources, e.g.
just the API URL:

- Expected: reverts with
  `[EXPECTED] at least 2 source URLs are required`.
- With 4 sources: reverts with
  `[EXPECTED] at most 3 source URLs`.
- With the API URL twice: reverts with
  `[EXPECTED] source URLs must be distinct`.
- With the HTML page plus another page but no API endpoint: reverts
  with
  `[EXPECTED] sources must include the GitHub API endpoint for this PR`.
- Verify with `get_bounty(1)`: still `OPEN`, nothing changed.

### 4. `request_attestation` — merged PR pays 5 GEN

Call `request_attestation(1, "<API URL>,<HTML URL>")` from any wallet,
with the two merged-PR URLs from the example above. This is the
consensus call, so it takes longer than the other writes.

- Expected: returns `status` `PAID`, `merged` `true`, `merged_at`
  `2026-12-06T17:03:34Z`, `author_login` `kentarojay`, `paid`
  `5000000000000000000`, `reason` `""`.
- Verify with `get_bounty(1)`: `status` is `PAID`, `locked` is `0`,
  `reward` is still `5000000000000000000`, `merged` is `true`,
  `merged_at` is `2026-12-06T17:03:34Z`, `observed_author_login` is
  `kentarojay`, `settle_reason` is `""`, `sources` lists the two URLs,
  `sources_loaded` is `2`, `sources_failed` is `0`, `attested_at` is
  recent.
- Verify with `stats()`: `paid` is `1`, `total_paid` is
  `5000000000000000000`.
- Verify the **contributor wallet balance** increased by 5 GEN.
  (Direct-mode tests cannot check this; Studio is where the transfer
  is real.)
- If the attestation comes back `UNDETERMINED` or keeps failing
  consensus: retry once — consensus rounds occasionally fail on the
  network, and a single retry is the expected path, not a code
  problem. If it keeps failing, check the sources first: the API URL
  must return the PR JSON by plain GET and the HTML page must load.
- Negative check: a second `request_attestation(1, ...)` reverts with
  `[EXPECTED] bounty is not open`.
- Negative check: `cancel_bounty(1)` from the sponsor reverts with
  `[EXPECTED] bounty is not open`.

### 5. `request_attestation` — unmerged PR is NO_PAYOUT

Create bounty 2 for the closed, unmerged PR (`python/cpython`, PR
`163244`, author `viftode4`, reward 5 GEN, deadline `1797206400`),
then call `request_attestation(2, "<API URL>,<HTML URL>")` with that
PR's two URLs.

- Expected: returns `status` `NO_PAYOUT`, `merged` `false`,
  `merged_at` `""`, `author_login` `viftode4`, `paid` `0`, `reason`
  `not merged`.
- Verify with `get_bounty(2)`: `status` is `NO_PAYOUT`,
  `settle_reason` is `not merged`, `locked` is still
  `5000000000000000000` — the funds stay locked until expiry.
- Verify with `stats()`: `no_payout` is `1`, `total_paid` is still
  `5000000000000000000`.
- Negative check: a second `request_attestation(2, ...)` reverts with
  `[EXPECTED] bounty is not open` — a bounty settles exactly once.

### 6. `request_attestation` — author mismatch is NO_PAYOUT

Create bounty 3 for the merged PR (`python/cpython`, PR `136279`)
but with expected author `hubot`, reward 2 GEN, deadline
`1797206400`, then call `request_attestation(3, ...)` with the merged
PR's two URLs.

- Expected: returns `status` `NO_PAYOUT`, `merged` `true`,
  `merged_at` `2026-12-06T17:03:34Z`, `author_login` `kentarojay`,
  `paid` `0`, `reason` `author mismatch`.
- Verify with `get_bounty(3)`: `status` is `NO_PAYOUT`,
  `observed_author_login` is `kentarojay`, `settle_reason` is
  `author mismatch`, `locked` is `2000000000000000000`.

### 7. `request_attestation` — one source failing still settles

Create bounty 4 for the merged PR (reward 2 GEN, deadline
`1797206400`), then call `request_attestation` with three sources:
the API URL, the HTML URL, and a third public URL that does not load
(for the checklist, any `https://` URL that 404s).

- Expected: returns `status` `PAID`, `paid` `2000000000000000000`.
- Verify with `get_bounty(4)`: `sources_loaded` is `2`,
  `sources_failed` is `1`, `sources` lists all three URLs.
- Verify with `stats()`: `paid` is `2`, `total_paid` is
  `7000000000000000000`.

### 8. `cancel_bounty` — refund path

Create bounty 5 (any PR, reward 3 GEN, deadline `1797206400`).
Call `cancel_bounty(5)` from the **sponsor** wallet.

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

### 9. `expire_bounty` — refund after the deadline

Bounty 6 from step 8 is still OPEN. Its deadline is `1797206400`
(2026-12-14T00:00:00Z).

- Negative check, `expire_bounty(6)` before the deadline: reverts
  with `[EXPECTED] bounty has not expired yet`.
- After the deadline has passed, call `expire_bounty(6)` from any
  wallet.
- Expected: returns `status` `EXPIRED`, `refunded` is the locked
  reward.
- Verify with `get_bounty(6)`: `status` is `EXPIRED`, `locked` is
  `0`.
- Verify the **sponsor wallet balance** increased by the refund.
- Negative check, `expire_bounty(6)` again: reverts with
  `[EXPECTED] bounty cannot expire`.
- Negative check, `expire_bounty(1)` (PAID): reverts with
  `[EXPECTED] bounty cannot expire`.
- A NO_PAYOUT bounty expires the same way and refunds the sponsor:
  after bounty 2's deadline passes, `expire_bounty(2)` returns
  `status` `EXPIRED`, `refunded` `5000000000000000000`, and
  `get_bounty(2)` shows `locked` `0`. Before its deadline it reverts
  with `[EXPECTED] bounty has not expired yet`.

### 10. `request_attestation` — after the deadline, expire instead

Create a bounty with a short deadline, wait for the deadline to
pass, then call `request_attestation` on it.

- Expected: reverts with
  `[EXPECTED] bounty deadline has passed; expire it instead`.
- Verify with `get_bounty`: still `OPEN`.
- Then `expire_bounty` on it refunds the sponsor as in step 9.

### 11. Views

- `list_bounties()`: all bounties in creation order, with the
  settlement record on each attested one.
- `stats()`: `bounties` is the total created, `open` counts the
  still-OPEN ones, `paid` counts the PAID ones, `no_payout` counts
  the NO_PAYOUT ones, `total_paid` is the sum of the rewards paid.
- `get_bounty(999)`: reverts with `[EXPECTED] bounty does not exist`.

## After deploy

- Record the deployed address and the explorer link for the submission.
- Keep the sponsor wallet funded with a little extra GEN for the
  attestation calls (consensus rounds cost more gas than plain
  writes).
- If an attestation comes back `UNDETERMINED` or keeps failing
  consensus on Studio, check the sources first: the API URL must
  return the PR JSON by plain GET, the HTML page must load, and the
  PR must still be the one the bounty names. A page that renders only
  in JavaScript, or evidence split across many linked pages, is the
  usual cause. Retry once before concluding anything about the
  contract.
