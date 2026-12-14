# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

"""GitHubContributionAttestation — a merged-PR bounty, attested on chain.

A sponsor locks a reward in GEN for one merged pull request in a
public GitHub repository. The bounty names the repo ("owner/repo"), the
PR number, the expected PR author login, the contributor wallet to pay,
and a deadline. Anyone can then request an attestation. The sources
are bound to the bounty: the contract itself builds the GitHub public
API endpoint for the PR and the PR's public HTML page from the stored
repo and PR number, in that fixed order, and the caller supplies no
URL. Validator consensus reads those bound sources and settles the
bounty.

Why consensus: whether a PR counts as merged, and by whom, is exactly
what a sponsor and a contributor disagree about by construction — the
sponsor wants a reason not to pay, the contributor wants the reward
for any PR that looks close. Neither side's word can settle it. The
leader and each validator independently fetch the same bound sources
and extract the same three facts — merged, merged_at, author_login —
and the round only finalizes when all three match exactly. Settlement
is then deterministic code: the reward pays out only when the PR is
merged by the deadline, has a merge timestamp, and its author is the
expected login.

Settlement safety:

- The exact GitHub API endpoint for the bounty's PR must load
  successfully, or the round fails closed and nothing settles — the
  HTML page alone, or any other page, can never trigger a payout or a
  rejection. The HTML page is corroboration only. Because the
  contract builds both URLs itself in a fixed order, the prompt's
  identification of the first source as the API endpoint always
  holds; no caller ordering can contradict it.
- An early negative reading cannot burn the bounty. Before the
  deadline, a non-qualifying attestation only records an observation
  and the bounty stays OPEN, so a PR that merges later still pays.
  Settlement becomes final only in the 7-day grace window after the
  deadline, and a merge timestamp after the deadline does not
  qualify.
- Once an attestation observation exists, the sponsor cannot cancel
  the bounty out from under the contributor; cancellation is only
  possible before the deadline and before any observation.

State machine, per bounty:

    OPEN -> PAID (qualifying merge, any time up to deadline + grace)
    OPEN -> NO_PAYOUT (final negative reading in the grace window)
    OPEN -> CANCELLED (sponsor only, before deadline, no observation)
    OPEN / NO_PAYOUT -> EXPIRED (anyone, after deadline + grace)

Money rules: amounts are integer GEN only (1 GEN = 10^18 atto GEN).
create_bounty is payable and the attached value must equal the reward
exactly, so the contract never holds unaccounted dust. The reward pays
exactly once, to the stored contributor address fixed at creation, and
only from that bounty's own locked funds. cancel_bounty and
expire_bounty refund the full locked reward to the sponsor in one
transfer.

Sources: the GitHub public API is unauthenticated-public (60 requests
per hour per IP), so checklist calls are cheap. The API endpoint is
authoritative for the three facts; the HTML page corroborates the
merge state.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from genlayer import *


# Error prefixes. Failures are raised as gl.vm.UserError with one of
# these so the leader and the validators can tell deterministic failures
# apart from transient ones: [EXPECTED] and [EXTERNAL] must match
# exactly, [TRANSIENT] only has to be transient on both sides, and
# [LLM_ERROR] never agrees, so a bad model answer rotates the leader
# instead of locking bad state in.
ERR_EXPECTED = "[EXPECTED]"
ERR_EXTERNAL = "[EXTERNAL]"
ERR_TRANSIENT = "[TRANSIENT]"
ERR_LLM = "[LLM_ERROR]"

ONE_GEN = u256(10**18)

# Bounds on the text the model reads. The API JSON is small but the PR
# HTML page is large, so the judge cuts bounded windows around the
# merge-state keys instead of reading a page head that never reaches
# the merge record.
MAX_PAGE_CHARS = 6000
EXTRACT_WINDOW_CHARS = 1200
EXTRACT_LEAD_CHARS = 200
MAX_EXCERPT_CHARS = 4000

# GitHub username rules: 1-39 characters, alphanumerics and hyphens,
# never a leading or trailing hyphen. Logins are case-insensitive on
# GitHub, so the contract stores and compares them lowercased.
MAX_LOGIN_CHARS = 39
MAX_REPO_CHARS = 200

# After the deadline, attestation stays open for this long so a PR
# merged just before the deadline can still be attested and paid;
# only then does a negative reading become final and expiry open.
SETTLEMENT_GRACE_SECONDS = 7 * 24 * 60 * 60

BOUNTY_OPEN = "OPEN"
BOUNTY_PAID = "PAID"
BOUNTY_NO_PAYOUT = "NO_PAYOUT"
BOUNTY_CANCELLED = "CANCELLED"
BOUNTY_EXPIRED = "EXPIRED"

REASON_NOT_MERGED = "not merged"
REASON_AUTHOR_MISMATCH = "author mismatch"
REASON_MERGED_AFTER_DEADLINE = "merged after deadline"


@allow_storage
@dataclass
class Bounty:
    """One merged-PR bounty: who sponsors it, what it pays, and how
    it settled."""

    bounty_id: u256
    sponsor: Address
    repo: str
    pr_number: u256
    # Expected PR author login, stored lowercased (GitHub logins are
    # case-insensitive).
    author_login: str
    contributor: Address
    # Original reward in atto GEN; never changes, so the record stays
    # auditable after settlement.
    reward: u256
    # GEN still locked in this bounty: the reward at creation, 0 after
    # the bounty pays out or refunds.
    locked: u256
    status: str
    # Unix seconds.
    deadline: u256
    created_at: u256
    # Settlement time; 0 while the bounty is open or only observed.
    attested_at: u256
    # Latest agreed merge facts, from the most recent observation or
    # the settling round; 0 / "" until the bounty is attested.
    observed_merged: u256
    observed_merged_at: str
    observed_author_login: str
    # Latest non-qualifying reason ("not merged", "author mismatch",
    # or "merged after deadline"); "" when paid or never attested.
    settle_reason: str
    # The bound sources the latest round checked, joined with "\n":
    # the GitHub API endpoint first, the PR HTML page second.
    sources: str
    verified_by: Address
    sources_loaded: u256
    sources_failed: u256
    # Attestation observations recorded so far. A bounty with an
    # observation can no longer be cancelled by the sponsor.
    attempts: u256
    has_observation: u256
    last_attempt_at: u256


def _fail(prefix: str, detail: str) -> None:
    raise gl.vm.UserError(prefix + " " + detail)


def _now_seconds() -> u256:
    """Current transaction time as unix seconds.

    The GenVM wires the standard library clock to the transaction datetime,
    so every validator observes the same value.
    """
    return u256(int(datetime.now(timezone.utc).timestamp()))


def _as_u256(value, label: str) -> u256:
    """Coerce one numeric argument to u256.

    Studio's write form serializes numbers as JSON strings, and the
    pinned py-genlayer's u256() is a pass-through (typing.NewType), so
    it does not convert them: u256("2000000000000000000") is still the
    string, and the first arithmetic on it crashes with
    TypeError: unsupported operand type(s) for +: 'int' and 'str'. int()
    normalizes both forms (a no-op on values that are already ints). A
    string that is not a whole number raises a clean [EXPECTED] revert
    here instead of letting a bare ValueError escape the contract.
    """
    try:
        return u256(int(value))
    except (TypeError, ValueError):
        raise gl.vm.UserError("[EXPECTED] " + label + " must be a whole number")


def _as_address(value, label: str) -> Address:
    """Coerce one address argument to a real Address object.

    Same class of problem as _as_u256: Studio's write form does not
    send an Address-typed argument through the native calldata address
    encoding, so the hex string typed into the form arrives in the
    method as a plain int, not an Address. The zero-address check does
    not catch that (an int never equals an Address), and the first
    storage write of the value then crashes in AddrDesc.set with
    AttributeError: 'int' object has no attribute 'as_bytes'.

    An int is read as the standard big-endian hex-to-int value (the
    same number Python's int("0x...", 16) and JS BigInt produce), so
    int.to_bytes(20, "big") restores the address bytes. Note the SDK's
    Address.as_int is little-endian and is NOT used here: it is an
    internal quirk, while every wire convention (hex strings, the ABI
    codec, EVM uint160) is big-endian.

    A value that is not an address at all (wrong length, negative int,
    int past 2**160, garbage string) fails here as a clean [EXPECTED]
    revert instead of a bare exception escaping the contract. bool is
    rejected explicitly: it is an int subclass, and True/False must
    never silently become addresses 1 and 0.
    """
    if isinstance(value, Address):
        return value
    if isinstance(value, bool):
        raise gl.vm.UserError("[EXPECTED] " + label + " is not a valid address")
    if isinstance(value, int):
        if value < 0 or value >= (1 << (Address.SIZE * 8)):
            raise gl.vm.UserError("[EXPECTED] " + label + " is not a valid address")
        return Address(value.to_bytes(Address.SIZE, "big"))
    try:
        return Address(value)
    except Exception:
        raise gl.vm.UserError("[EXPECTED] " + label + " is not a valid address")


def _clean_repo(repo: str) -> str:
    """Validate a repo name: "owner/repo", two non-empty parts, only
    lowercase-safe characters, no spaces.

    Both parts must start and end with a letter or digit; the middle
    may also hold ".", "-" and "_". Uppercase is rejected: repo names
    are lowercase-safe on GitHub, and a mixed-case name would build a
    different API URL than the one the bounty means.
    """
    text = str(repo).strip()
    if len(text) == 0:
        _fail(ERR_EXPECTED, "repo must not be empty")
    if len(text) > MAX_REPO_CHARS:
        _fail(ERR_EXPECTED, "repo must be " + str(MAX_REPO_CHARS) + " characters or fewer")
    parts = text.split("/")
    if len(parts) != 2:
        _fail(ERR_EXPECTED, "repo must look like owner/repo")
    for part in parts:
        if len(part) == 0:
            _fail(ERR_EXPECTED, "repo owner and name must both be non-empty")
        for ch in part:
            if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "._-"):
                _fail(ERR_EXPECTED, "repo must use only lowercase letters, digits, '.', '-' and '_'")
        first = part[0]
        last = part[len(part) - 1]
        if not (("a" <= first <= "z") or ("0" <= first <= "9")):
            _fail(ERR_EXPECTED, "repo owner and name must start with a letter or digit")
        if not (("a" <= last <= "z") or ("0" <= last <= "9")):
            _fail(ERR_EXPECTED, "repo owner and name must end with a letter or digit")
    return text


def _clean_author_login(author_login: str) -> str:
    """Validate an expected PR author login under the GitHub username
    rules (1-39 characters, alphanumerics and hyphens, never a leading
    or trailing hyphen) and return it lowercased.

    GitHub logins are case-insensitive, so the stored form is lowercase
    and the observed login from the sources is lowercased the same way
    before comparison: "KentaroJay" and "kentarojay" are the same
    author, and the match must not fail on casing.
    """
    text = str(author_login).strip()
    if len(text) == 0:
        _fail(ERR_EXPECTED, "author login must not be empty")
    if len(text) > MAX_LOGIN_CHARS:
        _fail(ERR_EXPECTED, "author login must be " + str(MAX_LOGIN_CHARS) + " characters or fewer")
    for ch in text:
        if not (("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch == "-"):
            _fail(ERR_EXPECTED, "author login must use only letters, digits and '-'")
    if text[0] == "-" or text[len(text) - 1] == "-":
        _fail(ERR_EXPECTED, "author login must not start or end with '-'")
    return text.lower()


def _api_url(repo: str, pr_number: u256) -> str:
    """The GitHub public API endpoint for one PR: the authoritative
    bound source, always first."""
    return "https://api.github.com/repos/" + repo + "/pulls/" + str(int(pr_number))


def _html_url(repo: str, pr_number: u256) -> str:
    """The PR's public HTML page: the corroborating bound source,
    always second."""
    return "https://github.com/" + repo + "/pull/" + str(int(pr_number))


def _bound_sources(repo: str, pr_number: u256) -> list:
    """The two sources bound to a bounty, in fixed order. The caller
    never supplies a URL, so no round can attest a different PR than
    the bounty names, and the prompt's identification of the first
    source as the API endpoint always holds."""
    return [_api_url(repo, pr_number), _html_url(repo, pr_number)]


def _parse_iso8601_z(text: str) -> int:
    """Parse a GitHub API timestamp ("2026-11-20T10:00:00Z") to unix
    seconds in deterministic integer arithmetic. Returns -1 when the
    text is not exactly that shape, so a malformed merge timestamp is
    rejected instead of guessed at."""
    if len(text) != 20:
        return -1
    if (
        text[4] != "-"
        or text[7] != "-"
        or text[10] != "T"
        or text[13] != ":"
        or text[16] != ":"
        or text[19] != "Z"
    ):
        return -1
    digits = text[0:4] + text[5:7] + text[8:10] + text[11:13] + text[14:16] + text[17:19]
    for ch in digits:
        if ch < "0" or ch > "9":
            return -1
    year = int(text[0:4])
    month = int(text[5:7])
    day = int(text[8:10])
    hour = int(text[11:13])
    minute = int(text[14:16])
    second = int(text[17:19])
    if month < 1 or month > 12 or day < 1 or day > 31:
        return -1
    if hour > 23 or minute > 59 or second > 60:
        return -1
    # Days since 1970-01-01, proleptic Gregorian calendar.
    y = year - (1 if month <= 2 else 0)
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    mp = (month + 9) % 12
    doy = (153 * mp + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    days = era * 146097 + doe - 719468
    return days * 86400 + hour * 3600 + minute * 60 + second


def _extract_relevant(text: str) -> str:
    """Cut bounded windows out of a source page, around the merge-state
    keys.

    The API JSON is small but its "user" object (which holds the author
    login) sits far from "merged_at" in the document, and the PR HTML
    page is large with the merge state buried in the timeline — reading
    only the page head sees neither. So the judge cuts one window per
    anchor key ("merged_at", "merged", "login", each first as a JSON
    key, then as bare text) and joins them, capped in total. The
    extraction is a pure function of the page text, so leader and
    validator cut the identical excerpts.
    """
    windows = []
    taken = []
    total = 0
    for anchor in ('"merged_at"', '"merged"', '"login"', "merged", "Merged", "login"):
        pos = text.find(anchor)
        if pos == -1:
            continue
        near = False
        for other in taken:
            if pos - other < EXTRACT_WINDOW_CHARS and other - pos < EXTRACT_WINDOW_CHARS:
                near = True
                break
        if near:
            continue
        taken.append(pos)
        start = pos - EXTRACT_LEAD_CHARS
        if start < 0:
            start = 0
        window = text[start : start + EXTRACT_WINDOW_CHARS]
        if total + len(window) > MAX_EXCERPT_CHARS:
            window = window[: MAX_EXCERPT_CHARS - total]
        windows.append(window)
        total = total + len(window)
        if total >= MAX_EXCERPT_CHARS:
            break
    if len(windows) == 0:
        return text[:MAX_PAGE_CHARS]
    return "\n---\n".join(windows)


def _error_text(exc) -> str:
    """Read the message out of a UserError / Result, across the runner
    versions that name the payload `.data` or `.message`."""
    for attr in ("data", "message"):
        value = getattr(exc, attr, None)
        if value is not None:
            return str(value)
    return str(exc)


def _leader_error_is_agreeable(leaders_res, judge) -> bool:
    """Decide whether to agree with a leader that failed. Deterministic
    failures (a bad argument, a 4xx) must match exactly. A transient
    failure only has to be transient on both sides. An LLM failure
    always disagrees, so consensus rotates rather than locking bad
    state."""
    leader_msg = _error_text(leaders_res)
    try:
        judge()
    except gl.vm.UserError as exc:
        validator_msg = _error_text(exc)
        if validator_msg.startswith(ERR_EXPECTED) or validator_msg.startswith(ERR_EXTERNAL):
            return validator_msg == leader_msg
        if validator_msg.startswith(ERR_TRANSIENT) and leader_msg.startswith(ERR_TRANSIENT):
            return True
        return False
    except Exception:
        return False
    # The leader failed where this validator succeeded: disagree.
    return False


def _validate_attestation(verdict: dict, loaded_count: int, failed_count: int) -> dict:
    """Check the model's attestation verdict and fill in the source
    counts from what the judge itself observed.

    The model is only asked for the three merge facts (merged,
    merged_at, author_login). The source counts are bookkeeping the
    judge already knows exactly — which bound sources loaded and which
    did not — so the model is not asked to report them: when the HTML
    page fails to load, the model would have to infer the failed count
    from a missing excerpt, and a miscount would fail the round on
    either consensus side even though the merge facts agree. The API
    endpoint has already loaded by the time this runs (the judge fails
    closed before asking the model otherwise), so api_loaded is true
    by construction. Raises [LLM_ERROR] on any deviation in the three
    facts: a merged that is not a boolean, a merged_at that is not a
    string or not a well-formed GitHub timestamp, an author_login that
    is not a non-empty string, or a merged_at that is non-empty while
    merged is false (a PR that is not merged has no merge timestamp).
    Every message is a fixed string, never built from model output, so
    the error is identical on both consensus sides. The observed author
    login is lowercased here, matching the stored expected login.
    """
    if not isinstance(verdict, dict):
        raise gl.vm.UserError("[LLM_ERROR] attestation verdict is not a JSON object")
    merged = verdict.get("merged")
    if not isinstance(merged, bool):
        raise gl.vm.UserError("[LLM_ERROR] attestation verdict merged is not a boolean")
    merged_at = verdict.get("merged_at")
    if not isinstance(merged_at, str):
        raise gl.vm.UserError("[LLM_ERROR] attestation verdict merged_at is not a string")
    merged_at = merged_at.strip()
    if not merged and merged_at != "":
        raise gl.vm.UserError("[LLM_ERROR] an unmerged PR must have an empty merged_at")
    if merged_at != "" and _parse_iso8601_z(merged_at) < 0:
        raise gl.vm.UserError("[LLM_ERROR] attestation verdict merged_at is not a GitHub timestamp")
    author_login = verdict.get("author_login")
    if not isinstance(author_login, str):
        raise gl.vm.UserError("[LLM_ERROR] attestation verdict author_login is not a string")
    author_login = author_login.strip().lower()
    if author_login == "":
        raise gl.vm.UserError("[LLM_ERROR] attestation verdict author_login is empty")
    return {
        "api_loaded": True,
        "sources_loaded": loaded_count,
        "sources_failed": failed_count,
        "merged": merged,
        "merged_at": merged_at,
        "author_login": author_login,
    }


def _verify_attestation_result(result: dict, bound_sources: list) -> bool:
    """Verify a complete attestation result before anyone trusts it.

    The result a consensus round stores must stand on its own: the API
    endpoint loaded, the merged flag is a boolean, the merge timestamp
    is a string (empty when the PR is not merged, a well-formed GitHub
    timestamp otherwise), the author login is a non-empty string, and
    the loaded/failed counts add up to the two bound sources with at
    least the API endpoint loaded. A leader whose numbers do not check
    out is not agreed with.
    """
    if not isinstance(result, dict):
        return False
    if result.get("api_loaded") is not True:
        return False
    merged = result.get("merged")
    if not isinstance(merged, bool):
        return False
    merged_at = result.get("merged_at")
    if not isinstance(merged_at, str):
        return False
    if not merged and merged_at != "":
        return False
    if merged_at != "" and _parse_iso8601_z(merged_at) < 0:
        return False
    author_login = result.get("author_login")
    if not isinstance(author_login, str) or author_login.strip() == "":
        return False
    loaded = result.get("sources_loaded")
    failed = result.get("sources_failed")
    if (
        not isinstance(loaded, int)
        or isinstance(loaded, bool)
        or not isinstance(failed, int)
        or isinstance(failed, bool)
    ):
        return False
    if loaded < 1:
        return False
    if loaded + failed != len(bound_sources):
        return False
    return True


def _fetch(url: str):
    """Fetch one bound source. Returns (outcome, text): outcome is
    "loaded", "transient", or "failed". Any 2xx with a non-empty body
    counts as loaded; a fetch exception, 403 (GitHub rate limit), 429,
    or 5xx is transient; any other non-2xx or an empty body is failed.
    """
    try:
        resp = gl.nondet.web.get(url)
    except Exception:
        return "transient", ""
    status = resp.status
    if 200 <= status < 300:
        raw = resp.body
        if raw is None:
            text = ""
        elif isinstance(raw, bytes):
            text = raw.decode("utf-8", "ignore")
        else:
            text = str(raw)
        if len(text) == 0:
            return "failed", ""
        return "loaded", text
    if status == 403 or status == 429 or status >= 500:
        return "transient", ""
    return "failed", ""


# --------------------------------------------------------------------------
# Consensus worker (module level: it takes plain values, touches no
# storage, and is shared by leader and validators, so both sides run
# the same code).
# --------------------------------------------------------------------------
def _judge_attestation(repo: str, pr_number: u256) -> dict:
    """Fetch the bound sources, ask the model for the PR's merge facts,
    and validate them. Raises a prefixed gl.vm.UserError on failure.

    The exact GitHub API endpoint for the PR must load successfully:
    if it does not, the round fails closed — [TRANSIENT] when the API
    is temporarily unavailable (including rate limiting), [EXTERNAL]
    otherwise — and nothing settles, whatever the HTML page says. The
    PR's HTML page is fetched as corroboration and its loaded/failed
    state is recorded, but it never blocks or decides settlement.
    """
    sources = _bound_sources(repo, pr_number)
    api_outcome, api_text = _fetch(sources[0])
    if api_outcome == "transient":
        _fail(ERR_TRANSIENT, "GitHub API endpoint is temporarily unavailable")
    if api_outcome != "loaded":
        _fail(ERR_EXTERNAL, "GitHub API endpoint did not load")
    html_outcome, html_text = _fetch(sources[1])
    excerpts = [{"source": sources[0], "excerpt": _extract_relevant(api_text)}]
    loaded_count = 1
    failed_count = 1
    if html_outcome == "loaded":
        excerpts.append({"source": sources[1], "excerpt": _extract_relevant(html_text)})
        loaded_count = 2
        failed_count = 0
    prompt = (
        "You are judging whether one GitHub pull request was merged, "
        "from the source excerpts below. Answer with JSON only.\n"
        "\n"
        "Repository: " + repo + "\n"
        "Pull request number: " + str(int(pr_number)) + "\n"
        "\n"
        "The first source is the exact GitHub API endpoint for this "
        "pull request (" + sources[0] + "): it is authoritative for "
        "the merge facts. Read "
        '"merged" (a boolean), "merged_at" (an ISO timestamp string or '
        'null), and "user.login" (the PR author login) from it. The '
        "second source, when present, is the PR's public HTML page ("
        + sources[1] + "): use it only to corroborate the merge "
        "state, never to override the API endpoint. Each excerpt below "
        "is a window cut around the merge-state keys, not the whole "
        "page.\n"
        "\n"
        "Return ONLY a JSON object with exactly these fields:\n"
        '{"merged": true, '
        '"merged_at": "2026-11-20T10:00:00Z", "author_login": "octocat"}.\n'
        "Rules: merged is true only when the API "
        "endpoint says the PR is merged. merged_at is the merge "
        "timestamp from the API endpoint, or \"\" when the PR is not "
        "merged or the API endpoint shows null. author_login is the "
        "PR author's login exactly as the API endpoint shows it in "
        "user.login, never empty. Do not use outside knowledge, do not "
        "guess, and do not report a different pull request."
        "\n\nSources:\n" + str(excerpts)
    )
    try:
        answer = gl.nondet.exec_prompt(prompt, response_format="json")
    except Exception:
        raise gl.vm.UserError("[LLM_ERROR] attestation model call failed")
    return _validate_attestation(answer, loaded_count, failed_count)


def _bounty_to_dict(bounty: Bounty) -> dict:
    return {
        "bounty_id": bounty.bounty_id,
        "sponsor": bounty.sponsor.as_hex,
        "repo": bounty.repo,
        "pr_number": bounty.pr_number,
        "author_login": bounty.author_login,
        "contributor": bounty.contributor.as_hex,
        "reward": bounty.reward,
        "locked": bounty.locked,
        "status": bounty.status,
        "deadline": bounty.deadline,
        "created_at": bounty.created_at,
        "attested_at": bounty.attested_at,
        "merged": bounty.observed_merged == u256(1),
        "merged_at": bounty.observed_merged_at,
        "observed_author_login": bounty.observed_author_login,
        "settle_reason": bounty.settle_reason,
        "sources": bounty.sources.split("\n") if bounty.sources != "" else [],
        "verified_by": bounty.verified_by.as_hex,
        "sources_loaded": bounty.sources_loaded,
        "sources_failed": bounty.sources_failed,
        "attempts": bounty.attempts,
        "has_observation": bounty.has_observation == u256(1),
        "last_attempt_at": bounty.last_attempt_at,
        "found": True,
    }


class GitHubContributionAttestation(gl.Contract):
    """Merged-PR bounties with consensus attestation.

    Sponsors lock a reward for one merged pull request in a public
    repo. Consensus reads the bound GitHub API endpoint and PR page
    and settles the bounty: PAID when the PR is merged by the deadline
    with a merge timestamp by the expected author, NO_PAYOUT on a
    final negative reading in the grace window after the deadline.
    Early negative readings only record an observation and stay
    retryable; unspent rewards return to the sponsor on cancel or
    expiry.
    """

    bounty_counter: u256
    bounty_ids: DynArray[u256]
    bounties: TreeMap[u256, Bounty]
    total_paid: u256

    def __init__(self):
        self.bounty_counter = u256(0)
        self.total_paid = u256(0)

    def _require_bounty(self, bounty_id: u256) -> Bounty:
        if bounty_id not in self.bounties:
            raise gl.vm.UserError("[EXPECTED] bounty does not exist")
        return self.bounties[bounty_id]

    # -- consensus ------------------------------------------------------
    # One round with gl.vm.run_nondet_unsafe. The leader and each
    # validator re-run _judge_attestation and must agree exactly on the
    # three facts that decide the payout: merged, merged_at, and
    # author_login. No byte-equality check is used on any model output
    # anywhere in this contract: the comparison is field-by-field on the
    # validated verdict, so a difference in any one fact is a clean
    # disagreement. The validator also verifies the leader's complete
    # result before agreeing: the API endpoint loaded, a boolean merged
    # flag, a merge timestamp that is empty exactly when the PR is not
    # merged, a non-empty author login, and loaded/failed counts
    # consistent with the two bound sources. The same check runs once
    # more in request_attestation before the result is stored, so the
    # stored record is verified as a whole.
    def _attest_with_consensus(self, repo: str, pr_number: u256) -> dict:
        bound_sources = _bound_sources(repo, pr_number)

        def leader_fn() -> dict:
            return _judge_attestation(repo, pr_number)

        def validator_fn(leaders_res) -> bool:
            if not isinstance(leaders_res, gl.vm.Return):
                return _leader_error_is_agreeable(
                    leaders_res,
                    lambda: _judge_attestation(repo, pr_number),
                )
            try:
                mine = _judge_attestation(repo, pr_number)
            except Exception:
                return False
            leader = leaders_res.calldata
            if not isinstance(leader, dict):
                return False
            # Agreement is exact on the three facts that decide the
            # payout: merged, merged_at, and author_login. The source
            # counts are validated, not compared: the HTML page
            # flapping between the leader's fetch and the validator's
            # must not by itself break consensus when the API facts
            # agree. The API endpoint itself must have loaded on both
            # sides, or the judge would have failed closed.
            if not _verify_attestation_result(leader, bound_sources):
                return False
            if mine["merged"] != leader.get("merged"):
                return False
            if mine["merged_at"] != leader.get("merged_at"):
                return False
            if mine["author_login"] != leader.get("author_login"):
                return False
            return True

        return gl.vm.run_nondet_unsafe(leader_fn, validator_fn)

    # -- public writes --------------------------------------------------
    @gl.public.write.payable
    def create_bounty(
        self,
        repo: str,
        pr_number: u256,
        author_login: str,
        contributor: Address,
        reward_gen: u256,
        deadline: u256,
    ) -> dict:
        """Create a merged-PR bounty and lock its reward in the
        contract.

        The caller is the sponsor. reward_gen is the reward in whole
        GEN (integer GEN only); the attached value must equal it
        exactly, so the contract never holds unaccounted dust. The
        contributor wallet is fixed here, and the deadline must be in
        the future. Returns the new bounty id with its locked reward
        in atto GEN.
        """
        # Coerce numeric arguments up front, before any arithmetic,
        # comparison, or storage (see _as_u256): Studio's write form
        # can deliver them as strings.
        pr_number = _as_u256(pr_number, "PR number")
        reward_gen = _as_u256(reward_gen, "reward")
        deadline = _as_u256(deadline, "deadline")
        # The contributor arrives from Studio's form as a plain int,
        # not an Address (see _as_address); normalize before the zero
        # check, or the check silently passes and the Bounty record
        # write crashes.
        contributor = _as_address(contributor, "contributor")
        if contributor == Address(bytes(20)):
            raise gl.vm.UserError("[EXPECTED] contributor must not be the zero address")
        clean_repo = _clean_repo(repo)
        if pr_number == u256(0):
            raise gl.vm.UserError("[EXPECTED] PR number must be greater than zero")
        clean_login = _clean_author_login(author_login)
        if reward_gen == u256(0):
            raise gl.vm.UserError("[EXPECTED] reward must be greater than zero")
        if deadline <= _now_seconds():
            raise gl.vm.UserError("[EXPECTED] deadline must be in the future")
        reward = reward_gen * ONE_GEN
        if reward != gl.message.value:
            raise gl.vm.UserError("[EXPECTED] attached value must equal the reward exactly")
        self.bounty_counter = self.bounty_counter + u256(1)
        bounty_id = self.bounty_counter
        self.bounties[bounty_id] = Bounty(
            bounty_id=bounty_id,
            sponsor=gl.message.sender_address,
            repo=clean_repo,
            pr_number=pr_number,
            author_login=clean_login,
            contributor=contributor,
            reward=reward,
            locked=reward,
            status=BOUNTY_OPEN,
            deadline=deadline,
            created_at=_now_seconds(),
            attested_at=u256(0),
            observed_merged=u256(0),
            observed_merged_at="",
            observed_author_login="",
            settle_reason="",
            sources="",
            verified_by=Address(bytes(20)),
            sources_loaded=u256(0),
            sources_failed=u256(0),
            attempts=u256(0),
            has_observation=u256(0),
            last_attempt_at=u256(0),
        )
        self.bounty_ids.append(bounty_id)
        return {"bounty_id": bounty_id, "status": BOUNTY_OPEN, "reward": reward, "locked": reward}

    @gl.public.write
    def request_attestation(self, bounty_id: u256) -> dict:
        """Run validator consensus on one bounty and settle it, or
        record an observation.

        Anyone may call this: the caller decides nothing, consensus
        does, and the caller supplies no URL — the sources are bound
        to the bounty. The bounty must be OPEN and inside its
        settlement window (before the deadline, or in the 7-day grace
        window after it). The leader fetches the bound GitHub API
        endpoint and PR page and extracts merged, merged_at, and
        author_login; the validator re-runs the same judgement and the
        round only finalizes when all three facts match exactly. If
        the API endpoint does not load, or consensus fails, the
        transaction does not finalize and the bounty stays OPEN, so
        the attestation can be retried.

        After consensus, settlement is deterministic. The reward pays
        to the contributor when the PR is merged, its merge timestamp
        is at or before the deadline, and its author is the expected
        login. A non-qualifying reading before the deadline only
        records an observation (outcome OBSERVED) and the bounty stays
        OPEN, so a later merge still pays; in the grace window it
        settles finally as NO_PAYOUT with the reason recorded ("not
        merged", "author mismatch", or "merged after deadline"), and
        the funds stay locked until the bounty expires.
        """
        bounty_id = _as_u256(bounty_id, "bounty id")
        bounty = self._require_bounty(bounty_id)
        if bounty.status != BOUNTY_OPEN:
            raise gl.vm.UserError("[EXPECTED] bounty is not open")
        now = _now_seconds()
        if now >= bounty.deadline + u256(SETTLEMENT_GRACE_SECONDS):
            raise gl.vm.UserError("[EXPECTED] bounty settlement window has closed; expire it instead")
        # Storage cannot be read inside a nondet block: copy first,
        # then hand the consensus round plain in-memory values.
        bounty_mem = gl.storage.copy_to_memory(bounty)
        repo = bounty_mem.repo
        pr_number = bounty_mem.pr_number
        expected_login = bounty_mem.author_login
        bound_sources = _bound_sources(repo, pr_number)
        result = self._attest_with_consensus(repo, pr_number)
        # The record that gets stored must verify as a whole, even
        # though consensus already checked it.
        if not _verify_attestation_result(result, bound_sources):
            _fail(ERR_EXPECTED, "consensus result failed attestation verification")
        merged = bool(result["merged"])
        merged_at = str(result["merged_at"])
        observed_login = str(result["author_login"])
        merged_at_unix = _parse_iso8601_z(merged_at) if merged_at != "" else -1
        if merged and merged_at != "" and merged_at_unix > int(bounty_mem.deadline):
            reason = REASON_MERGED_AFTER_DEADLINE
        elif not merged or merged_at == "":
            reason = REASON_NOT_MERGED
        elif observed_login != expected_login:
            reason = REASON_AUTHOR_MISMATCH
        else:
            reason = ""
        bounty.observed_merged = u256(1) if merged else u256(0)
        bounty.observed_merged_at = merged_at
        bounty.observed_author_login = observed_login
        bounty.sources = "\n".join(bound_sources)
        bounty.verified_by = gl.message.sender_address
        bounty.sources_loaded = u256(int(result["sources_loaded"]))
        bounty.sources_failed = u256(int(result["sources_failed"]))
        bounty.attempts = bounty.attempts + u256(1)
        bounty.has_observation = u256(1)
        bounty.last_attempt_at = now
        if reason == "":
            bounty.status = BOUNTY_PAID
            bounty.settle_reason = ""
            bounty.attested_at = now
            amount = bounty.locked
            bounty.locked = u256(0)
            self.total_paid = self.total_paid + amount
            self.bounties[bounty_id] = bounty
            gl.get_contract_at(bounty_mem.contributor).emit_transfer(value=amount)
            return {
                "bounty_id": bounty_id,
                "status": BOUNTY_PAID,
                "outcome": BOUNTY_PAID,
                "merged": merged,
                "merged_at": merged_at,
                "author_login": observed_login,
                "paid": amount,
                "reason": "",
                "attempts": bounty.attempts,
            }
        bounty.settle_reason = reason
        if now < bounty.deadline:
            # Early negative reading: record the observation and stay
            # OPEN, so a PR that merges later still pays.
            self.bounties[bounty_id] = bounty
            return {
                "bounty_id": bounty_id,
                "status": BOUNTY_OPEN,
                "outcome": "OBSERVED",
                "merged": merged,
                "merged_at": merged_at,
                "author_login": observed_login,
                "paid": u256(0),
                "reason": reason,
                "attempts": bounty.attempts,
            }
        bounty.status = BOUNTY_NO_PAYOUT
        bounty.attested_at = now
        self.bounties[bounty_id] = bounty
        return {
            "bounty_id": bounty_id,
            "status": BOUNTY_NO_PAYOUT,
            "outcome": BOUNTY_NO_PAYOUT,
            "merged": merged,
            "merged_at": merged_at,
            "author_login": observed_login,
            "paid": u256(0),
            "reason": reason,
            "attempts": bounty.attempts,
        }

    @gl.public.write
    def cancel_bounty(self, bounty_id: u256) -> dict:
        """Cancel an open bounty and refund the locked reward.

        Only the sponsor may call this, only while the bounty is OPEN,
        only before the deadline, and only before any attestation
        observation exists — once the PR's state has been observed on
        chain, the sponsor cannot pull the reward back. The locked
        reward goes back to the sponsor in one transfer. A settled,
        cancelled, or expired bounty cannot be cancelled again.
        """
        bounty_id = _as_u256(bounty_id, "bounty id")
        bounty = self._require_bounty(bounty_id)
        if gl.message.sender_address != bounty.sponsor:
            raise gl.vm.UserError("[EXPECTED] only the sponsor can cancel a bounty")
        if bounty.status != BOUNTY_OPEN:
            raise gl.vm.UserError("[EXPECTED] bounty is not open")
        if bounty.attempts != u256(0):
            raise gl.vm.UserError("[EXPECTED] bounty cannot be cancelled after an attestation observation")
        if _now_seconds() >= bounty.deadline:
            raise gl.vm.UserError("[EXPECTED] bounty cannot be cancelled after the deadline")
        refund = bounty.locked
        bounty.locked = u256(0)
        bounty.status = BOUNTY_CANCELLED
        self.bounties[bounty_id] = bounty
        if refund > u256(0):
            gl.get_contract_at(bounty.sponsor).emit_transfer(value=refund)
        return {"bounty_id": bounty_id, "status": BOUNTY_CANCELLED, "refunded": refund}

    @gl.public.write
    def expire_bounty(self, bounty_id: u256) -> dict:
        """Expire a bounty after its settlement window and refund the
        locked reward.

        Anyone may call this, only once the deadline and its 7-day
        grace window have both passed, while the bounty is OPEN or
        NO_PAYOUT. The locked reward goes back to the sponsor in one
        transfer. A PAID, CANCELLED, or already EXPIRED bounty cannot
        expire.
        """
        bounty_id = _as_u256(bounty_id, "bounty id")
        bounty = self._require_bounty(bounty_id)
        if bounty.status != BOUNTY_OPEN and bounty.status != BOUNTY_NO_PAYOUT:
            raise gl.vm.UserError("[EXPECTED] bounty cannot expire")
        if _now_seconds() < bounty.deadline + u256(SETTLEMENT_GRACE_SECONDS):
            raise gl.vm.UserError("[EXPECTED] bounty has not expired yet")
        refund = bounty.locked
        bounty.locked = u256(0)
        bounty.status = BOUNTY_EXPIRED
        self.bounties[bounty_id] = bounty
        if refund > u256(0):
            gl.get_contract_at(bounty.sponsor).emit_transfer(value=refund)
        return {"bounty_id": bounty_id, "status": BOUNTY_EXPIRED, "refunded": refund}

    # -- public views ---------------------------------------------------
    @gl.public.view
    def get_bounty(self, bounty_id: u256) -> dict:
        bounty_id = _as_u256(bounty_id, "bounty id")
        return _bounty_to_dict(self._require_bounty(bounty_id))

    @gl.public.view
    def list_bounties(self) -> dict:
        return {"bounties": [_bounty_to_dict(self.bounties[bid]) for bid in self.bounty_ids]}

    @gl.public.view
    def stats(self) -> dict:
        open_bounties = u256(0)
        paid_bounties = u256(0)
        no_payout_bounties = u256(0)
        for bid in self.bounty_ids:
            status = self.bounties[bid].status
            if status == BOUNTY_OPEN:
                open_bounties = open_bounties + u256(1)
            if status == BOUNTY_PAID:
                paid_bounties = paid_bounties + u256(1)
            if status == BOUNTY_NO_PAYOUT:
                no_payout_bounties = no_payout_bounties + u256(1)
        return {
            "bounties": u256(len(self.bounty_ids)),
            "open": open_bounties,
            "paid": paid_bounties,
            "no_payout": no_payout_bounties,
            "total_paid": self.total_paid,
        }
