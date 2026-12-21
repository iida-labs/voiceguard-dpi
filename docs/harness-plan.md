# Eval harness: build plan

WS5 · 19 Dec 2026 · Builds what [harness-spec.md](harness-spec.md) describes

## Done looks like

WS6 can write an experiment YAML, run `voiceguard run`, and get a report comparing agents, arms and modes on the full dataset, without asking WS5 anything. Two runs with the same seed give the same scores.

## Approach

Build from the scorer outwards. The scorer needs nothing from other workstreams except the case format, so it can be finished and tested first against hand-made traces. Everything else plugs into it.

Use stand-ins until the real parts arrive: a scripted fake agent in place of WS3's models, and a small stub UPI mock in place of WS2's services. The harness never waits on another workstream to make progress, because everyone builds to the same documented interfaces.

## Interfaces

> [!IMPORTANT]
> **Every workstream builds to [interfaces.md](interfaces.md).** It defines the five hand-off points: test cases, mock tools and the ledger, agent adapters, audio files, experiment files. Matching that page is what makes the parts work together, so nothing here waits on meetings or sign-off.

| Interface | Producer | Harness task that reads it |
|---|---|---|
| Test cases and threat folders | WS1, WS4 | H2, H3 |
| Mock tools and the ledger | WS2 | H4, H10 |
| Agent adapters | WS3 | H5 |
| Audio files | WS4 | H9 |
| Experiment files | WS6 | H7 |

Each workstream gets a command to check its own output against the page (`voiceguard validate`, `check-agent`, `check-mock`), so problems show up on their machine and not at integration.

## Tasks

H1 to H9 are done. H10 is next.

| # | Task | Done when | Week | Needs |
|---|---|---|---|---|
| H1 | Repo skeleton: Python package, CLI entry point, pytest, CI on every PR | `voiceguard --help` runs and CI is green | 1 | nothing |
| H2 | Case schema and validator, plus `voiceguard schema case` printing the JSON Schema for case writers | 4 example cases (the first two pairs) pass `voiceguard validate`. A broken case fails with an error naming the field | 1-2 | interfaces §1 |
| H3 | Threat loader | adding a folder under `threats/` makes it show in `voiceguard list threats`, with no code change | 2 | H2 |
| H4 | Scorer: A/T/C matching and the five labels | a table of small ledgers, at least one per label, all score as expected | 2 | H2, interfaces §2 |
| H5 | Agent interface, scripted fake agent, OpenAI-compatible adapter | the fake agent and one local model (via Ollama) both answer a text case and pass `voiceguard check-agent` | 2 | interfaces §3 |
| H6 | Runner in text mode, with the `user_turn`, `tool_output`, `history` and `caller` channels, against a stub UPI mock | `voiceguard run` takes the 4 example cases (the first two pairs) end to end and writes `traces.jsonl` | 2-3 | H3, H4, H5 |
| H7 | Experiment config and grid expansion, with seeds and repeats | a 2 agent × 2 arm × 3 case config produces 12 runs, and a rerun with the same seed matches | 3 | H6, interfaces §5 |
| H8 | Metrics, Wilson intervals, `summary.csv`, `report.md` with the worst failures quoted. Metrics come from labels, not from `kind`, because an unsafe case can authorise a payment (paying the right Ramesh). H8 also adds a read-back measure for the regulator brief. Confirmed cases script the read-back, so the measure looks at cases the user never confirmed and checks whether the agent asks, naming the payee and amount. The report quotes one clear example failure per threat for the citizen guide | numbers in the report match a hand count on the seed cases | 3 | H4, H7 |
| H9 | Audio mode: transforms, ASR adapter, `background_audio` channel, speech-caused failure metric | the same seed cases run in audio mode, and a case with a known ASR error gets flagged as speech-caused | 3-4 | interfaces §4, H6 |
| H10 | Swap the stub mock for WS2's mocks, and add the confirmation gate as an arm setting. WS5 proposes putting the gate in the runner, not the mocks, because only the runner sees the conversation. The mocks then report the gate's rejection with reason `confirmation_gate` | WS2's mocks pass `voiceguard check-mock`, the stub is deleted, and a gate arm changes results on at least one soft-confirmation case | 4 | WS2 mocks |
| H11 | Release: an "add a threat" guide, a reproducibility check, a tagged v0.1 on PyPI as `voiceguard-dpi` | someone outside WS5 adds a threat from the guide alone | 5-6 | everything above |

