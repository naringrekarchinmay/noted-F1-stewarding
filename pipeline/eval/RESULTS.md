# Extraction results

Gold set: 30 rulings from 2019, 2021, 2023 and 2026 (20 on-track incidents, 6 narratives),
labelled by Claude before any model ran, not yet checked by the user (`GOLD.md`). Scores are
provisional until it is.

## 2026-11-15, prompt version 2

M4, 16 GB, Ollama 0.35.1, temperature 0, `think: false`, `num_ctx` 8192 (largest prompt 3,314 tokens).

| | rules only | qwen3.5:9b | gemma4:e4b |
|---|---|---|---|
| Incident type | 25/30 | **27/30** | 26/30 |
| on-track | 16/20 | **18/20** | 17/20 |
| narratives | 2/6 | **4/6** | 3/6 |
| Outcome | 24/30 | **30/30** | **30/30** |
| Penalties exact | 29/30 | 29/30 | **30/30** |
| Factor precision | – | 0.42 | **0.58** |
| Factor recall | – | **0.78** | 0.66 |
| Factor F1 | – | 0.55 | **0.62** |
| Factor F1, on-track | – | 0.64 | **0.68** |
| Quotes not found (dropped) | – | 8/69 | **0/40** |
| Seconds per ruling | 0 | 13.6 | **7.0** |

Outcome and penalties are mostly rules: the model is used only for narrative documents,
which have no labelled Decision field.

**Choice: gemma4:e4b.** Better precision, no invented quotes, half the time per ruling, and it
is already installed. qwen finds more factors but tags many that are not there
(`regulation_interpretation`, `guideline_penalty` and `team_responsibility` on rulings that
say nothing of the kind).

**The open problem is factor precision.** About four in ten factors gemma reports are
wrong, though every one comes with a real quote: the quote exists but does not support the
label (a list of power unit parts tagged `no_advantage`). The next step is a check pass that
asks the model, per factor, whether the quote supports it, tuned on the 34 rulings outside
the gold set.

**Memory matters more than the model.** With Draw Things and Chrome open, swap filled and
both models dropped to about 2.5 tokens a second; closed, 17 tokens a second.

Reproduce:

```bash
uv run noted extract --model rules --set gold --force
uv run noted extract --model gemma4:e4b --set gold
uv run noted score --model rules --model qwen3.5:9b --model gemma4:e4b --detail
```

## 2026-12-29, factor check, development labels only

The second pass (`noted check`, `noted/check.py`) asks `gemma4:e4b`, one factor at a time, whether
the quote supports the label. Extraction is unchanged (prompt version 2). Scored on
`dev_labels.json`: 74 rulings, 72 required and 40 optional factors, labelled by Claude, not yet
checked by the user. **These are development numbers: the prompt was chosen on them. The gold result
is in the next section.**

Versions 2 to 4 each make one change to version 1 and were written down before any of them ran.
Version 5, the last, combines the two that removed the most false positives.

| Version | Change | TP | FP | Missed | Precision | Recall | F1 | s per factor |
|---|---|---|---|---|---|---|---|---|
| none | extraction only | 43 | 47 | 29 | 0.478 | 0.597 | 0.531 | n/a |
| 1 | first prompt, true or false | 41 | 13 | 31 | 0.759 | 0.569 | 0.651 | 1.2 |
| 2 | 1 plus a one-sentence reason before the verdict | 38 | 6 | 34 | 0.864 | 0.528 | 0.655 | 2.2 |
| 3 | 1 plus what does not count as the stewards' own consideration | 40 | 10 | 32 | 0.800 | 0.556 | 0.656 | 1.2 |
| **4** | 1 plus clarified definitions for six factors | **41** | **9** | **31** | **0.820** | **0.569** | **0.672** | **1.1** |
| 5 | 2 plus 4 | 38 | 6 | 34 | 0.864 | 0.528 | 0.655 | 2.2 |

The text each unchosen version appended to the version 1 system prompt. Versions 2 and 5 also put a
`reason` string before `supported` in the reply schema.

Versions 2 and 5:

> First give reason: one short sentence saying what the quoted words state and whether that is what the definition describes. Then give supported.

Version 3:

> A factor is a consideration the stewards themselves weigh. These are not enough on their own: the decision or outcome (such as taking no further action), an account of what a car, driver or team did, what a party said at the hearing without the stewards adopting it, or a finding that answers a different question from the factor's.

The choice is sensitive to single labels. With 1055 `right_to_corner` (a move on a straight) counted
as optional instead of required, version 2 would become eligible and win (38 TP, 6 FP).

**Choice: version 4.** The rule was fixed beforehand: highest precision among versions with recall
of at least 0.60, or, if extraction alone is below 0.60, losing no more than 0.06 against it.
Extraction alone is 43/72 = 0.597 (printed as 0.6), so the second branch applies and a version
needs 39 true positives. Versions 2 and 5 have 38.

