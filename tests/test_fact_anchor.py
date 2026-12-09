"""
Direct-mode tests for the FactAnchor contract.

Run from the project root:
    .venv/bin/python -m pytest tests/ -v

Direct mode executes the contract in-process (genlayer-test). Web fetches and
LLM calls are mocked; `direct_vm.run_validator()` replays the captured
validator function so the equivalence rule itself is tested, not just the
leader's outcome.
"""

import json

import pytest

CONTRACT = "contracts/fact_anchor.py"

QUESTION = "Is the Example Exchange currently operational?"
INSTRUCTION = "The operational status of the Example Exchange"
URL_A = "https://status-a.example.com/exchange"
URL_B = "https://status-b.example.com/exchange"
URL_C = "https://status-c.example.com/exchange"
URL_D = "https://status-d.example.com/exchange"

BODY_A = "Example Exchange status page: all systems operational. Trading is open."
BODY_B = "Example Exchange: currently OPEN for trading on all pairs."
BODY_C = "Example Exchange mirror: the exchange is open and order books are live."
BODY_D = "Example Exchange status mirror: exchange open, deposits enabled."

GOLD_Q = "What is the spot price of gold in USD per troy ounce?"
GOLD_I = "The spot price of gold, in USD per troy ounce"
CAT_Q = "Did the Example Protocol upgrade activate on schedule?"
CAT_I = "Whether the Example Protocol upgrade activated (yes or no)"


def _vals(*pairs):
    return json.dumps({"values": [{"url": u, "value": v} for u, v in pairs]})


# EXACT: all three sources state the exchange is open (case differs on
# purpose — deterministic normalization must unify them).
OPEN_JSON = _vals((URL_A, "Open"), (URL_B, "open"), (URL_C, "OPEN"))
# EXACT: three different answers, no majority possible.
SPLIT_JSON = _vals((URL_A, "open"), (URL_B, "closed"), (URL_C, "maintenance"))
# EXACT: two agree, one disagrees — strict majority of readable (2 of 3).
MAJORITY_JSON = _vals((URL_A, "open"), (URL_B, "open"), (URL_C, "closed"))
# NUMERIC (tolerance 1.5): 100.0 and 101.0 cluster; 205 is an outlier.
CLUSTER_JSON = _vals((URL_A, "100.0"), (URL_B, "101.0"), (URL_C, "205"))
# NUMERIC: two values too far apart to cluster, one unparseable.
FAR_JSON = _vals((URL_A, "10"), (URL_B, "20"), (URL_C, "not a number"))
# CATEGORICAL (allowed yes/no): two yes (one capitalized), one no.
YES_JSON = _vals((URL_A, "Yes"), (URL_B, "yes"), (URL_C, "no"))
# CATEGORICAL: one off-menu answer dilutes the only yes vote -> no
# strict majority of readable sources (1 of 2) -> CONTESTED.
OFFMENU_JSON = _vals((URL_A, "yes"), (URL_B, "maybe"))
# A validator-side extraction that disagrees with the leader's.
CLOSED_JSON = _vals((URL_A, "closed"), (URL_B, "closed"), (URL_C, "closed"))
# Dispute reading over four sources: the new source confirms "open".
DISPUTE_JSON = _vals(
    (URL_A, "open"), (URL_B, "open"), (URL_C, "closed"), (URL_D, "open")
)


def deploy(direct_deploy):
    return direct_deploy(CONTRACT)


def mock_pages(direct_vm):
    direct_vm.mock_web(
        r"status-a\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_A},
    )
    direct_vm.mock_web(
        r"status-b\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_B},
    )
    direct_vm.mock_web(
        r"status-c\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_C},
    )
    direct_vm.mock_web(
        r"status-d\.example\.com",
        {"method": "GET", "status": 200, "body": BODY_D},
    )


def register_exact(direct_vm, contract, sender):
    with direct_vm.prank(sender):
        return contract.register_fact(
            QUESTION, INSTRUCTION,
            json.dumps([URL_A, URL_B, URL_C]), "EXACT", "", "",
        )


