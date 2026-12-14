"""Direct-mode tests for GitHubContributionAttestation.

Runs the contract in-process with mocked web and LLM responses
(gltest.direct). Two direct-mode limits shape what is asserted here:

- Value movement is NOT simulated: emit_transfer is a no-op in direct
  mode, so payment is asserted through on-chain state (bounty PAID,
  locked 0, stats total_paid) rather than balances. The Studio
  checklist in DEPLOY_NOTES.md covers verifying the real transfer
  after deploy.
- Only the leader of a consensus round runs; the validator is captured,
  not executed. Agreement and disagreement are tested explicitly with
  vm.run_validator() after (re)registering the LLM mock, which is how
  the validator's view of the PR is simulated. On StudioNet a
  disagreeing validator means the round does not finalize and the
  bounty stays OPEN; in direct mode the leader's settlement is already
  recorded, so the disagreement tests assert run_validator() is False
  rather than re-reading state.

The sources are bound to the bounty: the contract builds the GitHub
API endpoint and the PR HTML page itself, in that fixed order, and
request_attestation takes no URL from the caller. The mocks below are
registered against those exact bound URLs.

Every test body runs inside `with vm.activate():`. The context
manager's exit evicts the SDK modules, which resets the runner's
one-contract-per-process registration — without it, the second
deploy_contract in the same pytest process fails with
"only one contract is allowed".
"""

import json
import re
from pathlib import Path

from gltest.direct import VMContext, create_address, deploy_contract

from tests.direct.conftest import to_hex

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "GitHubContributionAttestation.py"
EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "examples"

ONE_GEN = 10**18

REPO = "octocat/hello-world"
PR_NUMBER = 42
AUTHOR = "octocat"
API_URL = "https://api.github.com/repos/octocat/hello-world/pulls/42"
HTML_URL = "https://github.com/octocat/hello-world/pull/42"

# Warped time is 2026-11-30T00:00:00Z (unix 1795996800).
DEADLINE = 1796601600  # 2026-12-07T00:00:00Z
PAST_DEADLINE = 1795910400  # 2026-11-29T00:00:00Z
IN_GRACE = "2026-12-10T00:00:00Z"  # deadline + 3 days
AFTER_GRACE = "2026-12-15T00:00:00Z"  # deadline + 8 days

MERGED_AT = "2026-11-20T10:00:00Z"  # before the deadline
MERGED_LATE_AT = "2026-12-09T10:00:00Z"  # after the deadline


def _load_fixture(name):
    return (EXAMPLES_DIR / name).read_text()


def _attestation_answer(merged=True, merged_at=MERGED_AT, author_login=AUTHOR):
    # The model is only asked for the three merge facts; the source
    # counts are filled in by the contract from its own fetches.
    return {
        "merged": merged,
        "merged_at": merged_at,
        "author_login": author_login,
    }


def _setup():
    """Fresh VM warped to a fixed time."""
    vm = VMContext()
    vm.warp("2026-11-30T00:00:00Z")
    return vm


def _deploy(vm):
    """Deploy the contract and mint test addresses.

    Addresses must be created AFTER deploy: create_address imports
    Address from the genlayer SDK, which only becomes importable once
    deploy_contract has put the SDK on sys.path. Created earlier, it
    silently falls back to raw bytes, which the contract's Address
    storage rejects.
    """
    contract = deploy_contract(CONTRACT_PATH, vm)
    sponsor = create_address("sponsor")
    contributor = create_address("contributor")
    stranger = create_address("stranger")
    return contract, sponsor, contributor, stranger


def _create_bounty(
    contract, vm, sponsor, contributor, reward_gen=5, deadline=DEADLINE,
    repo=REPO, pr_number=PR_NUMBER, author=AUTHOR,
):
    vm.sender = sponsor
    vm.value = reward_gen * ONE_GEN
    result = contract.create_bounty(repo, pr_number, author, contributor, reward_gen, deadline)
    vm.value = 0
    return result["bounty_id"]


