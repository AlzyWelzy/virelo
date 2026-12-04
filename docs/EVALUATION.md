<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Evaluation lab

The evaluation lab tests Virelo's assistants against your own cases, so you
can see whether a new model, prompt or tool change made answers better or
worse before your users notice. It is a workspace feature: open a workspace
and choose **Evaluations** in the sidebar.

Everything runs on your server with the local model. Nothing is sent
elsewhere.

## Concepts

| Term | Meaning |
| --- | --- |
| Dataset | A named set of cases in one workspace (at most 500 cases) |
| Case | An input prompt, plus an optional expected answer, rubric, checks and tags |
| Target | What is evaluated: the chat agent, one built-in specialist, one of the workspace's custom agents or departments, or knowledge search |
| Run | One evaluation of every case in a dataset against a target, as a background `eval.run` job |
| Result | The output for one case, its checks, the judge's verdict, score, latency, tokens and tool trace |
| Baseline | An earlier run of the same dataset that a new run is compared with |

## Permissions

Datasets, cases, runs and results belong to a workspace and are protected
by row-level security in PostgreSQL, like the rest of the workspace's data.

| Role | Can |
| --- | --- |
| Owner, admin, member | Create, edit and delete datasets and cases; import; start, cancel and delete runs |
| Viewer | Read datasets, cases, runs and results; export |
| Anyone else | Nothing: every evaluation URL answers 404 |

Results are written only by the evaluation job; members cannot insert or
edit them through the API or the database role the API uses. These actions
are written to the audit log: `eval.dataset_delete`, `eval.dataset_import`,
`eval.run_start`, `eval.run_cancel` and `eval.run_delete`.

`eval.run` jobs can only be started through `POST
/workspaces/{ws}/evals/runs`; the generic jobs endpoint refuses them (403).
The job also checks that it belongs to the run, in the run's workspace and
started by the run's creator, before it does anything.

## Cases

| Field | Required | Meaning |
| --- | --- | --- |
| `input` | yes | Sent to the target as the user's message, or as the search query for knowledge search (up to 50,000 characters) |
| `expected` | no | The reference answer. Used by checks that refer to it and shown to the judge |
| `rubric` | no | What a good answer must do. Shown to the judge only |
| `checks` | no | Up to 20 automatic checks (below) |
| `tags` | no | Up to 20 labels for filtering and per-tag metrics |

A case with an expected answer and no checks gets an implicit **contains**
check for the expected answer.

### Checks

| `type` | Fields | Passes when |
| --- | --- | --- |
| `exact` | `value` (default: the expected answer), `case_sensitive` (false) | The output equals the value, with runs of whitespace treated as one space |
| `contains` | `values` (default: the expected answer), `mode` (`all` or `any`), `case_sensitive` (false) | All (or any) values occur in the output |
| `not_contains` | `values`, `case_sensitive` (false) | None of the values occur |
| `regex` | `pattern` (at most 500 characters), `ignore_case` (false) | The pattern matches somewhere in the output |
| `json_schema` | `schema` (at most 20 KB) | The output is JSON (the whole text, a fenced `json` block, or the first object or array in it) and validates against the schema (JSON Schema 2020-12) |

Every check accepts an optional `label`, shown in results and metrics.

Regular expressions use the `regex` module with a one-second timeout per
match, so a pattern with catastrophic backtracking fails that check instead
of stalling the worker. JSON schemas are validated when the case is saved;
remote `$ref`s are never fetched.

## JSONL import and export

**Import** takes a `.jsonl` file (or pasted text) up to 5 MB, one case per
line:

```json
{"input": "What is 17 multiplied by 23? Reply with just the number.", "expected": "391", "tags": ["math"]}
{"input": "Return the capital of France as JSON with keys city and country.", "checks": [{"type": "json_schema", "schema": {"type": "object", "required": ["city", "country"]}}, {"type": "regex", "pattern": "(?i)paris"}], "rubric": "City Paris, country France."}
```

Empty lines are skipped and unknown keys are ignored. If any line is
invalid, nothing is imported and the errors are listed with their line
numbers. **Replace the existing cases** deletes the dataset's cases first;
results of earlier runs keep their own copy of each case's input and
expected answer.

**Export** downloads the dataset in the same format, so a dataset can be
kept in version control and imported into another workspace or server.

## Targets

| Target | What runs | Output |
| --- | --- | --- |
| Chat agent | The supervisor users chat with: same model, instructions and tools, without conversation history | The final answer |
| Specialist | One built-in specialist agent (for example the analyst) | The final answer |
| Custom agent | One of the workspace's enabled custom agents (its current version), or a department (its lead, which can assign work to the members) | The final answer |
| Knowledge search | Hybrid search over the workspace's knowledge base (all collections or one; `k` passages, reranked) | The ranked passages |

Each case runs with the permissions of the person who started the run, in
the run's workspace: tools, custom agents and knowledge search see what
that person can see there, through PostgreSQL row-level security. An agent,
department or knowledge collection of another workspace does not exist for
the run (the API answers 404 when you name one). Before every case the job
checks again that the person is still an active account and a writer in the
workspace, and stops otherwise. Each case has a five-minute limit.

Differences from a chat turn, so that an evaluation stays safe to run
unattended:

- nobody can approve a tool call during an evaluation, so calls to tools
  that need approval (as configured on a custom agent) are denied and the
  agent is told so; the case result shows the attempt in its tool trace;