def register_numeric(direct_vm, contract, sender):
    with direct_vm.prank(sender):
        return contract.register_fact(
            GOLD_Q, GOLD_I,
            json.dumps([URL_A, URL_B, URL_C]), "NUMERIC", "1.5", "",
        )


def attested_open(direct_vm, direct_deploy, sender):
    """An EXACT fact attested 'open' by all three sources. Returns it."""
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, sender)
    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", OPEN_JSON)
    contract.attest_fact(1)
    return contract


# ---------------------------------------------------------------------------
# Registration and views
# ---------------------------------------------------------------------------

def test_register_and_views(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = deploy(direct_deploy)

    first = register_exact(direct_vm, contract, direct_alice)
    second = register_numeric(direct_vm, contract, direct_bob)
    assert first == 1
    assert second == 2  # sequential ids
    assert contract.get_fact_count() == 2

    fact = contract.get_fact(1)
    assert fact["owner"]
    assert fact["question"] == QUESTION
    assert fact["instruction"] == INSTRUCTION
    assert fact["sources"] == [URL_A, URL_B, URL_C]
    assert fact["mode"] == "EXACT"
    assert fact["status"] == "REGISTERED"
    assert fact["value"] == ""
    assert fact["readings"] == 0
    assert fact["disputes"] == 0

    numeric = contract.get_fact(2)
    assert numeric["mode"] == "NUMERIC"
    assert numeric["tolerance"] == "1.5"
    assert numeric["owner"] != fact["owner"]

    value = contract.get_value(1)
    assert value == {
        "value": "",
        "status": "REGISTERED",
        "agreeing": 0,
        "readable": 0,
        "reading": 0,
        "mode": "EXACT",
    }
    assert contract.list_fact_ids_by_status("REGISTERED") == ["1", "2"]
    assert contract.list_fact_ids_by_status("ATTESTED") == []


def test_register_validation(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    sources = json.dumps([URL_A, URL_B])

    with direct_vm.prank(direct_alice):
        with direct_vm.expect_revert("Question must be between 10 and 300"):
            contract.register_fact(
                "short?", INSTRUCTION, sources, "EXACT", "", ""
            )
        with direct_vm.expect_revert("Instruction must be between 5"):
            contract.register_fact(
                QUESTION, "x", sources, "EXACT", "", ""
            )
        with direct_vm.expect_revert("Mode must be EXACT"):
            contract.register_fact(
                QUESTION, INSTRUCTION, sources, "FUZZY", "", ""
            )
        with direct_vm.expect_revert("2 to 5 source URLs"):
            contract.register_fact(
                QUESTION, INSTRUCTION, json.dumps([URL_A]), "EXACT", "", ""
            )
        with direct_vm.expect_revert("Duplicate source"):
            contract.register_fact(
                QUESTION, INSTRUCTION,
                json.dumps([URL_A, URL_A]), "EXACT", "", "",
            )
        with direct_vm.expect_revert("http(s) URLs"):
            contract.register_fact(
                QUESTION, INSTRUCTION,
                json.dumps([URL_A, "not-a-url"]), "EXACT", "", "",
            )
        # NUMERIC needs a parseable, non-negative tolerance.
        with direct_vm.expect_revert("non-negative decimal tolerance"):
            contract.register_fact(
                GOLD_Q, GOLD_I, sources, "NUMERIC", "", ""
            )
        with direct_vm.expect_revert("non-negative decimal tolerance"):
            contract.register_fact(
                GOLD_Q, GOLD_I, sources, "NUMERIC", "-2", ""
            )
        # CATEGORICAL needs at least two allowed values, no duplicates.
        with direct_vm.expect_revert("2 to 10 allowed values"):
            contract.register_fact(
                CAT_Q, CAT_I, sources, "CATEGORICAL", "",
                json.dumps(["yes"]),
            )
        with direct_vm.expect_revert("Duplicate allowed value"):
            contract.register_fact(
                CAT_Q, CAT_I, sources, "CATEGORICAL", "",
                json.dumps(["yes", "yes"]),
            )

    assert contract.get_fact_count() == 0


# ---------------------------------------------------------------------------
# EXACT mode: attestation outcomes
# ---------------------------------------------------------------------------

def test_exact_attested_and_validator_agrees(
    direct_vm, direct_deploy, direct_alice, direct_charlie
):
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, direct_alice)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", OPEN_JSON)
    with direct_vm.prank(direct_charlie):  # anyone may trigger a reading
        contract.attest_fact(1)

    fact = contract.get_fact(1)
    assert fact["status"] == "ATTESTED"
    # "Open" / "open" / "OPEN" normalize to one value.
    assert fact["value"] == "open"
    assert fact["agreeing"] == 3
    assert fact["readable"] == 3
    assert fact["readings"] == 1

    reading = contract.get_reading(1, 1)
    assert reading["status"] == "ATTESTED"
    assert reading["value"] == "open"
    assert {e["url"]: e["value"] for e in reading["extractions"]} == {
        URL_A: "open", URL_B: "open", URL_C: "open",
    }
    assert contract.list_fact_ids_by_status("ATTESTED") == ["1"]

    # The captured validator, independently re-fetching and re-extracting,
    # produces identical per-source values and outcome -> agrees.
    assert direct_vm.run_validator() is True


def test_exact_majority_despite_dissent(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, direct_alice)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", MAJORITY_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    assert fact["status"] == "ATTESTED"
    assert fact["value"] == "open"
    assert fact["agreeing"] == 2
    assert fact["readable"] == 3


def test_exact_split_is_contested(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, direct_alice)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", SPLIT_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    # 1-1-1: no strict majority, so nothing is attested — the registry
    # records the disagreement instead of picking a winner.
    assert fact["status"] == "CONTESTED"
    assert fact["value"] == ""
    assert contract.get_value(1)["status"] == "CONTESTED"
    assert contract.list_fact_ids_by_status("CONTESTED") == ["1"]


def test_validator_disagrees_when_its_extractions_differ(
    direct_vm, direct_deploy, direct_alice
):
    contract = attested_open(direct_vm, direct_deploy, direct_alice)
    assert contract.get_value(1)["value"] == "open"

    # The validator node fetches the same sources but its extractor reads
    # them as "closed": per-source values and outcome differ -> the
    # equivalence rule rejects the leader's reading.
    direct_vm.clear_mocks()
    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", CLOSED_JSON)
    assert direct_vm.run_validator() is False


# ---------------------------------------------------------------------------
# NUMERIC mode: tolerance clustering
# ---------------------------------------------------------------------------

def test_numeric_cluster_attests_median(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    register_numeric(direct_vm, contract, direct_alice)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", CLUSTER_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    # 100.0 and 101.0 are within the 1.5 tolerance and form a strict
    # majority cluster (2 of 3 readable); the attested value is the
    # cluster median. 205 is an outlier and attests nothing.
    assert fact["status"] == "ATTESTED"
    assert fact["value"] == "101"
    assert fact["agreeing"] == 2
    assert fact["readable"] == 3


def test_numeric_no_cluster_is_contested(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    register_numeric(direct_vm, contract, direct_alice)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", FAR_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    # "not a number" is unparseable -> unreadable (readable = 2); 10 and
    # 20 form two size-1 clusters, a tie -> CONTESTED.
    assert fact["status"] == "CONTESTED"
    assert fact["value"] == ""
    assert fact["readable"] == 2


# ---------------------------------------------------------------------------
# CATEGORICAL mode: allowed-set membership
# ---------------------------------------------------------------------------

def test_categorical_attested(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    with direct_vm.prank(direct_alice):
        contract.register_fact(
            CAT_Q, CAT_I, json.dumps([URL_A, URL_B, URL_C]),
            "CATEGORICAL", "", json.dumps(["yes", "no"]),
        )

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", YES_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    # "Yes" canonicalizes to the allowed spelling "yes"; 2 of 3 agree.
    assert fact["status"] == "ATTESTED"
    assert fact["value"] == "yes"
    assert fact["agreeing"] == 2


def test_categorical_off_menu_dilutes_majority(
    direct_vm, direct_deploy, direct_alice
):
    contract = deploy(direct_deploy)
    with direct_vm.prank(direct_alice):
        contract.register_fact(
            CAT_Q, CAT_I, json.dumps([URL_A, URL_B]),
            "CATEGORICAL", "", json.dumps(["yes", "no"]),
        )

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", OFFMENU_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    # "maybe" is readable but off-menu: it casts no vote, yet still
    # counts toward readable, so the single "yes" is 1 of 2 — not a
    # strict majority -> CONTESTED rather than a diluted attestation.
    assert fact["status"] == "CONTESTED"
    assert fact["value"] == ""
    assert fact["readable"] == 2


# ---------------------------------------------------------------------------
# Refresh and dispute lifecycle
# ---------------------------------------------------------------------------

def test_refresh_appends_immutable_readings(
    direct_vm, direct_deploy, direct_alice
):
    contract = attested_open(direct_vm, direct_deploy, direct_alice)

    # Refresh after the sources flip to "closed": a second reading is
    # appended and the fact mirrors it; the first reading is untouched.
    direct_vm.clear_mocks()
    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", CLOSED_JSON)
    contract.attest_fact(1)

    fact = contract.get_fact(1)
    assert fact["readings"] == 2
    assert fact["status"] == "ATTESTED"
    assert fact["value"] == "closed"

    first = contract.get_reading(1, 1)
    assert first["value"] == "open"
    assert first["number"] == 1
    second = contract.get_reading(1, 2)
    assert second["value"] == "closed"
    assert second["number"] == 2


def test_dispute_adds_source_and_reattests(
    direct_vm, direct_deploy, direct_alice, direct_bob
):
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, direct_alice)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", MAJORITY_JSON)
    contract.attest_fact(1)
    assert contract.get_value(1)["agreeing"] == 2

    direct_vm.clear_mocks()
    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", DISPUTE_JSON)
    with direct_vm.prank(direct_bob):  # anyone may dispute
        contract.dispute_fact(1, URL_D)

    fact = contract.get_fact(1)
    assert fact["sources"] == [URL_A, URL_B, URL_C, URL_D]
    assert fact["disputes"] == 1
    assert fact["readings"] == 2
    # The enlarged set agrees 3 of 4 on "open".
    assert fact["status"] == "ATTESTED"
    assert fact["value"] == "open"
    assert fact["agreeing"] == 3
    assert fact["readable"] == 4


def test_dispute_guards(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, direct_alice)

    # No reading yet -> nothing to dispute.
    with direct_vm.expect_revert("at least one reading"):
        contract.dispute_fact(1, URL_D)

    mock_pages(direct_vm)
    direct_vm.mock_llm(r"data extraction worker", OPEN_JSON)
    contract.attest_fact(1)

    # A source already attached to the fact is not a dispute source.
    with direct_vm.expect_revert("must be a new URL"):
        contract.dispute_fact(1, URL_A)
    with direct_vm.expect_revert("http(s) URLs"):
        contract.dispute_fact(1, "not-a-url")

    fact = contract.get_fact(1)
    assert fact["disputes"] == 0  # untouched by the failed disputes
    assert fact["readings"] == 1


# ---------------------------------------------------------------------------
# Attest guards
# ---------------------------------------------------------------------------

def test_attest_guards(direct_vm, direct_deploy, direct_alice):
    contract = deploy(direct_deploy)
    register_exact(direct_vm, contract, direct_alice)

    with direct_vm.expect_revert("Unknown fact id"):
        contract.attest_fact(999)
    with direct_vm.expect_revert("Unknown fact id"):
        contract.get_fact(999)
    with direct_vm.expect_revert("Unknown fact id"):
        contract.get_value(999)
    with direct_vm.expect_revert("Unknown reading number"):
        contract.get_reading(1, 1)
    with direct_vm.expect_revert("Unknown fact status"):
        contract.list_fact_ids_by_status("BOGUS")
