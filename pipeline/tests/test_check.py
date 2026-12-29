"""The second pass over factors, with a fake HTTP client: no Ollama, network or data directory."""

import json

import httpx
import pytest
from typer.testing import CliRunner

from noted import check, db
from noted.cli import app
from noted.evaluate import score_factors, score_one, summarise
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


def test_the_check_has_its_own_clarified_definitions_and_leaves_the_vocabulary_alone():
    client = Client(YES)
    check.check_factor(MODEL, TEXT, {**FIRST, "factor": "no_advantage"}, client)
    user = client.bodies[0]["messages"][1]["content"]
    assert check.CHECK_VERSION == 4
    assert "Keeping a position" in user and "Keeping a position" not in FACTORS["no_advantage"]
    assert set(check.CLARIFIED) <= set(FACTORS)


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


def test_the_gold_scorer_still_counts_the_same_way():
    gold = {"id": 1, "incident_type": "collision", "outcome": "penalty", "penalties": [],
            "factors": ["first_lap", "dangerous"], "factors_optional": ["sporting_consequence"]}
    row = score_one(gold, {"factors": [FIRST, LOST, {"factor": "mitigation"}]}, [], 0.0, False)
    assert (row.factor_tp, row.factor_fp, row.factor_fn) == (1, 1, 1)
    assert summarise([row])["factor_precision"] == 0.5


def test_factor_scores_before_and_after(con):
    check.run(con, MODEL, [1, 2], Client(YES, NO))
    labels = [
        {"id": 1, "factors": ["first_lap", "dangerous"], "factors_optional": []},
        {"id": 2, "factors": [], "factors_optional": []},
        {"id": 99, "factors": ["first_lap"]},
    ]
    out = score_factors(labels, *check.results(con, MODEL, [r["id"] for r in labels]))
    assert (out["rulings"], out["missing"], out["unchecked"]) == (2, [99], 0)
    assert out["before"] == {"tp": 1, "fp": 1, "fn": 1, "precision": 0.5, "recall": 0.5, "f1": 0.5}
    assert out["after"] == {"tp": 1, "fp": 0, "fn": 1, "precision": 1.0, "recall": 0.5, "f1": 0.67}


def test_the_commands(con, tmp_path, monkeypatch):
    path = tmp_path / "work.sqlite"
    con.close()
    client = Client(YES, NO)
    client.close = lambda: None
    monkeypatch.setattr(httpx, "Client", lambda **_: client)
    monkeypatch.setattr("noted.extract.unload", lambda model: None)
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"rulings": [{"id": 1, "factors": ["first_lap"]}]}))
    ran = CliRunner().invoke(app, ["check", "--labels", str(labels), "--db", str(path)])
    assert ran.exit_code == 0, ran.output
    assert "1 rejected" in ran.output
    scored = CliRunner().invoke(app, ["score-factors", "--labels", str(labels), "--db", str(path)])
    assert scored.exit_code == 0, scored.output
    assert "precision" in scored.output and "0.5" in scored.output and "1.0" in scored.output
    assert CliRunner().invoke(app, ["check", "--db", str(path)]).exit_code != 0
    assert CliRunner().invoke(app, ["check", "--only", "1", "--db", str(tmp_path / "no.sqlite")]).exit_code != 0
    assert not (tmp_path / "no.sqlite").exists()


def test_every_reader_sees_checked_factors_and_the_brief_hash_agrees(con, tmp_path, monkeypatch):
    from noted import explain, precedent, site

    con.execute("UPDATE documents SET title = 'Doc 1 - Infringement - Car 1 - Causing a collision', "
                "published_at = '2026-01-01T12:00'")
    con.commit()
    extracted = [tuple(r) for r in con.execute("SELECT result FROM extractions ORDER BY document_id")]
    check.run(con, MODEL, [1], Client(YES, NO))
    assert check.checked_results(con, MODEL) == {1: {"factors": [FIRST]}, 2: {"factors": []}}
    assert {i.id: i.factors for i in precedent.load(con)} == {1: {"first_lap"}, 2: set()}
    data = site.gather(con)
    assert data["extractions"][1]["factors"] == [FIRST]

    (tmp_path / "noted.sqlite").symlink_to(tmp_path / "work.sqlite")
    monkeypatch.setenv("NOTED_DATA", str(tmp_path))
    monkeypatch.setattr("noted.extract.unload", lambda model: None)
    seen = {}

    def write(model_input, chat):
        seen.setdefault("inputs", []).append(model_input)
        return explain.Brief("ok", "Car 1 hit Car 2 on the first lap.", 1)

    monkeypatch.setattr(explain, "write", write)
    monkeypatch.setattr(explain, "lint", lambda brief, source: [])  # the hash is what is under test
    ran = CliRunner().invoke(app, ["brief", "--only", "1"])
    assert ran.exit_code == 0, ran.output
    assert LOST["quote"] not in seen["inputs"][0].split("reasoning turns on:")[1]
    data = site.gather(con)
    incident = data["index"].by_id[1]
    assert site.brief_block(incident, data)  # empty when the brief was written from other quotes
    assert [tuple(r) for r in con.execute("SELECT result FROM extractions ORDER BY document_id")] == extracted


def test_the_check_command_takes_a_season_and_fails_when_a_factor_could_not_be_checked(con, tmp_path, monkeypatch):
    con.close()
    client = Client(YES, httpx.ConnectError("down"), NO)
    client.close = lambda: None
    monkeypatch.setattr(httpx, "Client", lambda **_: client)
    monkeypatch.setattr("noted.extract.unload", lambda model: None)
    args = ["check", "--db", str(tmp_path / "work.sqlite"), "--season"]
    assert CliRunner().invoke(app, [*args, "2026"]).exit_code == 1
    again = CliRunner().invoke(app, [*args, "2026"])
    assert again.exit_code == 0 and "1 factors checked, 1 rejected" in again.output
    none = CliRunner().invoke(app, [*args, "2019"])
    assert none.exit_code == 0 and "0 factors checked" in none.output
