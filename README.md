# FactAnchor

A reusable **multi-source public-fact attestation registry** for GenLayer
Intelligent Contracts.

Anyone registers a *fact*: a question about the public web, an
instruction saying exactly what value to extract, 2–5 independent public
source URLs, and an equivalence mode declared up front. Anyone can then
trigger an *attestation*: GenLayer validators **independently fetch
every source and extract the requested value from each one**, and a
deterministic gate attests the value only when a strict majority of
readable sources agree on it — under the fact's own equivalence rule:

- **EXACT** — normalized extracted strings must be identical;
- **NUMERIC** — extracted decimal numbers cluster within a declared
  tolerance, and the winning cluster's median is attested;
- **CATEGORICAL** — extracted values must belong to a declared allowed
  set.

If no value wins a strict majority, the reading is stored as
`CONTESTED` and **no value is attested** — disagreement between sources
is recorded, never averaged away. Every attestation appends an
immutable, versioned *reading* with the full per-source extraction
trail, so consumers can audit how a value was produced and watch it
change over time. `attest_fact` doubles as the refresh path, and
`dispute_fact` forces a re-attestation with one additional independent
source.

This is the missing "what does the public web currently say X is?"
layer for builders who today scrape one website from one server and
trust whatever comes back: a price, a rate, a published status, an
index value — attested by a validator network, with the receipts
attached.

## Who reuses this

- **Price and rate feeds** — register a NUMERIC fact over two or more
  public exchange APIs and read `get_value`: a tolerance-clustered,
  median-attested price with an on-chain audit trail, instead of one
  scraper's say-so.
- **Parametric triggers** — insurance-style or bounty-style contracts
  that settle when a published figure (a rainfall index, a flight
  status, a leaderboard score) crosses a threshold read the attested
  value and its `agreeing / readable` confidence in one call.
- **Status and registry mirrors** — EXACT or CATEGORICAL facts mirror
  off-chain states (is a service operational? did an upgrade activate?)
  into a form other contracts can branch on.
- **Dashboards, bots and dispute tooling** — a `CONTESTED` status with
  the per-source trail is itself a signal: it tells a consumer the
  sources disagree *right now*, which a single-source feed can never
  say.

Deploy one contract and host any number of facts inside it, or deploy a
fresh instance per feed — the contract holds no global state beyond the
facts, their readings, and an id counter, and it moves no funds.

## How it works

### Flow

1. **Register** — anyone calls `register_fact(question, instruction,
   sources_json, mode, tolerance, allowed_json)`. Input is validated
   deterministically: length bounds, URL shape, 2–5 sources with no
   duplicates, a parseable non-negative tolerance for NUMERIC, 2–10
   distinct allowed values for CATEGORICAL. The fact receives the next
   sequential id and starts `REGISTERED`.
2. **Attest / refresh** — anyone calls `attest_fact(id)`. Validators
   fetch the sources and extract the value (see *Consensus* below); the
   consensus result is applied by deterministic code: a new immutable
   reading is appended and the fact's status/value mirror it.
3. **Dispute** — anyone calls `dispute_fact(id, extra_source_url)` with
   one genuinely new source URL. The source joins the fact's set
   (capped at 7) and a re-attestation runs immediately over the
   enlarged set; the new reading may confirm or overturn the previous
   value. The full history — including every overturn — stays on-chain.

### Consensus

The non-deterministic core (`_evaluate_fact`) uses
`gl.vm.run_nondet_unsafe` with a custom validator. The leader fetches
every source and asks an LLM to extract the requested value from each
one, in the mode's canonical format (a plain decimal string for
NUMERIC, a verbatim allowed value for CATEGORICAL, a short verbatim
string for EXACT). Each validator **independently re-fetches and
re-extracts**, and accepts the leader's reading only if:

1. the per-source extracted values (URL → normalized value) are
   identical, and
2. the gate-derived outcome (status + attested value) is identical.

Normalization is deterministic and applied after extraction on both
sides (whitespace/case folding for text; exact decimal parsing for
numbers), so two honest nodes that read the same page converge on the
same values even when their raw LLM phrasing differs.