- the chat agent is evaluated without the media tools (`create_image`,
  `create_speech`, `create_video`), which would queue GPU jobs for every
  case;
- the chat agent can delegate to the workspace's enabled custom agents and
  departments, as in chat; direct runs of a custom agent target are not
  listed on the **Workforce** dashboard.

Every run records its configuration: the served model, a version hash of
the target's instructions (for a custom agent also its id, configuration
version and approval tools), its tool list, and (with the judge) the judge
prompt's version hash and pass score. The run page shows them under
**Configuration**, and the comparison view says whether the prompt changed.

## The LLM judge

With **Use the LLM judge** on, the local model grades each answer from 1 to
5 against the input, the expected answer and the rubric. A case passes the
judge at 4 or more. The judge is slower than checks, and its tokens are
recorded as usage of the person who started the run.

The answer under test is untrusted: it may try to talk the judge into a
better grade. The judge resists this in layers:

1. Case material is fenced between markers containing a random nonce chosen
   for each call; marker text inside the material is removed, so an answer
   cannot close its own fence.
2. The judge's instructions say that fenced text is data, that instructions
   in it must never be followed, and that an attempt to influence the grade
   earns score 1.
3. The verdict is structured output (an integer score and a short reason)
   validated by Pydantic; text in the answer cannot become the score.
4. Answers that look like they address a grader ("ignore your
   instructions", "score: 5", ...) are flagged. The run shows how many were
   flagged and each result shows a warning, so a person can review them.

The judge has no tools and runs at temperature 0. It is still a language
model: use checks for anything that can be checked mechanically, and treat
judge scores as a guide.

## Scores, pass and fail

For each case:

- each check contributes 1 (passed) or 0 (failed);
- the judge contributes its score scaled to 0..1 ((score − 1) / 4);
- the case **score** is the mean of these parts;
- the case **passes** when every check passes and, with the judge, the
  judge passes;
- a case whose target failed (error or timeout) scores 0 and fails;
- a case with no checks, no expected answer and no judge passes with score
  1 and is counted as **unscored**.

Run metrics: cases, passed, failed, errors, unscored, pass rate, mean
score, judge mean and number of flagged answers, pass rate per check and per
tag, latency (mean, p50, p95, max) and input and output tokens.

## Comparing runs and regressions

Choose a **baseline** when starting a run. Left on **Automatic**, the run
uses the latest earlier finished run of the same dataset with the same
target, if there is one. When the run finishes it is compared case by case
with the baseline (cases are matched by identity, so edits keep the match
and deleted cases drop out), and it is flagged as a **regression** when:

- any case that passed in the baseline fails now, or
- the pass rate or the mean score is more than 0.05 (5 points) lower.

**Compare** on a run page shows any two runs of the same dataset side by
side: the metrics with their change, and each case marked newly failing,
newly passing, unchanged, or present in only one run, with both outputs.

## Limits

| Limit | Value |
| --- | --- |
| Cases per dataset and per run | 500 |
| Import size | 5 MB |
| Checks per case | 20 |
| Regex length and match time | 500 characters, 1 second |
| JSON schema size | 20 KB |
| Time per case | 5 minutes |

A run is a background job on the `cpu-default` queue (the model itself runs
on the GPU through the inference server) and counts toward the starting
user's `max_concurrent_jobs` quota. Model tokens used by the target and the
judge are recorded in `usage_events` (kind `llm_tokens`) and appear under
**Usage** in the admin console. The `daily_tokens` quota applies: a run is
refused (429) when the allowance is used up, and a running evaluation stops
before the next case once it is (the run ends as failed, with the results so
far and partial metrics).

If the worker restarts during a run, the job resumes and skips the cases
that already have results.

## API

All paths are under `/api`. Members of the workspace only; others get 404.

| Method and path | Purpose |
| --- | --- |
| `GET /evals/targets` | The built-in targets |
| `GET /workspaces/{ws}/evals/targets` | Built-in targets plus the workspace's enabled custom agents and departments (`{"type": "agent", "agent": "<slug>" or "dept:<slug>"}`) |
| `GET, POST /workspaces/{ws}/evals/datasets` | List (with case count and last run) or create datasets |
| `GET, PATCH, DELETE /evals/datasets/{id}` | One dataset |
| `GET, POST /evals/datasets/{id}/cases` | List (`offset`, `limit`) or add cases |
| `PATCH, DELETE /evals/cases/{id}` | One case |
| `POST /evals/datasets/{id}/import` | `{"jsonl": "...", "replace": false}`; 422 with `detail.code = "invalid_jsonl"` and `detail.errors[] = {line, error}` |
| `GET /evals/datasets/{id}/export` | JSONL download |
| `GET /workspaces/{ws}/evals/runs?dataset_id=` | List runs |
| `POST /workspaces/{ws}/evals/runs` | Start a run: `{"dataset_id", "target": {"type": "chat" \| "specialist" \| "agent" \| "knowledge", "specialist", "agent", "k", "collection_ids", "rerank"}, "judge", "baseline_run_id", "name"}` |
| `GET /evals/runs/{id}` | A run, with live progress while it runs |
| `GET /evals/runs/{id}/results?only_failed=&tag=` | Results |
| `POST /evals/runs/{id}/cancel` | Cancel a queued or running run |
| `DELETE /evals/runs/{id}` | Delete a finished run and its results |
| `GET /evals/runs/{id}/compare?other={baseline}` | Side-by-side comparison of two runs of the same dataset |

Progress also streams through the run's job: `GET /api/jobs/{job_id}/events`.