def _mock_attestation(vm, answer, api_status=200, html_status=200):
    """Register the bound PR sources and one LLM attestation answer."""
    vm.clear_mocks()
    vm.mock_web(re.escape(API_URL), {"status": api_status, "body": _load_fixture("pr-merged.json")})
    vm.mock_web(re.escape(HTML_URL), {"status": html_status, "body": _load_fixture("pr-page.html")})
    vm.mock_llm("whether one GitHub pull request was merged", json.dumps(answer))


def _attest(contract, bounty_id):
    # No URL is supplied: the sources are bound to the bounty.
    return contract.request_attestation(bounty_id)


# -- create --------------------------------------------------------------


def test_create_bounty_stores_bounty():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)

        result = _create_bounty(contract, vm, sponsor, contributor)

        assert result == 1

        bounty = contract.get_bounty(1)
        assert bounty["sponsor"] == to_hex(sponsor)
        assert bounty["repo"] == REPO
        assert bounty["pr_number"] == PR_NUMBER
        assert bounty["author_login"] == AUTHOR
        assert bounty["contributor"] == to_hex(contributor)
        assert bounty["reward"] == 5 * ONE_GEN
        assert bounty["locked"] == 5 * ONE_GEN
        assert bounty["status"] == "OPEN"
        assert bounty["deadline"] == DEADLINE
        assert bounty["created_at"] > 0
        assert bounty["attested_at"] == 0
        assert bounty["merged"] is False
        assert bounty["merged_at"] == ""
        assert bounty["observed_author_login"] == ""
        assert bounty["settle_reason"] == ""
        assert bounty["sources"] == []
        assert bounty["verified_by"] == "0x" + "0" * 40
        assert bounty["sources_loaded"] == 0
        assert bounty["sources_failed"] == 0
        assert bounty["attempts"] == 0
        assert bounty["has_observation"] is False
        assert bounty["last_attempt_at"] == 0
        assert bounty["found"] is True


def test_create_bounty_rejects_value_mismatch_and_zero_reward():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)

        # Attached 4 GEN for a 5 GEN reward.
        vm.sender = sponsor
        vm.value = 4 * ONE_GEN
        with vm.expect_revert("[EXPECTED] attached value must equal the reward exactly"):
            contract.create_bounty(REPO, PR_NUMBER, AUTHOR, contributor, 5, DEADLINE)
        vm.value = 0
        assert contract.stats()["bounties"] == 0

        # Zero reward.
        vm.sender = sponsor
        vm.value = 0
        with vm.expect_revert("[EXPECTED] reward must be greater than zero"):
            contract.create_bounty(REPO, PR_NUMBER, AUTHOR, contributor, 0, DEADLINE)
        assert contract.stats()["bounties"] == 0


def test_create_bounty_rejects_bad_repo():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)

        bad_repos = [
            "",
            "octocat",
            "octocat/hello world",
            "Octocat/hello-world",
            "octocat/hello-world/extra",
            "/hello-world",
            "octocat/",
            "octocat/-hello-world",
            "octocat/hello-world-",
            "octocat/hello_world!",
        ]
        for bad in bad_repos:
            vm.sender = sponsor
            vm.value = 5 * ONE_GEN
            with vm.expect_revert("[EXPECTED]"):
                contract.create_bounty(bad, PR_NUMBER, AUTHOR, contributor, 5, DEADLINE)
            vm.value = 0
        assert contract.stats()["bounties"] == 0


def test_create_bounty_rejects_bad_login():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)

        bad_logins = [
            "",
            "a" * 40,
            "-octocat",
            "octocat-",
            "octo_cat",
            "octo cat",
            "octocat!",
        ]
        for bad in bad_logins:
            vm.sender = sponsor
            vm.value = 5 * ONE_GEN
            with vm.expect_revert("[EXPECTED]"):
                contract.create_bounty(REPO, PR_NUMBER, bad, contributor, 5, DEADLINE)
            vm.value = 0
        assert contract.stats()["bounties"] == 0


