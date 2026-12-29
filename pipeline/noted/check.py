"""Second pass over the extraction: does each factor's quote support its label?

verify() only proves a quote is in the document. Here the same local model is asked, one factor
at a time, whether the quote supports the factor. Verdicts go in their own table; the extraction
is never changed, so before and after can be compared and the pass undone by dropping the table.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timezone

import httpx

from .extract import PROMPT_VERSION, ModelError, call_model, document_input, find_quote
from .schema import FACTORS

# ---------------------------------------------------------------- the prompt

CHECK_VERSION = 4  # bump on any change to the prompt, schema or what the model is shown; see eval/RESULTS.md

SYSTEM = """You check one label on a decision of the FIA Formula 1 stewards.

You are given the ruling, one factor with its definition, and a quote from the ruling that was offered as evidence for the factor.

Answer supported: true only if the quoted words, read in the context of the ruling, state what the factor's definition describes. The quote being genuine, or being about the same incident, is not enough. Answer false if the quote is about something else, says the opposite, or if the factor would have to be guessed or inferred from facts the stewards did not give as a consideration."""

# Definitions the model misread, spelled out for this pass only: schema.FACTORS is part of the
# extraction prompt and stays as it is.
CLARIFIED = {
    "no_one_to_blame": "the stewards found that no driver was wholly or predominantly to blame for an incident. Taking no further action, or finding that one driver's conduct was not an offence, is not this",
    "no_advantage": "the stewards say that no sporting or competitive advantage was gained. Keeping a position, or being unable to avoid an incident, is not by itself this",
    "guideline_penalty": "the stewards say that the penalty, or the absence of one, is what the regulations or penalty guidelines fix for this offence. Citing a rule about what counts as an offence is not this",
    "team_responsibility": "an error by the team, or its failure to warn the driver, contributed to the incident. A team that warned its driver as it should is not this",
    "minimal_impact": "the effect on another car was small, or too small to amount to an offence. It is about another car, not about how carefully a driver behaved",
    "right_to_corner": "two cars fighting for a corner: which one had the right to it or to racing room under the Driving Standards Guidelines, including which was entitled to overtake or to be given room",
}

SCHEMA = {"type": "object", "properties": {"supported": {"type": "boolean"}}, "required": ["supported"]}

# The ruling comes first so consecutive factors of one ruling share the model's prompt cache.
QUESTION = """Ruling:
{document}

Factor: {factor}
Definition: {definition}
Quote: "{quote}"

Does the quote support this factor?"""

AROUND = 500  # characters either side, for a quote from outside the labelled fields

# ---------------------------------------------------------------- the call

REJECTED = "quote does not support the factor"


def context(title: str, fields: dict, text: str, factor: dict) -> str:
    """What the extraction step read, plus the passage around a quote it does not contain."""
    document = document_input(title, fields, text)
    if find_quote(document, factor["quote"]) is None:
        passage = text[max(0, factor["start"] - AROUND):factor["end"] + AROUND]
        document += f"\n\nPassage around the quote: {' '.join(passage.split())}"
    return document


def check_factor(model: str, document: str, factor: dict, client: httpx.Client | None = None) -> tuple[bool, str, float]:
    """Returns (supported, raw reply, seconds). Raises rather than guess a verdict."""
    question = QUESTION.format(
        document=document, factor=factor["factor"], definition=CLARIFIED.get(factor["factor"], FACTORS[factor["factor"]]),
        quote=" ".join(factor["quote"].split()),
    )
    parsed, raw, stats = call_model(model, question, client, system=SYSTEM, schema=SCHEMA)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("supported"), bool):
        raise ModelError(f"reply had no true/false verdict: {raw[:200]!r}")
    return parsed["supported"], raw, stats["seconds"]


# ---------------------------------------------------------------- storage

