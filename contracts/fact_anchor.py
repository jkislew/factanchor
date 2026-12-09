# v0.2.17
# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
r"""
FactAnchor — a multi-source public-fact attestation registry for GenLayer.

A *fact* is a registered question about the public web: an extraction
instruction ("the spot price of gold in USD per troy ounce"), 2-5
independent public source URLs, and an equivalence mode declared up
front. Anyone can then trigger an *attestation*: GenLayer validators
independently fetch every source, extract the requested value from each
one with an LLM, and a deterministic gate decides what — if anything —
the network attests:

  * EXACT      — the normalized extracted strings must agree; the value
                 extracted by a strict majority of readable sources is
                 attested.
  * NUMERIC    — extracted decimal numbers are clustered: values within
                 the fact's declared tolerance of each other agree; the
                 largest cluster wins if it holds a strict majority of
                 readable sources, and its median is attested.
  * CATEGORICAL— extracted values must be members of a declared allowed
                 set; the member extracted by a strict majority of
                 readable sources is attested.

If no value wins a strict majority, the reading is CONTESTED and no
value is attested — the registry never papers over disagreement between
sources. Every attestation appends an immutable, versioned *reading*
(per-source extracted values included) so consumers can audit how a
value was produced and watch it change over time: `attest_fact` doubles
as the refresh path, and `dispute_fact` forces a re-attestation with
one additional independent source.

Consensus is reached with a custom equivalence rule (see
`_evaluate_fact`): a validator accepts the leader's reading only if its
own independent extraction produces the identical per-source extracted
values AND the identical gate-derived outcome (status + attested
value). The attested value itself is never taken from the LLM's say-so:
the deterministic gate derives it from the agreed per-source values —
the LLM proposes extractions; arithmetic disposes.

The latest attested value is stored on-chain, so other builders consume
it with a plain view call (`get_value`): price and rate feeds for
testnet markets, parametric triggers keyed to a published index,
dashboards and bots that need "what does the public web currently say
X is?" answered by a network instead of one scraper — with the
per-source audit trail attached when the answer is disputed.

State machine
-------------
Fact:    REGISTERED -> ATTESTED | CONTESTED (after each attestation;
         the fact's status always mirrors its latest reading)
Reading: appended by attest_fact (refresh) or dispute_fact (which also
         grows the source set, capped at 7 sources); readings are
         immutable once written.

Only deterministic code writes values or state. The LLM extracts
per-source values; validators verify them against independently fetched
sources; the gate and the state machine apply the outcome.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from genlayer import *
import genlayer.gl as gl


# ---------------------------------------------------------------------------
# Storage records. Enum-like values are stored as plain strings because Enum
# payloads are not natively encoded in GenVM storage.
# ---------------------------------------------------------------------------

@allow_storage
@dataclass
class Fact:
    owner: str            # hex address of the registering party
    question: str         # what the fact asks, in plain language
    instruction: str      # exactly what value to extract from each source
    sources_json: str     # JSON list of source URLs (grows on dispute)
    mode: str             # EXACT | NUMERIC | CATEGORICAL
    tolerance: str        # decimal string, NUMERIC mode only ("" otherwise)
    allowed_json: str     # JSON list of allowed values, CATEGORICAL only
    status: str           # REGISTERED | ATTESTED | CONTESTED
    value: str            # latest attested value ("" unless ATTESTED)
    agreeing: u256        # sources agreeing with the latest attested value
    readable: u256        # sources readable in the latest reading
    readings: u256        # number of readings appended so far
    disputes: u256        # number of disputes filed so far
    created_at: str       # ISO date the fact was registered


@allow_storage
@dataclass
class Reading:
    fact_id: u256         # the fact this reading belongs to
    number: u256          # 1-based reading number within the fact
    status: str           # ATTESTED | CONTESTED
    value: str            # attested value ("" when CONTESTED)
    agreeing: u256        # sources that produced the attested value
    readable: u256        # sources that could be read at all
    extractions_json: str # JSON list of {"url", "value"} (audit trail)
    created_at: str       # ISO date the reading was taken


# Fact / reading statuses
_FS_REGISTERED = "REGISTERED"
_FS_ATTESTED = "ATTESTED"
_FS_CONTESTED = "CONTESTED"

# Equivalence modes
_M_EXACT = "EXACT"
_M_NUMERIC = "NUMERIC"
_M_CATEGORICAL = "CATEGORICAL"
_MODES = (_M_EXACT, _M_NUMERIC, _M_CATEGORICAL)

_MIN_QUESTION_CHARS = 10
_MAX_QUESTION_CHARS = 300
_MIN_INSTRUCTION_CHARS = 5
_MAX_INSTRUCTION_CHARS = 300
_MIN_SOURCES = 2            # a single source can never be attested
_MAX_SOURCES = 5            # sources allowed at registration time
_MAX_COMBINED_SOURCES = 7   # sources allowed after disputes add more
_MAX_SOURCE_CHARS = 6000    # per page, keeps prompts bounded
_MAX_VALUE_CHARS = 120
_SCALE = 1_000_000          # NUMERIC values are handled as ints x 10^6


def _addr_str(addr) -> str:
    """
    Normalize any address representation (Address object, raw 20 bytes, or
    hex string) to the canonical checksummed hex form, so an address stored
    at registration time always matches the same party's sender address
    later.
    """
    if isinstance(addr, Address):
        return addr.as_hex
    return Address(addr).as_hex


def _parse_json_dict(raw) -> dict:
    """Defensively extract a JSON object from an LLM response (oracle-style)."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    first = raw.find("{")
    last = raw.rfind("}")
    if first == -1 or last == -1 or last < first:
        return {}
    try:
        parsed = json.loads(raw[first:last + 1])
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_str_list(raw_json: str) -> list:
    """Parse a JSON list argument the way the sibling contracts parse theirs."""
    parsed = _parse_json_dict('{"u": ' + raw_json + "}").get("u")
    return parsed if isinstance(parsed, list) else []


def _validate_url(url) -> str:
    """Basic deterministic URL shape check, shared by register and dispute."""
    if not isinstance(url, str):
        raise gl.vm.UserError("Sources must be http(s) URLs.")
    cleaned = url.strip()
    if not (
        cleaned.startswith("https://") or cleaned.startswith("http://")
    ):
        raise gl.vm.UserError("Sources must be http(s) URLs.")
    if len(cleaned) <= len("https://") or " " in cleaned:
        raise gl.vm.UserError("Sources must be http(s) URLs.")
    return cleaned


def _norm_text(value) -> str:
    """
    Deterministic normalization for EXACT / CATEGORICAL comparisons:
    trim, lowercase, collapse internal whitespace. Applied identically by
    the leader and every validator, after the LLM extraction, so two
    nodes that extracted the same fact from the same page normalize it
    to the same string even if their raw wording differed in case or
    spacing.
    """
    return " ".join(str(value).split()).lower()


def _to_scaled(raw) -> int | None:
    """
    Parse a plain decimal string ("43250.5", "-3", "0.000001") into an
    integer scaled by 10^6, using string manipulation only — no floats,
    so the result is bit-identical on every node. Returns None when the
    string is not a plain decimal (thousands separators, units, exponent
    notation and multiple dots are all rejected; the extraction prompt
    requires this exact format).
    """
    s = str(raw).strip()
    if not s:
        return None
    negative = False
    if s[0] in "+-":
        negative = s[0] == "-"
        s = s[1:]
    if not s or s.count(".") > 1:
        return None
    if "." in s:
        whole, frac = s.split(".")
    else:
        whole, frac = s, ""
    if whole == "":
        whole = "0"
    if not whole.isdigit() or (frac != "" and not frac.isdigit()):
        return None
    if len(frac) > 6:
        # More precision than the scale keeps: only acceptable when the
        # discarded digits are all zeros, otherwise the value is not
        # representable exactly and must not enter a tolerance cluster.
        if any(ch != "0" for ch in frac[6:]):
            return None
        frac = frac[:6]
    frac = frac.ljust(6, "0")
    scaled = int(whole) * _SCALE + int(frac)
    return -scaled if negative else scaled


def _from_scaled(scaled: int) -> str:
    """Format a scaled integer back into a plain decimal string."""
    negative = scaled < 0
    scaled = abs(scaled)
    whole, frac = divmod(scaled, _SCALE)
    frac_str = str(frac).rjust(6, "0").rstrip("0")
    out = str(whole) + ("." + frac_str if frac_str else "")
    return ("-" if negative else "") + out


def _aggregate(extractions: list, mode: str, tolerance: str,
               allowed: list) -> tuple:
    """
    The deterministic attestation gate. It runs identically inside the
    leader's and every validator's evaluation, over that node's own
    per-source extractions, so the outcome that enters consensus is a
    pure function of the extracted values — never of any value the LLM
    declares. Returns (status, attested_value, agreeing, readable).

    `extractions` is a list of {"url", "value"} where value is the
    normalized extracted string, or "" when the source could not be
    read or did not contain the value. `readable` counts sources with a
    non-empty value. A value is attested only when it is produced by a
    STRICT MAJORITY of readable sources:

      EXACT / CATEGORICAL — identical normalized values vote together
        (CATEGORICAL values outside the allowed set cast no vote but
        still count as readable, so off-menu answers dilute a false
        majority instead of disappearing).
      NUMERIC — values are clustered greedily in ascending order: a
        cluster is the maximal run of values each within `tolerance`
        of the cluster's smallest value; the largest cluster wins and
        its median is attested. A tie between clusters attests nothing.
    """
    values = [str(e.get("value", "")) for e in extractions]
    readable_values = [v for v in values if v != ""]
    readable = len(readable_values)
    if readable == 0:
        return _FS_CONTESTED, "", 0, 0

    if mode == _M_NUMERIC:
        tol = _to_scaled(tolerance)
        if tol is None or tol < 0:
            tol = 0
        scaled = []
        for v in readable_values:
            parsed = _to_scaled(v)
            if parsed is not None:
                scaled.append(parsed)
        if not scaled:
            return _FS_CONTESTED, "", 0, readable
        scaled.sort()
        best_cluster: list = []
        i = 0
        tied = False
        while i < len(scaled):
            j = i
            while j < len(scaled) and scaled[j] - scaled[i] <= tol:
                j += 1
            cluster = scaled[i:j]
            if len(cluster) > len(best_cluster):
                best_cluster = cluster
                tied = False
            elif len(cluster) == len(best_cluster) and cluster != best_cluster:
                tied = True
            i = j
        if tied or len(best_cluster) * 2 <= readable:
            return _FS_CONTESTED, "", len(best_cluster), readable
        median = best_cluster[len(best_cluster) // 2]
        return _FS_ATTESTED, _from_scaled(median), len(best_cluster), readable

    # EXACT and CATEGORICAL share the identical-value majority rule.
    allowed_keys = {_norm_text(a) for a in allowed}
    counts: dict = {}
    for v in readable_values:
        if mode == _M_CATEGORICAL and _norm_text(v) not in allowed_keys:
            continue  # off-menu answer: readable, but casts no vote
        counts[v] = counts.get(v, 0) + 1
    if not counts:
        return _FS_CONTESTED, "", 0, readable
    top = max(counts.values())
    winners = [v for v, c in counts.items() if c == top]
    if len(winners) != 1 or top * 2 <= readable:
        return _FS_CONTESTED, "", top, readable
    return _FS_ATTESTED, winners[0], top, readable


def _extraction_map(extractions: list) -> dict:
    """{url: normalized value} — the per-source facts consensus pins."""
    return {str(e.get("url")): str(e.get("value", "")) for e in extractions}


def _today_iso() -> str:
    return datetime.now().astimezone().date().isoformat()


class FactAnchor(gl.Contract):
    # Persistent storage fields
    facts: TreeMap[str, Fact]
    readings: TreeMap[str, Reading]  # keyed "<fact_id>:<reading number>"
    next_id: u256  # id the next registered fact will receive (ids start at 1)

    def __init__(self) -> None:
        # No constructor arguments: one deployment hosts any number of
        # facts, registered afterwards via register_fact(). The explicit
        # __init__ is required by the current SDK schema loader.
        self.next_id = u256(1)

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    @gl.public.write
    def register_fact(
        self,
        question: str,
        instruction: str,
        sources_json: str,
        mode: str,
        tolerance: str,
        allowed_json: str,
    ) -> u256:
        """
        Register a public fact: a question (10-300 chars), an extraction
        instruction (5-300 chars) saying exactly what value to pull from
        each source, 2-5 public source URLs (JSON list), and an
        equivalence mode — EXACT, NUMERIC (with `tolerance`, a plain
        decimal string in the value's own units) or CATEGORICAL (with
        `allowed_json`, a JSON list of 2-10 allowed values). The unused
        parameter for the chosen mode is ignored (pass ""). Returns the
        sequential fact id. The fact starts REGISTERED; anyone may then
        call attest_fact to take its first reading.
        """
        clean_question = question.strip() if isinstance(question, str) else ""
        if (
            len(clean_question) < _MIN_QUESTION_CHARS
            or len(clean_question) > _MAX_QUESTION_CHARS
        ):
            raise gl.vm.UserError(
                "Question must be between 10 and 300 characters."
            )
        clean_instruction = (
            instruction.strip() if isinstance(instruction, str) else ""
        )
        if (
            len(clean_instruction) < _MIN_INSTRUCTION_CHARS
            or len(clean_instruction) > _MAX_INSTRUCTION_CHARS
        ):
            raise gl.vm.UserError(
                "Instruction must be between 5 and 300 characters."
            )
        clean_mode = mode.strip().upper() if isinstance(mode, str) else ""
        if clean_mode not in _MODES:
            raise gl.vm.UserError(
                "Mode must be EXACT, NUMERIC or CATEGORICAL."
            )

        clean_tolerance = ""
        if clean_mode == _M_NUMERIC:
            tol = _to_scaled(tolerance)
            if tol is None or tol < 0:
                raise gl.vm.UserError(
                    "NUMERIC mode needs a non-negative decimal tolerance."
                )
            clean_tolerance = _from_scaled(tol)

        allowed: list = []
        if clean_mode == _M_CATEGORICAL:
            raw_allowed = _parse_str_list(allowed_json)
            if len(raw_allowed) < 2 or len(raw_allowed) > 10:
                raise gl.vm.UserError(
                    "CATEGORICAL mode needs 2 to 10 allowed values "
                    "as a JSON list."
                )
            for item in raw_allowed:
                if not isinstance(item, str) or not item.strip():
                    raise gl.vm.UserError(
                        "Allowed values must be non-empty strings."
                    )
                cleaned = item.strip()
                if cleaned in allowed:
                    raise gl.vm.UserError("Duplicate allowed value.")
                allowed.append(cleaned)

        raw_sources = _parse_str_list(sources_json)
        if len(raw_sources) < _MIN_SOURCES or len(raw_sources) > _MAX_SOURCES:
            raise gl.vm.UserError("Provide 2 to 5 source URLs as a JSON list.")
        sources = []
        for url in raw_sources:
            cleaned = _validate_url(url)
            if cleaned in sources:
                raise gl.vm.UserError("Duplicate source URL.")
            sources.append(cleaned)

        fact_id = int(self.next_id)
        self.facts[str(fact_id)] = Fact(
            owner=_addr_str(gl.message.sender_address),
            question=clean_question,
            instruction=clean_instruction,
            sources_json=json.dumps(sources),
            mode=clean_mode,
            tolerance=clean_tolerance,
            allowed_json=json.dumps(allowed),
            status=_FS_REGISTERED,
            value="",
            agreeing=u256(0),
            readable=u256(0),
            readings=u256(0),
            disputes=u256(0),
            created_at=_today_iso(),
        )
        self.next_id = u256(fact_id + 1)
        return u256(fact_id)

    # ------------------------------------------------------------------
    # Attestation, refresh and dispute
    # ------------------------------------------------------------------

    @gl.public.write
    def attest_fact(self, fact_id: u256) -> None:
        """
        Take a new reading of a registered fact: validators fetch every
        source, extract the value, and the gate attests the majority
        value (or records CONTESTED). This is both the first attestation
        and the refresh path — every call appends a new immutable
        reading and moves the fact's status/value to mirror it. Anyone
        may call this; the outcome depends only on the sources.
        """
        fact = self._get_fact(int(fact_id))
        self._append_reading(int(fact_id), fact)

    @gl.public.write
    def dispute_fact(self, fact_id: u256, extra_source_url: str) -> None:
        """
        Dispute a fact's latest reading by adding ONE new independent
        source URL (not already attached to the fact) and immediately
        re-attesting over the enlarged source set. The new reading may
        confirm or overturn the previous value. Sources are capped at
        7 per fact, which bounds disputes naturally; every dispute and
        its outcome stays in the reading history.
        """
        fact = self._get_fact(int(fact_id))
        if int(fact.readings) < 1:
            raise gl.vm.UserError(
                "Only facts with at least one reading can be disputed."
            )
        cleaned = _validate_url(extra_source_url)
        existing = json.loads(fact.sources_json)
        if cleaned in existing:
            raise gl.vm.UserError(
                "Dispute source must be a new URL "
                "not already attached to the fact."
            )
        if len(existing) + 1 > _MAX_COMBINED_SOURCES:
            raise gl.vm.UserError(
                "A fact can carry at most 7 sources after disputes."
            )
        fact.sources_json = json.dumps(existing + [cleaned])
        fact.disputes = u256(int(fact.disputes) + 1)
        self.facts[str(int(fact_id))] = fact
        self._append_reading(int(fact_id), fact)

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    @gl.public.view
    def get_fact(self, fact_id: u256) -> dict:
        f = self._get_fact(int(fact_id))
        return {
            "id": int(fact_id),
            "owner": f.owner,
            "question": f.question,
            "instruction": f.instruction,
            "sources": json.loads(f.sources_json),
            "mode": f.mode,
            "tolerance": f.tolerance,
            "allowed": json.loads(f.allowed_json),
            "status": f.status,
            "value": f.value,
            "agreeing": int(f.agreeing),
            "readable": int(f.readable),
            "readings": int(f.readings),
            "disputes": int(f.disputes),
            "created_at": f.created_at,
        }

    @gl.public.view
    def get_value(self, fact_id: u256) -> dict:
        """
        The one-call integration point for other builders: the latest
        attested value plus its status (ATTESTED / CONTESTED /
        REGISTERED), how many sources agreed out of how many were
        readable, and which reading produced it. `value` is "" unless
        the status is ATTESTED — consumers must check the status, which
        is the point: a contested fact has no value worth consuming.
        """
        f = self._get_fact(int(fact_id))
        return {
            "value": f.value,
            "status": f.status,
            "agreeing": int(f.agreeing),
            "readable": int(f.readable),
            "reading": int(f.readings),
            "mode": f.mode,
        }

    @gl.public.view
    def get_reading(self, fact_id: u256, number: u256) -> dict:
        """One immutable reading, with its per-source extraction trail."""
        self._get_fact(int(fact_id))
        key = str(int(fact_id)) + ":" + str(int(number))
        if key not in self.readings:
            raise gl.vm.UserError("Unknown reading number.")
        r = self.readings[key]
        return {
            "fact_id": int(r.fact_id),
            "number": int(r.number),
            "status": r.status,
            "value": r.value,
            "agreeing": int(r.agreeing),
            "readable": int(r.readable),
            "extractions": json.loads(r.extractions_json),
            "created_at": r.created_at,
        }

    @gl.public.view
    def get_fact_count(self) -> u256:
        return u256(int(self.next_id) - 1)

    @gl.public.view
    def list_fact_ids_by_status(self, status: str) -> list[str]:
        """All fact ids (as strings, in registration order) with `status`."""
        if status not in (_FS_REGISTERED, _FS_ATTESTED, _FS_CONTESTED):
            raise gl.vm.UserError("Unknown fact status.")
        ids = []
        for fact_id in range(1, int(self.next_id)):
            if self.facts[str(fact_id)].status == status:
                ids.append(str(fact_id))
        return ids

    # ------------------------------------------------------------------
    # Internal helpers (deterministic)
    # ------------------------------------------------------------------

    def _get_fact(self, fact_id: int) -> Fact:
        if str(fact_id) not in self.facts:
            raise gl.vm.UserError("Unknown fact id.")
        return self.facts[str(fact_id)]

    def _append_reading(self, fact_id: int, fact: Fact) -> None:
        """Run consensus over the fact's sources and store the reading."""
        sources = json.loads(fact.sources_json)
        allowed = json.loads(fact.allowed_json)
        result = _parse_json_dict(
            self._evaluate_fact(fact, sources, allowed)
        )
        extractions = result.get("extractions")
        if not isinstance(extractions, list) or not extractions:
            # Defensive fallback: a malformed evaluation counts every
            # source as unreadable, which the gate maps to CONTESTED.
            extractions = [
                {"url": url, "value": ""} for url in sources
            ]
        status, value, agreeing, readable = _aggregate(
            extractions, fact.mode, fact.tolerance, allowed
        )
        number = int(fact.readings) + 1
        self.readings[str(fact_id) + ":" + str(number)] = Reading(
            fact_id=u256(fact_id),
            number=u256(number),
            status=status,
            value=value,
            agreeing=u256(agreeing),
            readable=u256(readable),
            extractions_json=json.dumps(extractions, sort_keys=True),
            created_at=_today_iso(),
        )
        fact.status = status
        fact.value = value
        fact.agreeing = u256(agreeing)
        fact.readable = u256(readable)
        fact.readings = u256(number)
        self.facts[str(fact_id)] = fact

    # ------------------------------------------------------------------
    # Non-deterministic core: value extraction under consensus
    # ------------------------------------------------------------------

    def _evaluate_fact(self, fact: Fact, sources: list, allowed: list) -> str:
        """
        Extract one fact's value from its sources.

        Equivalence rule (the heart of this primitive): the leader
        fetches every source and asks an LLM to extract the requested
        value from each one, in the mode's canonical format. Each
        validator *independently re-fetches and re-extracts*, and the
        leader's result is accepted only if:

          1. the per-source extracted values (URL -> normalized value)
             are identical, and
          2. the gate-derived outcomes (status + attested value) are
             identical.

        The gate (`_aggregate`) is applied to the extractions on both
        sides, so the attested value is a pure function of the agreed
        per-source values: an LLM that extracts faithfully but declares
        a different "answer" changes nothing, and a source set that
        genuinely disagrees produces CONTESTED on both sides alike.
        """

        def extract() -> str:
            pages = []
            for url in sources:
                try:
                    content = gl.nondet.web.render(url, mode="text") or ""
                except Exception:
                    content = ""
                pages.append(
                    "<source url=\"" + url + "\">\n"
                    + content[:_MAX_SOURCE_CHARS]
                    + "\n</source>"
                )

            if fact.mode == _M_NUMERIC:
                format_rule = (
                    "Return the value as a plain decimal string: digits "
                    "with '.' as the decimal separator, no thousands "
                    "separators, no currency symbols, no units "
                    "(e.g. \"43250.5\"). Convert the source's figure to "
                    "the unit the instruction names before returning it."
                )
            elif fact.mode == _M_CATEGORICAL:
                format_rule = (
                    "Return exactly one of these allowed values, copied "
                    "verbatim: " + json.dumps(allowed) + ". If the "
                    "source's answer matches none of them, return an "
                    "empty string."
                )
            else:
                format_rule = (
                    "Return the value as a short string exactly as the "
                    "source states it (a name, a date, a status), "
                    "trimmed of surrounding whitespace."
                )

            task = f"""
You are a data extraction worker for a public-fact attestation registry.
From EACH source below, extract the single value the instruction asks
for. Extract only what the source itself states; do not infer, average,
or combine sources.

### Fact
Question: {fact.question}
Extraction instruction: {fact.instruction}

### Format rule
{format_rule}
If a source does not contain the value, or could not be read, return an
empty string for that source.

### Sources fetched from the registered URLs
{chr(10).join(pages)}

### Output format (valid JSON only, no other text)
{{
    "values": [
        {{"url": "<source url>", "value": "<extracted value or empty>"}},
        {{"url": "<source url>", "value": ""}}
    ]
}}
"""
            parsed = _parse_json_dict(gl.nondet.exec_prompt(task))
            raw_values = parsed.get("values", [])
            by_url = {}
            if isinstance(raw_values, list):
                for entry in raw_values:
                    if isinstance(entry, dict) and "url" in entry:
                        by_url[str(entry.get("url"))] = entry

            extractions = []
            for url in sources:
                entry = by_url.get(url, {})
                raw = str(entry.get("value", ""))[:_MAX_VALUE_CHARS]
                if fact.mode == _M_NUMERIC:
                    # Keep only values that parse exactly; anything else
                    # (units, separators, prose) counts as unreadable on
                    # every node identically.
                    value = raw.strip()
                    if _to_scaled(value) is None:
                        value = ""
                elif fact.mode == _M_CATEGORICAL:
                    value = raw.strip()
                    allowed_by_norm = {
                        _norm_text(a): a for a in allowed
                    }
                    value = allowed_by_norm.get(_norm_text(value), value)
                else:
                    value = _norm_text(raw)
                extractions.append({"url": url, "value": value})
            status, value, agreeing, readable = _aggregate(
                extractions, fact.mode, fact.tolerance, allowed
            )
            return json.dumps(
                {
                    "status": status,
                    "value": value,
                    "agreeing": agreeing,
                    "readable": readable,
                    "extractions": extractions,
                },
                sort_keys=True,
            )

        def validator(leader_result: gl.vm.Result) -> bool:
            if not isinstance(leader_result, gl.vm.Return):
                return False
            leader = _parse_json_dict(leader_result.calldata)
            if not leader or "extractions" not in leader:
                return False
            try:
                mine = _parse_json_dict(extract())
            except Exception:
                return False
            if leader.get("status") != mine.get("status"):
                return False
            if leader.get("value") != mine.get("value"):
                return False
            leader_map = _extraction_map(leader.get("extractions", []))
            my_map = _extraction_map(mine.get("extractions", []))
            return leader_map == my_map

        return str(gl.vm.run_nondet_unsafe(extract, validator))