def test_create_bounty_rejects_past_deadline_zero_pr_and_zero_contributor():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)

        vm.sender = sponsor
        vm.value = 5 * ONE_GEN
        with vm.expect_revert("[EXPECTED] deadline must be in the future"):
            contract.create_bounty(REPO, PR_NUMBER, AUTHOR, contributor, 5, PAST_DEADLINE)
        with vm.expect_revert("[EXPECTED] PR number must be greater than zero"):
            contract.create_bounty(REPO, 0, AUTHOR, contributor, 5, DEADLINE)
        vm.value = 0

        # Zero contributor address.
        from genlayer.py.types import Address

        vm.sender = sponsor
        vm.value = 5 * ONE_GEN
        with vm.expect_revert("[EXPECTED] contributor must not be the zero address"):
            contract.create_bounty(REPO, PR_NUMBER, AUTHOR, Address(bytes(20)), 5, DEADLINE)
        vm.value = 0
        assert contract.stats()["bounties"] == 0


def test_create_bounty_lowercases_author_login():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)

        bounty_id = _create_bounty(contract, vm, sponsor, contributor, author="Octocat")

        assert bounty_id == 1
        assert contract.get_bounty(1)["author_login"] == "octocat"


# -- bound sources ---------------------------------------------------------


def test_bound_sources_are_contract_built():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())

        result = _attest(contract, 1)

        assert result["status"] == "PAID"
        # Exactly the two bound sources, API endpoint first: the
        # caller supplied no URL and no ordering.
        assert contract.get_bounty(1)["sources"] == [
            "https://api.github.com/repos/octocat/hello-world/pulls/42",
            "https://github.com/octocat/hello-world/pull/42",
        ]


def test_request_attestation_rejects_unknown_bounty():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        with vm.expect_revert("[EXPECTED] bounty does not exist"):
            contract.request_attestation(999)


def test_no_settlement_when_api_fails_despite_html_loading():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        # API temporarily unavailable, HTML page loads fine and the
        # model would happily report a merge: nothing settles.
        _mock_attestation(vm, _attestation_answer(), api_status=503, html_status=200)
        with vm.expect_revert("[TRANSIENT] GitHub API endpoint is temporarily unavailable"):
            _attest(contract, 1)
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "OPEN"
        assert bounty["attempts"] == 0
        assert bounty["locked"] == 5 * ONE_GEN

        # Rate-limited API (403): also transient, also no settlement.
        _mock_attestation(vm, _attestation_answer(), api_status=403, html_status=200)
        with vm.expect_revert("[TRANSIENT] GitHub API endpoint is temporarily unavailable"):
            _attest(contract, 1)
        assert contract.get_bounty(1)["status"] == "OPEN"
        assert contract.get_bounty(1)["attempts"] == 0

        # API answering 404 (no such PR): external failure, no
        # settlement either way.
        _mock_attestation(vm, _attestation_answer(), api_status=404, html_status=200)
        with vm.expect_revert("[EXTERNAL] GitHub API endpoint did not load"):
            _attest(contract, 1)
        assert contract.get_bounty(1)["status"] == "OPEN"
        assert contract.get_bounty(1)["attempts"] == 0
        assert contract.stats()["total_paid"] == 0


def test_html_failure_does_not_block_settlement():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(), api_status=200, html_status=404)

        result = _attest(contract, 1)

        # The API endpoint is authoritative and loaded; the HTML page
        # is corroboration only.
        assert result["status"] == "PAID"
        assert result["paid"] == 5 * ONE_GEN
        bounty = contract.get_bounty(1)
        assert bounty["sources_loaded"] == 1
        assert bounty["sources_failed"] == 1
        assert bounty["sources"] == [API_URL, HTML_URL]