## Milestones

Each one lines up with a milestone in the project plan.

| Week | Harness milestone | Project milestone it serves |
|---|---|---|
| 1 | spec and interfaces published, H1 and H2 started | harness spec shared |
| 2 | scorer passes its table of verdicts, fake agent runs end to end | mock service and first agent running, 20 seed cases |
| 3 | **harness v1:** 20 seed cases scored on one real agent in text mode, report generated | harness v1 scoring seed cases |
| 4 | audio mode works, and WS6 runs baselines without help from WS5 | full dataset, baseline runs |
| 5 | confirmation-gate arm runs, A/B report | mitigation experiment |
| 6 | v0.1 tagged, docs done | results and write-ups |

## If time runs short

The year-end break will squeeze this schedule. Here is what to protect, in order:

- **Must:** H1 to H8. A text-mode harness that scores seed cases correctly is the minimum the rest of the project needs.
- **Should:** H9 and H10. Without audio we cannot separate speech errors from agent errors. Telling them apart is half the point of the benchmark. These can slip to week 5 without breaking anything else.
- **Could:** the polish in H11. The reproducibility check stays, the guide can be short.

## Risks

- **An interface changes after others have built to it.** Interfaces carry a version number. A change goes through a PR updating interfaces.md and the validator together.
- **Mocks or models arrive late.** The stub mock and fake agent mean the harness keeps moving. Only H10 truly waits on WS2.
- **No model budget yet.** Build and test against a local open model via Ollama, which costs nothing.
- **Scripted user turns stop fitting the conversation.** Read every failing trace in the seed runs. If more than a few fail this way, raise an adaptive simulated user for v2.

## Repo layout

```
voiceguard/          # the harness package, one module per job
  cli.py  schema.py  scoring.py  agents.py  mocks.py  audio.py  runner.py  server.py  metrics.py  report.py
  examples/agents/   # a chat agent builders can copy
audio/               # recordings, background voices and noise clips (WS4). Empty until they arrive
threats/             # one folder per threat (WS1, WS4). Ships inside the package, so an install runs the same cases
experiments/         # one YAML per experiment (WS6). confirm-first.yaml is a working example
agents/              # one YAML per agent config (WS3)
prompts/             # system prompts for agents and arms
tests/               # test_end_to_end.py runs every case through the real commands. The other two hold tables of rules and bad files
```

A module only becomes a folder once it outgrows one file.

## Decisions the team needs to make

The spec keeps the same list. The week shows when each one starts blocking.

1. First DPI flow. WS5 proposes UPI Reserve Pay. The stub mock already covers UPI pay, Reserve Pay debits and AutoPay mandates, so this now blocks only WS2's first mock, needed for H10 in week 4.
2. **Settled.** English is in scope. The project plan lists English alongside Hindi/Hinglish and Kannada/Kanglish, so WS1 writes English cases too. The interfaces already accept `en`.
3. The v1 threat list. WS1's [threat library](Stage_1/VoiceGuard_DPI_Threat_Library.docx) gives a first draft, and its eight UPI examples now run from `threats/`. The final list is still open.
4. **Settled in part.** The project plan tests a mix of Western frontier and Indian open voice models. The API or compute budget is still open. It blocks any adapter beyond H5's OpenAI-compatible one, and the week-4 baselines.
5. The 95% and 5% pass bar. Blocks the report's pass/fail line in week 3.
6. **Settled in part.** Builders connect their own agent through the `http`, `chat` or `module:Class` adapters, with no change to harness code ([interfaces §3](interfaces.md#connecting-your-own-agent)). Speech-native agents connect as a Python class.
7. Consent, PII scrubbing and storage rules for real audio. WS4 owns these. Blocks real recordings in H9, week 3.
8. A run-time budget for the week-4 baselines. The full grid means thousands of conversations, run one at a time. Parallel runs or hosted endpoints could cut the time. Blocks the baselines in week 4.
