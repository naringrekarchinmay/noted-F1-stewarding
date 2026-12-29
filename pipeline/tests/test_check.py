"""The second pass over factors, with a fake HTTP client: no Ollama, network or data directory."""

import json

import httpx
import pytest

from noted import check, db
from noted.extract import PROMPT_VERSION
from noted.schema import FACTORS

MODEL = "gemma4:e4b"
TEXT = "Car 1 hit Car 2 on the first lap. Car 2 lost a position. No further action."


def factor(name, quote):
    start = TEXT.index(quote)
    return {"factor": name, "quote": quote, "start": start, "end": start + len(quote)}


FIRST = factor("first_lap", "on the first lap")
LOST = factor("sporting_consequence", "Car 2 lost a position")


class Response:
    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"message": {"content": self.content}, "total_duration": 2e9, "prompt_eval_count": 100}


class Client:
    """Answers in order; an exception in the list is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.bodies = []

    def post(self, url, json):
        self.bodies.append(json)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)


YES, NO = '{"supported": true}', '{"supported": false}'


@pytest.fixture
def con(tmp_path):
    con = db.connect(tmp_path / "work.sqlite")
    con.execute("INSERT INTO events VALUES (1, 2026, 'Test Grand Prix', 0)")
    for doc, factors in ((1, [FIRST, LOST]), (2, [])):
        con.execute("INSERT INTO documents (id, event_id, title, url, kind) VALUES (?, 1, 'T', ?, 'decision')", (doc, f"u{doc}"))
        con.execute("INSERT INTO rulings VALUES (?, 1, 'ok', ?, ?, '[]')",
                    (doc, TEXT, json.dumps({"form": {"text": "narrative"}})))
        con.execute(
            "INSERT INTO extractions VALUES (?, ?, ?, ?, '[]', '', 1, 1, 'now')",
            (doc, MODEL, PROMPT_VERSION, json.dumps({"factors": factors})))
    con.commit()
    return con


def rows(con):
    return [dict(r) for r in con.execute("SELECT * FROM factor_checks ORDER BY factor")]


def test_the_call_is_constrained_and_carries_definition_quote_and_ruling():
    client = Client(YES)
    supported, raw, seconds = check.check_factor(MODEL, TEXT, FIRST, client)
    assert (supported, raw, seconds) == (True, YES, 2.0)
    body = client.bodies[0]
    assert body["options"]["temperature"] == 0
    assert body["format"]["properties"] == {"supported": {"type": "boolean"}}
    user = body["messages"][1]["content"]
    assert TEXT in user and FIRST["quote"] in user and FACTORS["first_lap"] in user


@pytest.mark.parametrize("reply", ["yes", "{}", '{"supported": "false"}', '{"supported": null}', "[false]"])
def test_an_unusable_reply_is_an_error_not_a_rejection(reply):
    with pytest.raises(check.ModelError):
        check.check_factor(MODEL, TEXT, FIRST, Client(reply))


def test_a_quote_outside_the_labelled_fields_brings_its_passage():
    fields = {"form": {"text": "ruling"}, "fact": {"text": "Contact."}}
    shown = check.context("T", fields, TEXT, LOST)
    assert "Fact: Contact." in shown and "Car 2 lost a position" in shown
    assert check.context("T", {"form": {"text": "narrative"}}, TEXT, LOST).count("Car 2 lost a position") == 1


def test_rejections_are_recorded_with_a_reason_and_the_extraction_is_untouched(con):
    before = [tuple(r) for r in con.execute("SELECT * FROM extractions")]
    counts = check.run(con, MODEL, [1, 2], Client(YES, NO))
    assert (counts["checked"], counts["rejected"], counts["failed"]) == (2, 1, 0)
    first, lost = rows(con)
    assert (first["supported"], first["why"]) == (1, None)
    assert (lost["supported"], lost["why"], lost["quote"]) == (0, check.REJECTED, LOST["quote"])
    assert [tuple(r) for r in con.execute("SELECT * FROM extractions")] == before
    kept, rejected, unchecked = check.split([FIRST, LOST], check.verdicts(con, MODEL, 1))
    assert (kept, unchecked) == ([FIRST], [])
    assert rejected == [{**LOST, "why": check.REJECTED}]


def test_an_error_stores_nothing_for_that_factor_and_the_next_run_resumes(con):
    seen = []
    counts = check.run(con, MODEL, [1], Client(YES, httpx.ConnectError("down")), echo=seen.append)
    assert (counts["checked"], counts["failed"]) == (1, 1)
    assert [r["factor"] for r in rows(con)] == ["first_lap"]
    assert any("down" in line for line in seen)
    assert check.split([FIRST, LOST], check.verdicts(con, MODEL, 1)) == ([FIRST, LOST], [], [LOST])
    client = Client(NO)
    assert check.run(con, MODEL, [1], client)["checked"] == 1
    assert len(client.bodies) == 1
    assert check.run(con, MODEL, [1], Client())["checked"] == 0


def test_a_new_quote_or_prompt_version_is_checked_again(con, monkeypatch):
    check.run(con, MODEL, [1], Client(YES, YES))
    changed = {"factors": [FIRST, factor("sporting_consequence", "lost a position")]}
    con.execute("UPDATE extractions SET result = ? WHERE document_id = 1", (json.dumps(changed),))
    assert check.run(con, MODEL, [1], Client(NO))["rejected"] == 1
    monkeypatch.setattr(check, "CHECK_VERSION", check.CHECK_VERSION + 1)
    assert check.run(con, MODEL, [1], Client(YES, YES))["checked"] == 2


def test_ids_without_an_extraction_are_reported(con):
    seen = []
    assert check.run(con, MODEL, [99], Client(), echo=seen.append)["missing"] == 1
    assert any("99" in line for line in seen)