def test_attestation_ignores_model_reported_source_counts():
    # The counts come from the contract's own fetches, so a model
    # answer that reports wrong counts must not stop the round — the
    # stored counts are the observed ones.
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(
            vm,
            {
                "sources_loaded": 1,
                "sources_failed": 2,
                "merged": True,
                "merged_at": MERGED_AT,
                "author_login": AUTHOR,
            },
        )

        result = _attest(contract, 1)

        assert result["status"] == "PAID"
        bounty = contract.get_bounty(1)
        assert bounty["sources_loaded"] == 2
        assert bounty["sources_failed"] == 0


# -- request_attestation: paid path --------------------------------------


def test_attestation_paid_path():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())

        vm.sender = stranger
        result = _attest(contract, 1)

        assert result["bounty_id"] == 1
        assert result["status"] == "PAID"
        assert result["outcome"] == "PAID"
        assert result["merged"] is True
        assert result["merged_at"] == MERGED_AT
        assert result["author_login"] == AUTHOR
        assert result["paid"] == 5 * ONE_GEN
        assert result["reason"] == ""
        assert result["attempts"] == 1

        bounty = contract.get_bounty(1)
        assert bounty["status"] == "PAID"
        assert bounty["locked"] == 0
        assert bounty["reward"] == 5 * ONE_GEN
        assert bounty["merged"] is True
        assert bounty["merged_at"] == MERGED_AT
        assert bounty["observed_author_login"] == AUTHOR
        assert bounty["settle_reason"] == ""
        assert bounty["sources"] == [API_URL, HTML_URL]
        assert bounty["verified_by"] == to_hex(stranger)
        assert bounty["attested_at"] > 0
        assert bounty["sources_loaded"] == 2
        assert bounty["sources_failed"] == 0
        assert bounty["attempts"] == 1
        assert bounty["has_observation"] is True

        stats = contract.stats()
        assert stats["paid"] == 1
        assert stats["total_paid"] == 5 * ONE_GEN


def test_attestation_paid_when_author_login_case_differs():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor, author="Octocat")
        _mock_attestation(vm, _attestation_answer(author_login="OCTOCAT"))

        result = _attest(contract, 1)

        assert result["status"] == "PAID"
        assert result["author_login"] == "octocat"
        assert contract.get_bounty(1)["status"] == "PAID"


# -- early negative readings stay retryable --------------------------------


def test_early_negative_observation_then_later_payout():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        # Anyone attests while the PR is still unmerged, well before
        # the deadline: an observation only, the bounty stays OPEN.
        _mock_attestation(vm, _attestation_answer(merged=False, merged_at="", author_login=AUTHOR))
        vm.sender = stranger
        result = _attest(contract, 1)

        assert result["outcome"] == "OBSERVED"
        assert result["status"] == "OPEN"
        assert result["reason"] == "not merged"
        assert result["paid"] == 0
        assert result["attempts"] == 1
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "OPEN"
        assert bounty["locked"] == 5 * ONE_GEN
        assert bounty["has_observation"] is True
        assert bounty["attested_at"] == 0
        assert contract.stats()["no_payout"] == 0

        # The PR merges; the same bounty now pays in full.
        _mock_attestation(vm, _attestation_answer())
        result = _attest(contract, 1)

        assert result["outcome"] == "PAID"
        assert result["status"] == "PAID"
        assert result["paid"] == 5 * ONE_GEN
        assert result["attempts"] == 2
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "PAID"
        assert bounty["locked"] == 0
        assert bounty["settle_reason"] == ""
        assert contract.stats()["total_paid"] == 5 * ONE_GEN


def test_early_author_mismatch_observation_stays_open():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(author_login="hubot"))

        result = _attest(contract, 1)

        assert result["outcome"] == "OBSERVED"
        assert result["status"] == "OPEN"
        assert result["reason"] == "author mismatch"
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "OPEN"
        assert bounty["observed_author_login"] == "hubot"
        assert bounty["locked"] == 5 * ONE_GEN


