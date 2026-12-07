# GitHubContributionAttestation

A merged-PR bounty, attested on chain.

## What it does

A sponsor locks a reward in GEN for one merged pull request in a
public GitHub repository. The bounty names the repo (`owner/repo`),
the PR number, the expected PR author login, the contributor wallet to
pay, and a deadline. Anyone can then request an attestation with 2–3
public source URLs — the GitHub public API endpoint for the PR and the
PR's public HTML page as corroboration — and validator consensus reads
those sources and settles the bounty:

- **PAID** — the PR is merged, has a merge timestamp, and its author
  is the expected login. The reward goes to the contributor.
- **NO_PAYOUT** — anything else (not merged, or merged by a different
  author). The observed facts and the reason (`not merged` or
  `author mismatch`) are recorded, and the funds stay locked until the
  bounty expires, when they return to the sponsor.

## Why consensus

Whether a PR counts as merged, and by whom, is exactly what a sponsor
and a contributor disagree about by construction: the sponsor wants a
reason not to pay, the contributor wants the reward for any PR that
looks close. Neither side's word can settle it. The leader and each
validator independently fetch the same sources and extract the same
three facts — `merged`, `merged_at`, `author_login` — and the round
only finalizes when all three match exactly. Settlement is then
deterministic code: the model never outputs a funding decision, and no
model text is ever executed or treated as an instruction.

## State machine

Per bounty:

```
OPEN -> PAID / NO_PAYOUT -> EXPIRED (NO_PAYOUT only, after deadline)
OPEN -> CANCELLED (sponsor only, while OPEN)
OPEN -> EXPIRED (anyone, after deadline)
```

A bounty settles exactly once: a second `request_attestation` reverts.
A PAID bounty can never expire or be cancelled. A NO_PAYOUT bounty
cannot be attested again, but its locked funds do return to the
sponsor once the deadline has passed.

## Money rules

- Amounts are integer GEN only (1 GEN = 10^18 atto GEN). No
  fractional GEN anywhere.
- `create_bounty` is payable and the attached value must equal the
  reward exactly, so the contract never holds unaccounted dust.
- The reward pays exactly once, to the stored contributor address, and
  only from that bounty's own locked funds.
- `cancel_bounty` (sponsor only, while OPEN) and `expire_bounty`
  (anyone, after the deadline, while OPEN or NO_PAYOUT) refund the
  full locked reward to the sponsor in one transfer.

## Methods

Writes (4):

- `create_bounty(repo, pr_number, author_login, contributor, reward_gen, deadline)` — payable; locks the reward.
- `request_attestation(bounty_id, sources)` — consensus round; settles the bounty PAID or NO_PAYOUT.
- `cancel_bounty(bounty_id)` — sponsor only, while OPEN; refunds the sponsor.
- `expire_bounty(bounty_id)` — anyone, after the deadline, while OPEN or NO_PAYOUT; refunds the sponsor.

Views (3):

- `get_bounty(bounty_id)` — one bounty with its settlement record.
- `list_bounties()` — all bounties in creation order.
- `stats()` — `bounties`, `open`, `paid`, `no_payout`, `total_paid`.

## Sources

`sources` is a comma-separated string of 2–3 public `https://` URLs.
The GitHub public API endpoint for the bounty's PR must be among
them — the API is the authoritative source for the merge facts, so a
round can never attest a different PR than the bounty names:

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
in the timeline, so a page-head read sees neither. Any 2xx status
counts as loaded; 429 and 5xx are transient; any other non-2xx or an
empty body fails that source. At least two sources must load, or the
round fails instead of settling on a one-feed reading — one failed
source does not stop a round when two still load.

The GitHub API is unauthenticated-public with a limit of 60 requests
per hour per IP, so checklist calls are cheap. No token is needed, and
none is used.

## Agreement

The round finalizes only when `merged`, `merged_at`, and
`author_login` match exactly between leader and validator. The model
verdict is validated strictly: wrong types, a non-empty `merged_at`
while `merged` is false, or an empty author login are all model
errors. The source counts are not model output at all: the contract
fills `sources_loaded` / `sources_failed` in from its own fetches,
so a model miscount cannot fail a round when the merge facts agree —
with three sources and one failing, the model used to have to infer
the failed count from a missing excerpt, and that miscount kept the
round from reaching consensus on StudioNet. GitHub logins are case-insensitive, so the
expected login and the observed login are both lowercased before
comparison: `KentaroJay` and `kentarojay` are the same author.

## Files

- `contracts/GitHubContributionAttestation.py` — the contract.
- `tests/direct/test_github_contribution_attestation.py` — 33 direct-mode tests.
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