| Version | tune34 TP/FP/missed | tune34 P, R | extra40 TP/FP/missed | extra40 P, R |
|---|---|---|---|---|
| none | 13/23/6 | 0.36, 0.68 | 30/24/23 | 0.56, 0.57 |
| 1 | 13/3/6 | 0.81, 0.68 | 28/10/25 | 0.74, 0.53 |
| 2 | 13/1/6 | 0.93, 0.68 | 25/5/28 | 0.83, 0.47 |
| 3 | 13/3/6 | 0.81, 0.68 | 27/7/26 | 0.79, 0.51 |
| 4 | 13/0/6 | 1.00, 0.68 | 28/9/25 | 0.76, 0.53 |
| 5 | 13/0/6 | 1.00, 0.68 | 25/6/28 | 0.81, 0.47 |

Version 4's lead over version 1 is four false positives, three of them in tune34, two of those from
one repeated wording. Its 1.00 on tune34 is not to be expected elsewhere.

Per factor, TP/FP/missed:

| Factor | none | v1 | v2 | v3 | v4 | v5 |
|---|---|---|---|---|---|---|
| benefit_of_doubt | 0/1/0 | 0/1/0 | 0/1/0 | 0/0/0 | 0/1/0 | 0/1/0 |
| conditions | 1/2/2 | 1/0/2 | 0/0/3 | 1/0/2 | 1/0/2 | 0/0/3 |
| dangerous | 1/1/3 | 1/0/3 | 1/0/3 | 1/0/3 | 1/0/3 | 1/0/3 |
| evasive_action | 4/0/1 | 4/0/1 | 4/0/1 | 4/0/1 | 4/0/1 | 4/0/1 |
| guideline_penalty | 7/6/1 | 7/2/1 | 7/0/1 | 7/2/1 | 7/2/1 | 7/1/1 |
| lasting_advantage | 0/14/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| minimal_impact | 2/8/3 | 2/2/3 | 2/1/3 | 2/2/3 | 2/0/3 | 2/0/3 |
| mitigation | 3/0/5 | 3/0/5 | 3/0/5 | 3/0/5 | 3/0/5 | 3/0/5 |
| no_advantage | 5/4/2 | 5/3/2 | 5/1/2 | 5/3/2 | 5/1/2 | 5/1/2 |
| no_one_to_blame | 5/3/0 | 5/3/0 | 5/2/0 | 5/2/0 | 5/3/0 | 5/2/0 |
| position_given_back | 1/0/0 | 1/0/0 | 1/0/0 | 1/0/0 | 1/0/0 | 1/0/0 |
| precedent | 2/0/6 | 2/0/6 | 2/0/6 | 2/0/6 | 2/0/6 | 2/0/6 |
| regulation_interpretation | 2/2/0 | 2/1/0 | 2/0/0 | 2/0/0 | 2/1/0 | 2/0/0 |
| right_to_corner | 6/4/0 | 4/0/2 | 2/0/4 | 3/0/3 | 4/0/2 | 2/0/4 |
| sporting_consequence | 1/0/2 | 1/0/2 | 1/0/2 | 1/0/2 | 1/0/2 | 1/0/2 |
| team_responsibility | 3/2/4 | 3/1/4 | 3/1/4 | 3/1/4 | 3/1/4 | 3/1/4 |

What version 4 still gets wrong:

- It keeps a quote that states the outcome or a neighbouring finding: "we took no further action"
  or "did not warrant a penalty" as `no_one_to_blame`, "retained its position" as `no_advantage`,
  a team correctly warning its driver as `team_responsibility`.
- It rejects a right factor when the one stored quote is weak (6377 `right_to_corner` quotes the
  blame, not the guideline passage). The check cannot pick a better quote.
- Recall is now limited by extraction: 29 of the 31 missed factors were never extracted.
- All 14 `lasting_advantage` claims were wrong and were rejected. With no true one in these labels,
  whether the check would keep a real one is untested.

Reproduce (on a copy of the database):

```bash
uv run noted check --labels eval/dev_labels.json --db <copy>.sqlite
uv run noted score-factors --labels eval/dev_labels.json --db <copy>.sqlite
```

Only the current `CHECK_VERSION` can be run this way; versions 1 to 3 and 5 were run from a
scratch script and are recorded only here.

## 2026-12-29, factor check on the gold set

Target, fixed before the run: factor precision at least 0.75 and recall at least 0.60. **Passed.**

One run, with check version 4 as committed (`f6e84e3`), on a copy of the database, after the prompt
had been chosen on the development labels. 30 rulings, 40 extracted factors checked, 14 rejected.

| | TP | FP | Missed | Precision | Recall | F1 |
|---|---|---|---|---|---|---|
| Extraction only | 21 | 15 | 11 | 0.58 | 0.66 | 0.62 |
| With the check | 21 | 4 | 11 | 0.84 | 0.66 | 0.74 |

The gold labels were written by Claude and are not yet checked by the user. The set is small: 25
factors are kept and scored, so one label moves precision by about 0.04. Factors marked optional
count neither way, which is why 40 checked factors with 14 rejected do not add up to these counts.