def test_merged_without_timestamp_observation_stays_open():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(merged=True, merged_at=""))

        result = _attest(contract, 1)

        assert result["outcome"] == "OBSERVED"
        assert result["status"] == "OPEN"
        assert result["reason"] == "not merged"
        assert contract.get_bounty(1)["locked"] == 5 * ONE_GEN


# -- final settlement in the grace window ----------------------------------


def test_negative_in_grace_window_settles_no_payout():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(merged=False, merged_at="", author_login=AUTHOR))

        vm.warp(IN_GRACE)
        result = _attest(contract, 1)

        assert result["outcome"] == "NO_PAYOUT"
        assert result["status"] == "NO_PAYOUT"
        assert result["merged"] is False
        assert result["paid"] == 0
        assert result["reason"] == "not merged"

        bounty = contract.get_bounty(1)
        assert bounty["status"] == "NO_PAYOUT"
        assert bounty["attested_at"] > 0
        # Funds stay locked until expiry.
        assert bounty["locked"] == 5 * ONE_GEN
        assert contract.stats()["no_payout"] == 1
        assert contract.stats()["total_paid"] == 0


def test_author_mismatch_in_grace_window_settles_no_payout():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(author_login="hubot"))

        vm.warp(IN_GRACE)
        result = _attest(contract, 1)

        assert result["status"] == "NO_PAYOUT"
        assert result["merged"] is True
        assert result["merged_at"] == MERGED_AT
        assert result["author_login"] == "hubot"
        assert result["reason"] == "author mismatch"
        assert contract.get_bounty(1)["locked"] == 5 * ONE_GEN


def test_merged_before_deadline_attested_in_grace_pays():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        # Merged 2026-11-20, before the 2026-12-07 deadline; attested
        # three days after the deadline, inside the grace window.
        _mock_attestation(vm, _attestation_answer())

        vm.warp(IN_GRACE)
        result = _attest(contract, 1)

        assert result["status"] == "PAID"
        assert result["paid"] == 5 * ONE_GEN
        assert contract.get_bounty(1)["locked"] == 0


def test_merged_after_deadline_does_not_pay():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        # Merged 2026-12-09, after the 2026-12-07 deadline.
        _mock_attestation(vm, _attestation_answer(merged_at=MERGED_LATE_AT))

        vm.warp(IN_GRACE)
        result = _attest(contract, 1)

        assert result["status"] == "NO_PAYOUT"
        assert result["reason"] == "merged after deadline"
        assert result["paid"] == 0
        assert contract.get_bounty(1)["locked"] == 5 * ONE_GEN
        assert contract.stats()["total_paid"] == 0


def test_attestation_after_grace_window_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())

        vm.warp(AFTER_GRACE)
        with vm.expect_revert("[EXPECTED] bounty settlement window has closed"):
            _attest(contract, 1)
        assert contract.get_bounty(1)["status"] == "OPEN"


def test_double_attestation_after_settlement_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        with vm.expect_revert("[EXPECTED] bounty is not open"):
            _attest(contract, 1)


# -- consensus agreement -------------------------------------------------


def test_validator_agrees_with_leader():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        # Replays the captured validator with the same mocks.
        assert vm.run_validator() is True


def test_validator_disagrees_on_merged():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        # The validator reads the same PR as unmerged.
        _mock_attestation(vm, _attestation_answer(merged=False, merged_at=""))

        assert vm.run_validator() is False


def test_validator_disagrees_on_merged_at():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        # The validator reads a different merge timestamp.
        _mock_attestation(vm, _attestation_answer(merged_at="2026-11-21T09:00:00Z"))

        assert vm.run_validator() is False


def test_validator_disagrees_on_author():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        # The validator reads a different author.
        _mock_attestation(vm, _attestation_answer(author_login="hubot"))

        assert vm.run_validator() is False


def test_validator_disagrees_when_api_fails_for_it():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        # The validator cannot load the API endpoint, so its round
        # fails closed where the leader's succeeded.
        _mock_attestation(vm, _attestation_answer(), api_status=404)

        assert vm.run_validator() is False


