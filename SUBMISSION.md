# Portal submission — ready to paste

Category: **Builders → Intelligent Contracts**

Below are the exact field texts for the GenLayer Portal contribution form.
Replace `https://github.com/jkislew/factanchor` with the public GitHub repository URL once the code is
pushed. The StudioNet contract address is final:
`0xDdE7c9eF0cdc22DEeD288a81716009b7Fa3dE443` (deployed and verified live —
see Evidence / links).

---

## Title

FactAnchor — a multi-source public-fact attestation registry for GenLayer

## Short description (≤1000 characters)

A reusable GenLayer Intelligent Contract that turns any public-web
question plus 2–5 independent source URLs into an on-chain attested
value. Validators independently fetch every source and extract the
requested value; a deterministic gate attests it only when a strict
majority of readable sources agree — identical strings in EXACT mode,
tolerance-clustered medians in NUMERIC mode, allowed-set members in
CATEGORICAL mode — and records CONTESTED, with the full per-source
trail, when they do not. Every attestation appends an immutable
versioned reading; disputes add a new source and re-attest. Consumers
read the latest value with one get_value call.

## Long description

**The problem.** Every builder who needs an off-chain figure on-chain —
a price, an exchange rate, a published index, a service status — ends
up scraping one website from one server and trusting whatever comes
back. There is no record of what the source said, no second opinion
when sources disagree, and no way for a consumer to distinguish "the
network checked this" from "one script fetched this once". The data
layer under half the demos on any testnet is a single point of trust
pretending to be an oracle.

**The primitive.** FactAnchor turns any public-web fact into a
standalone, reusable Intelligent Contract primitive:

- Anyone registers a fact — a question (10–300 characters), an
  extraction instruction saying exactly what value to pull, 2–5 public
  source URLs, and an equivalence mode declared up front: `EXACT`
  (normalized strings), `NUMERIC` (decimals within a declared
  tolerance), or `CATEGORICAL` (members of a declared allowed set).
  Input is validated deterministically: length bounds, URL shape, no
  duplicate sources, a parseable non-negative tolerance, 2–10 distinct
  allowed values. The fact gets a sequential id and starts
  `REGISTERED`.
- On `attest_fact`, validators **independently fetch every source** and
  extract the requested value from each one with an LLM, in the mode's
  canonical format. Consensus uses a custom equivalence rule
  (`gl.vm.run_nondet_unsafe`): the leader's reading stands only if each
  validator's own re-extraction produces the **identical per-source
  extracted values AND the identical gate-derived outcome**. Deterministic
  normalization (whitespace/case folding for text, string-only decimal
  parsing for numbers — no floats anywhere) makes honest nodes
  converge on identical values from the same page.
- The attested value is never taken from any field the LLM declares. A
  deterministic **post-gate**, applied identically on both sides,
  derives it from the agreed per-source values: a value is attested
  only by a **strict majority of readable sources** — identical-value
  voting for EXACT and CATEGORICAL (where an off-menu answer still
  counts as readable but casts no vote, so surprises dilute a majority
  instead of disappearing), and for NUMERIC a greedy **tolerance
  clustering** whose largest cluster attests its **median** — so a
  single wild outlier is neither averaged in nor able to block the
  agreeing majority. No strict majority, no attestation: the reading is
  stored `CONTESTED` with the full per-source trail. The LLM proposes
  extractions; arithmetic disposes.
- Readings are **versioned and immutable**: `attest_fact` is also the
  refresh path, appending a new reading each time while earlier
  readings stay untouched, so a consumer can watch a value's history
  instead of trusting its present. A fact can be **disputed** by adding
  one genuinely new independent source (capped at 7 per fact), which
  immediately re-attests over the enlarged set — the new reading may
  confirm or overturn the previous value, and both stay on-chain.
- Consumers integrate with one view call, `get_value(id)` — the value,
  its status, and its `agreeing / readable` confidence;
  `get_reading(id, n)` exposes any historical reading with its
  per-source extraction trail, and `list_fact_ids_by_status`
  enumerates the registry.

**Why it fits this category.** This is a contract primitive, not an
app: no frontend, no funds, no workflow of its own — one deployment
hosts any number of facts and produces one portable attested value
that price feeds, parametric triggers, status mirrors, and dashboards
each consume in their own way. The consensus logic is the substance,
not a wrapper around it: validators re-fetch and re-extract
independently, equivalence is defined over extracted *values* under
three explicit rules (including a tolerance-clustering rule with no
counterpart in the sibling primitives), and the LLM's role is confined
to the one job validators can verify — copying a value out of a page.
It is deliberately distinct from fact-verdict oracles (ClaimCheck
judges whether sources support a claim; FactAnchor never judges truth,
it extracts and attests the published value itself) and from escrow
contracts (no deliverables, no payouts — just the value, its
confidence, and its receipts).

**Quality signals.** Readable, commented source following the official
IntelligentOracle conventions (pinned GenVM runner header, defensive
LLM JSON parsing, string-stored enums, float-free numeric handling); a
14-test Direct Mode suite with the official genlayer-test framework —
all passing — covering registration and validation, EXACT attestation
with normalization, majority-despite-dissent, split-source `CONTESTED`,
validator disagreement on per-source extractions (`run_validator()`
returning `False`), NUMERIC tolerance clustering with median
attestation and outlier exclusion, unparseable values counting as
unreadable, CATEGORICAL canonicalization and off-menu dilution, the
refresh lifecycle with immutable readings, the dispute flow, and the
guards. The contract is **deployed on GenLayer StudioNet and verified
live**: the deploy transaction was accepted with successful execution,
`get_fact_count()` reads back correctly, and fact #1 (a NUMERIC
ETH/USD spot-price fact over the Coinbase and Kraken public APIs,
tolerance 25) is registered on-chain. The README documents the flow,
the equivalence rules, the gate's majority semantics, deployment
steps, and the primitive's limitations honestly (public-URL sources,
attestation bounded by source quality, conservative strict-majority
semantics, 10^6 numeric scale).

## Evidence / links

- Repository: `https://github.com/jkislew/factanchor`
- Contract (GenLayer StudioNet): `0xDdE7c9eF0cdc22DEeD288a81716009b7Fa3dE443`
- Deploy transaction: `0x7d7c2fe7ed7e286691cef216b8af9f201f64dc2d25ea6f6703a2ae8e1e0e8b8f`
- Live demo fact: fact #1 on the deployed contract — NUMERIC
  "spot price of ETH in USD" over the Coinbase and Kraken public APIs
  (read it with `get_fact(1)`; take a live reading with
  `attest_fact(1)`)
