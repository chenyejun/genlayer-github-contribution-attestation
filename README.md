# GitHubContributionAttestation

A merged-PR bounty, attested on chain.

## What it does

A sponsor locks a reward in GEN for one merged pull request in a
public GitHub repository. The bounty names the repo (`owner/repo`),
the PR number, the expected PR author login, the contributor wallet to
pay, and a deadline. Anyone can then request an attestation. The
sources are bound to the bounty: the contract itself builds the
GitHub public API endpoint for the PR and the PR's public HTML page
from the stored repo and PR number, in that fixed order — the caller
supplies no URL. Validator consensus reads those bound sources and
settles the bounty:

- **PAID** — the PR is merged, its merge timestamp is at or before
  the deadline, and its author is the expected login. The reward goes
  to the contributor.
- **OBSERVED** — a non-qualifying reading before the deadline (not
  merged yet, or merged by a different author). The observation is
  recorded and the bounty stays **OPEN**, so a PR that merges later
  still pays; an early attestation can never burn the bounty.
- **NO_PAYOUT** — a non-qualifying reading in the 7-day grace window
  after the deadline settles finally. The observed facts and the
  reason (`not merged`, `author mismatch`, or `merged after
  deadline`) are recorded, and the funds stay locked until the bounty
  expires, when they return to the sponsor.

## Why consensus

Whether a PR counts as merged, and by whom, is exactly what a sponsor
and a contributor disagree about by construction: the sponsor wants a
reason not to pay, the contributor wants the reward for any PR that
looks close. Neither side's word can settle it. The leader and each
validator independently fetch the same bound sources and extract the
same three facts — `merged`, `merged_at`, `author_login` — and the
round only finalizes when all three match exactly. Settlement is then
deterministic code: the model never outputs a funding decision, and no
model text is ever executed or treated as an instruction.

## Settlement safety

- **The exact GitHub API endpoint must load.** If it does not — a
  fetch failure, rate limiting (403/429), a 5xx, or any other non-2xx
  or empty body — the round fails closed and nothing settles,
  whatever the HTML page says. The HTML page is corroboration only;
  it can never trigger a payout or a rejection on its own. Because
  the contract builds both URLs itself in a fixed order, the prompt's
  identification of the first source as the API endpoint always
  holds; no caller ordering can contradict it.
- **Early negative readings stay retryable.** Before the deadline a
  non-qualifying attestation only records an observation. Settlement
  becomes final in the 7-day grace window after the deadline, which
  also gives a PR merged just before the deadline time to be attested
  and paid; a merge timestamp after the deadline does not qualify.
- **No cancellation after an observation.** Once the PR's state has
  been observed on chain, the sponsor cannot pull the reward back.
  Cancellation is only possible before the deadline and before any
  observation. The contributor address is fixed at creation.

## State machine

Per bounty:

```
OPEN -> PAID (qualifying merge, up to deadline + 7-day grace)
OPEN -> NO_PAYOUT (final negative reading in the grace window)
OPEN -> CANCELLED (sponsor only, before deadline, no observation)
OPEN / NO_PAYOUT -> EXPIRED (anyone, after deadline + grace)
```

A settled bounty cannot be attested again. A PAID bounty can never
expire or be cancelled. A NO_PAYOUT bounty's locked funds return to
the sponsor once the grace window has passed.

## Money rules

- Amounts are integer GEN only (1 GEN = 10^18 atto GEN). No
  fractional GEN anywhere.
- `create_bounty` is payable and the attached value must equal the
  reward exactly, so the contract never holds unaccounted dust.
- The reward pays exactly once, to the stored contributor address, and
  only from that bounty's own locked funds.
- `cancel_bounty` and `expire_bounty` refund the full locked reward
  to the sponsor in one transfer.

## Methods

Writes (4):

- `create_bounty(repo, pr_number, author_login, contributor, reward_gen, deadline)` — payable; locks the reward.
- `request_attestation(bounty_id)` — consensus round over the bound sources; pays, records an observation, or settles NO_PAYOUT in the grace window.
- `cancel_bounty(bounty_id)` — sponsor only, before the deadline and before any observation; refunds the sponsor.
- `expire_bounty(bounty_id)` — anyone, after deadline + grace, while OPEN or NO_PAYOUT; refunds the sponsor.

Views (3):

- `get_bounty(bounty_id)` — one bounty with its attestation record.
- `list_bounties()` — all bounties in creation order.
- `stats()` — `bounties`, `open`, `paid`, `no_payout`, `total_paid`.

## Sources

The two bound sources, in fixed order, are built by the contract from
the stored repo and PR number:

```
https://api.github.com/repos/{owner}/{repo}/pulls/{n}
https://github.com/{owner}/{repo}/pull/{n}
```

The API JSON carries `merged` (boolean), `merged_at` (ISO timestamp
or `null`), and `user.login` (the PR author). The HTML page
corroborates the merge state. The judge cuts bounded windows around
the `merged` / `merged_at` / `login` keys instead of reading a page
head: the API JSON holds the author login far from the merge
timestamp, and the PR HTML page is large with the merge state buried
in the timeline, so a page-head read sees neither. The merge
timestamp is parsed to unix seconds in deterministic code and must be
at or before the deadline to qualify.

The GitHub API is unauthenticated-public with a limit of 60 requests
per hour per IP, so checklist calls are cheap. No token is needed, and
none is used.

## Agreement

The round finalizes only when `merged`, `merged_at`, and
`author_login` match exactly between leader and validator, and the
leader's complete result verifies — including that the API endpoint
loaded. The model verdict is validated strictly: wrong types, a
non-empty `merged_at` while `merged` is false, a malformed merge
timestamp, or an empty author login are all model errors. The source
counts are not model output at all: the contract fills
`sources_loaded` / `sources_failed` in from its own fetches, so a
model miscount cannot fail a round when the merge facts agree.
GitHub logins are case-insensitive, so the expected login and the
observed login are both lowercased before comparison: `KentaroJay`
and `kentarojay` are the same author.

## Files

- `contracts/GitHubContributionAttestation.py` — the contract.
- `tests/direct/test_github_contribution_attestation.py` — 38 direct-mode tests.
- `examples/pr-merged.json` — a merged-PR API JSON fixture.
- `examples/pr-unmerged.json` — an unmerged-PR API JSON fixture.
- `examples/pr-page.html` — a PR HTML page excerpt showing merged state.
- `DEPLOY_NOTES.md` — the StudioNet deploy checklist.

## Tests

From this directory, with the shared venv:

```
~/workspace/genlayer/fact-check-attestation/.venv/bin/python -m pytest tests/direct/test_github_contribution_attestation.py -q
~/workspace/genlayer/fact-check-attestation/.venv/bin/genvm-lint check contracts/GitHubContributionAttestation.py
```