# -- malformed model answers --------------------------------------------


def test_bad_model_answers_are_llm_errors():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        # merged is a string, not a boolean.
        _mock_attestation(vm, {"merged": "true", "merged_at": MERGED_AT, "author_login": AUTHOR})
        with vm.expect_revert("[LLM_ERROR]"):
            _attest(contract, 1)

        # merged_at non-empty while merged is false.
        _mock_attestation(vm, _attestation_answer(merged=False, merged_at=MERGED_AT))
        with vm.expect_revert("[LLM_ERROR]"):
            _attest(contract, 1)

        # merged_at is not a GitHub timestamp.
        _mock_attestation(vm, _attestation_answer(merged_at="20 Nov 2026"))
        with vm.expect_revert("[LLM_ERROR]"):
            _attest(contract, 1)

        # Empty author login.
        _mock_attestation(vm, _attestation_answer(author_login=""))
        with vm.expect_revert("[LLM_ERROR]"):
            _attest(contract, 1)

        # No merged field at all.
        _mock_attestation(vm, {"merged_at": MERGED_AT, "author_login": AUTHOR})
        with vm.expect_revert("[LLM_ERROR]"):
            _attest(contract, 1)

        # merged_at is not a string.
        _mock_attestation(vm, {"merged": True, "merged_at": None, "author_login": AUTHOR})
        with vm.expect_revert("[LLM_ERROR]"):
            _attest(contract, 1)

        bounty = contract.get_bounty(1)
        assert bounty["status"] == "OPEN"
        assert bounty["attempts"] == 0


# -- cancel --------------------------------------------------------------


def test_cancel_bounty_happy_path():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        vm.sender = sponsor
        result = contract.cancel_bounty(1)

        assert result["status"] == "CANCELLED"
        assert result["refunded"] == 5 * ONE_GEN
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "CANCELLED"
        assert bounty["locked"] == 0
        assert bounty["reward"] == 5 * ONE_GEN


def test_cancel_bounty_only_by_sponsor_and_only_once():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        vm.sender = stranger
        with vm.expect_revert("[EXPECTED] only the sponsor can cancel a bounty"):
            contract.cancel_bounty(1)
        vm.sender = sponsor
        contract.cancel_bounty(1)
        with vm.expect_revert("[EXPECTED] bounty is not open"):
            contract.cancel_bounty(1)
        with vm.expect_revert("[EXPECTED] bounty does not exist"):
            contract.cancel_bounty(999)


def test_cancel_after_observation_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(merged=False, merged_at=""))
        _attest(contract, 1)
        assert contract.get_bounty(1)["status"] == "OPEN"

        # The PR's state has been observed on chain; the sponsor
        # cannot pull the reward back before it merges.
        vm.sender = sponsor
        with vm.expect_revert("[EXPECTED] bounty cannot be cancelled after an attestation observation"):
            contract.cancel_bounty(1)
        assert contract.get_bounty(1)["status"] == "OPEN"
        assert contract.get_bounty(1)["locked"] == 5 * ONE_GEN


def test_cancel_after_deadline_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        vm.warp(IN_GRACE)
        vm.sender = sponsor
        with vm.expect_revert("[EXPECTED] bounty cannot be cancelled after the deadline"):
            contract.cancel_bounty(1)
        assert contract.get_bounty(1)["status"] == "OPEN"


def test_cancel_after_settlement_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)

        vm.sender = sponsor
        with vm.expect_revert("[EXPECTED] bounty is not open"):
            contract.cancel_bounty(1)


# -- expire --------------------------------------------------------------


def test_expire_bounty_happy_path():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        vm.warp(AFTER_GRACE)
        vm.sender = stranger
        result = contract.expire_bounty(1)

        assert result["status"] == "EXPIRED"
        assert result["refunded"] == 5 * ONE_GEN
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "EXPIRED"
        assert bounty["locked"] == 0