def verdicts(con, model: str, document_id: int) -> dict[tuple[str, str], bool]:
    return {
        (r["factor"], r["quote"]): bool(r["supported"]) for r in con.execute(
            "SELECT factor, quote, supported FROM factor_checks WHERE document_id = ? AND model = ? "
            "AND prompt_version = ? AND check_version = ?", (document_id, model, PROMPT_VERSION, CHECK_VERSION))
    }


def split(factors: list[dict], done: dict[tuple[str, str], bool]) -> tuple[list[dict], list[dict], list[dict]]:
    """(kept, rejected with a reason, unchecked). An unchecked factor is kept: only a verdict removes one."""
    kept, rejected, unchecked = [], [], []
    for f in factors:
        verdict = done.get((f["factor"], f["quote"]))
        if verdict is None:
            unchecked.append(f)
        if verdict is False:
            rejected.append({**f, "why": REJECTED})
        else:
            kept.append(f)
    return kept, rejected, unchecked


def checked_results(con, model: str) -> dict[int, dict]:
    """Every extraction's result without its rejected factors. What readers of factors use."""
    done: defaultdict[int, dict] = defaultdict(dict)
    for r in con.execute(
        "SELECT document_id, factor, quote, supported FROM factor_checks "
        "WHERE model = ? AND prompt_version = ? AND check_version = ?", (model, PROMPT_VERSION, CHECK_VERSION)
    ):
        done[r["document_id"]][(r["factor"], r["quote"])] = bool(r["supported"])
    out = {}
    for r in con.execute(
        "SELECT document_id, result FROM extractions WHERE model = ? AND prompt_version = ?", (model, PROMPT_VERSION)
    ):
        result = json.loads(r["result"])
        result["factors"] = split(result.get("factors") or [], done.get(r["document_id"], {}))[0]
        out[r["document_id"]] = result
    return out


def _extracted(con, model: str, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {
        r["document_id"]: dict(r) for r in con.execute(
            "SELECT x.document_id, x.result, d.title, r.text, r.fields FROM extractions x "
            "JOIN documents d ON d.id = x.document_id JOIN rulings r ON r.document_id = d.id "
            f"WHERE x.model = ? AND x.prompt_version = ? AND x.document_id IN ({marks})",
            (model, PROMPT_VERSION, *ids))
    }


def results(con, model: str, ids: list[int]) -> tuple[dict[int, list[dict]], dict[int, dict]]:
    """Each extracted ruling's factors and its verdicts, for scoring."""
    rows = _extracted(con, model, ids)
    return (
        {i: json.loads(r["result"]).get("factors") or [] for i, r in rows.items()},
        {i: verdicts(con, model, i) for i in rows},
    )


def run(con, model: str, ids: list[int], client, echo=lambda line: None) -> Counter:
    """Check every factor not yet checked, committing each verdict, so a stopped run resumes."""
    rows = _extracted(con, model, ids)
    counts: Counter[str] = Counter()
    for document_id in dict.fromkeys(ids):
        row = rows.get(document_id)
        if row is None:
            counts["missing"] += 1
            echo(f"  {document_id}: no {model} extraction to check")
            continue
        todo = split(json.loads(row["result"]).get("factors") or [], verdicts(con, model, document_id))[2]
        for factor in todo:
            try:
                document = context(row["title"], json.loads(row["fields"] or "{}"), row["text"] or "", factor)
                supported, raw, seconds = check_factor(model, document, factor, client)
            except (ModelError, httpx.HTTPError) as exc:
                counts["failed"] += 1
                echo(f"  {document_id} {factor['factor']}: {exc}")
                continue
            con.execute(
                "INSERT OR REPLACE INTO factor_checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (document_id, model, PROMPT_VERSION, CHECK_VERSION, factor["factor"], factor["quote"],
                 int(supported), None if supported else REJECTED, raw, seconds,
                 datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            con.commit()
            counts["checked"] += 1
            counts["rejected"] += not supported
            counts["seconds"] += seconds
            echo(f"  {document_id} {factor['factor']}: {'supported' if supported else 'rejected'}, {seconds:.1f}s")
    return counts