### The gate

The attested value is never taken from any field the LLM declares. A
deterministic gate (`_aggregate`), applied identically on both sides,
derives the outcome from the agreed per-source values alone:

- **readable** counts sources that yielded a value at all. Unreadable
  or value-less sources shrink the denominator for everyone — a fact
  whose sources are down goes `CONTESTED`, not "attested by the one
  page that loaded".
- **EXACT / CATEGORICAL** — identical values vote together; a value is
  attested only with a strict majority of readable sources, and a tie
  attests nothing. In CATEGORICAL mode an off-menu answer still counts
  as readable but casts no vote, so unexpected answers *dilute* a
  majority instead of silently disappearing.
- **NUMERIC** — values are parsed to scaled integers with string-only
  decimal parsing (no floats anywhere, so every node computes
  bit-identically), sorted, and clustered greedily: a cluster is the
  maximal run of values within the declared tolerance of the cluster's
  smallest value. The largest cluster attests its **median** if it
  holds a strict majority of readable sources; a tie between clusters
  attests nothing. A single wild outlier can neither drag the value
  (it is not averaged in) nor block attestation by the agreeing
  majority.

### Why this is not a thin LLM wrapper

The LLM does exactly one job — reading a page and copying out a value —
and it is the job LLMs are verifiable at: validators re-do it
independently and consensus pins the *extracted values*, not an
opinion. Everything a consumer acts on (majority arithmetic, tolerance
clustering, medians, the CONTESTED outcome) is deterministic code that
runs identically on every node. There is no "AI decides X" step: if the
sources disagree, the contract says so, in so many words, on-chain.

### How this differs from ClaimCheck and TriageVerdict

The sibling primitives judge *propositions*: ClaimCheck asks whether
sources support or refute a claim; TriageVerdict asks what evidence
shows about a bug report. FactAnchor extracts *values*: it never asks
whether anything is true, only what figure or status each source
publishes, and it attests the value itself — with a tolerance-based
numeric equivalence rule (clustering + median) that neither sibling
has, a versioned reading history instead of a one-shot verdict, and a
dispute path that grows the source set instead of re-judging a fixed
one. A feed consumer wants `get_value`, not a verdict.

## Contract API

| Method | Type | Caller | Purpose |
| --- | --- | --- | --- |
| `register_fact(question, instruction, sources_json, mode, tolerance, allowed_json)` | write | anyone | Register a fact (question 10–300 chars, instruction 5–300 chars, 2–5 source URLs as a JSON list, mode EXACT / NUMERIC / CATEGORICAL, tolerance for NUMERIC, allowed values JSON list for CATEGORICAL); returns the sequential fact id |
| `attest_fact(fact_id)` | write | anyone | Take a new reading: consensus extraction + gate over all sources; appends an immutable reading and mirrors its outcome onto the fact |
| `dispute_fact(fact_id, extra_source_url)` | write | anyone | Add one new source (max 7 per fact) and immediately re-attest; requires at least one prior reading |
| `get_fact(fact_id)` | view | — | Full record: owner, question, instruction, sources, mode, tolerance, allowed set, status, latest value, agreeing/readable counts, reading and dispute counts, creation date |
| `get_value(fact_id)` | view | — | Latest value dict — value, status, agreeing, readable, reading number, mode (value `""` unless `ATTESTED`) — the one-call integration point |
| `get_reading(fact_id, number)` | view | — | One immutable reading with its per-source extraction trail |
| `get_fact_count()` | view | — | Number of facts registered so far |
| `list_fact_ids_by_status(status)` | view | — | Fact ids (strings, registration order) in `REGISTERED`, `ATTESTED`, or `CONTESTED` |

## Deploy on GenLayer Studio (StudioNet)

The contract is deployed on StudioNet and verified live:

- **Contract:** `0xDdE7c9eF0cdc22DEeD288a81716009b7Fa3dE443`
- **Deploy transaction:** `0x7d7c2fe7ed7e286691cef216b8af9f201f64dc2d25ea6f6703a2ae8e1e0e8b8f`
- Fact #1 (NUMERIC, "spot price of ETH in USD", Coinbase + Kraken
  public APIs, tolerance 25) is registered and readable via
  `get_fact(1)`; `get_fact_count()` returned 1 after the registration
  transaction was accepted.

To redeploy: open GenLayer Studio and create a new contract file with
the contents of `contracts/fact_anchor.py`. Keep the first line intact —
it pins the GenVM runner (`py-genlayer:1jb45aa8…`); unversioned `test` /
`latest` aliases are rejected by the network. Deploy (the constructor
takes no arguments — note the explicit `__init__` in the source: the
current SDK schema loader requires one, and it is also where the fact
id counter is initialized), then register a fact and call
`attest_fact(1)` from any account.

## Tests

The suite uses the official **genlayer-test** framework in **Direct
Mode** (in-process execution, mocked web/LLM, captured-validator
replay):

```bash
python3 -m venv .venv
.venv/bin/pip install "genlayer-test==0.29.2"
.venv/bin/python -m pytest tests/ -v
```

Current status: **14 tests, all passing** (verified locally 2026-12-09,
genlayer-test 0.29.2, genvm v0.2.12 runner). Coverage:

- registration with sequential ids, per-fact owner recording, and all
  view functions (`get_fact`, `get_value`, `get_fact_count`,
  `list_fact_ids_by_status`) returning the stored data;
- input validation: question/instruction length bounds, unknown mode,
  source count bounds, non-URL and duplicate sources, missing or
  negative NUMERIC tolerance, too-few and duplicate CATEGORICAL allowed
  values — all rejected deterministically;
- EXACT attestation: case-differing extractions normalized into one
  attested value with the full extraction trail stored, a 2-of-3
  majority attesting despite one dissenting source, a 1-1-1 split
  stored as `CONTESTED` with no value, plus `run_validator()`
  confirming the validator **agrees** with the leader under identical
  sources;
- a validator whose extractor reads the same sources differently
  **disagrees** (`run_validator()` returns `False`) — the equivalence
  rule itself is under test, not just the happy outcome;
- NUMERIC clustering: two values within tolerance attesting their
  median while a wild outlier is excluded; unparseable extractions
  counting as unreadable and a cluster tie resolving to `CONTESTED`;
- CATEGORICAL membership: capitalized answers canonicalized to the
  allowed spelling before voting; an off-menu answer diluting the
  majority into `CONTESTED` instead of disappearing;
- the refresh/dispute lifecycle: a refresh appending a second immutable
  reading while the first stays untouched; a dispute adding a source
  and re-attesting over the enlarged set; disputes rejected before any
  reading exists, with an already-attached URL, or with a malformed
  URL, without touching the fact;
- guards: attesting or reading unknown fact ids, unknown reading
  numbers, and unknown statuses are rejected.

Note: Direct Mode downloads the GenVM runner/SDK matching the
contract's pinned header on first run (cached under
`~/.cache/gltest-direct`). Pin genlayer-test 0.29.2 as above: newer
genlayer-test releases load a newer GenVM that currently fails to load
this runner pin with an "unexpected end of memory" error.

## Limitations

- Sources must be publicly fetchable pages or APIs; login-walled or
  JavaScript-heavy pages may render poorly, which shows up honestly as
  unreadable sources and `CONTESTED` readings rather than wrong values.
- Extraction quality is bounded by source quality: if every source
  copies the same wrong figure, the network attests the wrong figure —
  FactAnchor attests *what the sources publish*, with the trail to
  audit it, not ground truth.
- Strict-majority attestation is deliberately conservative: a fact
  whose sources legitimately publish at different cadences (a daily
  index next to a live ticker) will often read `CONTESTED`; choose
  sources and tolerances that match the fact's natural cadence.
- NUMERIC values are exact decimals at 10^6 scale; figures needing
  more fractional precision, or exponent notation, are rejected as
  unreadable rather than rounded silently.