def test_expire_bounty_too_early_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)

        with vm.expect_revert("[EXPECTED] bounty has not expired yet"):
            contract.expire_bounty(1)
        # Inside the grace window expiry is still shut, so the
        # settlement opportunity cannot be cut off.
        vm.warp(IN_GRACE)
        with vm.expect_revert("[EXPECTED] bounty has not expired yet"):
            contract.expire_bounty(1)
        assert contract.get_bounty(1)["status"] == "OPEN"


def test_expire_no_payout_bounty_refunds_sponsor():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer(merged=False, merged_at=""))
        vm.warp(IN_GRACE)
        _attest(contract, 1)
        assert contract.get_bounty(1)["status"] == "NO_PAYOUT"
        assert contract.get_bounty(1)["locked"] == 5 * ONE_GEN

        # Before the grace window ends the NO_PAYOUT bounty cannot
        # expire yet.
        with vm.expect_revert("[EXPECTED] bounty has not expired yet"):
            contract.expire_bounty(1)

        vm.warp(AFTER_GRACE)
        result = contract.expire_bounty(1)

        assert result["status"] == "EXPIRED"
        assert result["refunded"] == 5 * ONE_GEN
        bounty = contract.get_bounty(1)
        assert bounty["status"] == "EXPIRED"
        assert bounty["locked"] == 0
        assert contract.stats()["no_payout"] == 0


def test_expire_paid_or_cancelled_bounty_reverts():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor)
        _create_bounty(contract, vm, sponsor, contributor)
        _create_bounty(contract, vm, sponsor, contributor)
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)
        assert contract.get_bounty(1)["status"] == "PAID"

        vm.sender = sponsor
        contract.cancel_bounty(2)
        assert contract.get_bounty(2)["status"] == "CANCELLED"

        vm.warp(AFTER_GRACE)
        with vm.expect_revert("[EXPECTED] bounty cannot expire"):
            contract.expire_bounty(1)
        with vm.expect_revert("[EXPECTED] bounty cannot expire"):
            contract.expire_bounty(2)

        # An already expired bounty cannot expire again.
        contract.expire_bounty(3)
        with vm.expect_revert("[EXPECTED] bounty cannot expire"):
            contract.expire_bounty(3)


# -- views ---------------------------------------------------------------


def test_views_and_stats():
    vm = _setup()
    with vm.activate():
        contract, sponsor, contributor, stranger = _deploy(vm)
        _create_bounty(contract, vm, sponsor, contributor, reward_gen=5)
        _create_bounty(contract, vm, sponsor, contributor, reward_gen=2, author="hubot")
        _create_bounty(contract, vm, sponsor, contributor, reward_gen=3)

        # Bounty 1 pays before the deadline. Bounty 2's author
        # mismatch is observed before the deadline and settles as
        # NO_PAYOUT in the grace window. Bounty 3 stays open.
        _mock_attestation(vm, _attestation_answer())
        _attest(contract, 1)
        _mock_attestation(vm, _attestation_answer(author_login="octocat"))
        assert _attest(contract, 2)["outcome"] == "OBSERVED"
        vm.warp(IN_GRACE)
        assert _attest(contract, 2)["status"] == "NO_PAYOUT"

        bounties = contract.list_bounties()["bounties"]
        assert len(bounties) == 3
        assert [b["bounty_id"] for b in bounties] == [1, 2, 3]
        assert bounties[0]["status"] == "PAID"
        assert bounties[1]["status"] == "NO_PAYOUT"
        assert bounties[1]["settle_reason"] == "author mismatch"
        assert bounties[1]["attempts"] == 2
        assert bounties[2]["status"] == "OPEN"

        stats = contract.stats()
        assert stats["bounties"] == 3
        assert stats["open"] == 1
        assert stats["paid"] == 1
        assert stats["no_payout"] == 1
        assert stats["total_paid"] == 5 * ONE_GEN

        with vm.expect_revert("[EXPECTED] bounty does not exist"):
            contract.get_bounty(999)
