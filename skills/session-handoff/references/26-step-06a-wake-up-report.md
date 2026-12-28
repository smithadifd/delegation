### 6a. The wake-up report — the close through the question socket

After step 6's write-back, mirror, index and push gate, hand step 5b's banner,
a bounded summary and the full-close link to `wakeup_report.py`. This runs before
step 6b's ticket lifecycle write-back and step 7's conditional addendum.
The terminal banner and local report remain available regardless of delivery.

- Dry run: `python3 skills/session-handoff/wakeup_report.py render --input <report.json>`.
  Render sends nothing. With a declared adapter its content is the content the
  send path composes from the same live records. Never chain render and send.
- Write close: `python3 skills/session-handoff/wakeup_report.py send --input <report.json>`.
  A configured report with no outstanding questions still sends.
- Input JSON: string `banner`, `summary`, `mirror`; optional `askIds` list of
  existing transport ids. `--now-ms <N>` pins the report clock;
  `--continuation-root <dir>` selects the existing registration store (otherwise
  `LK_CONTINUATION_DIR`, then the home continuation directory). `stateDir` is
  refused by name; there is no transport-checkout CLI flag.
- Exit codes remain 0 rendered/delivered, 2 usage, 3 invalid input and 4 not
  delivered. Exit 4 never fails the close; send output carries `failsClose: false`.

`skills/_lib/question_socket.py` loads the existing `question-socket.json`
override declaration. The close maps existing ids through `checkpoint_question_id`
to `QuestionRef = {question_id, transport_id}` and passes the version-1 Report
with `banner`, `summary`, `full_close`, `now` and `questions`. It neither mints
nor writes question sinks. The two checkpoint read contracts stay unchanged;
this step adds no broker identity validation or new checkpoint scan.

**Fail closed without fallback.** With no adapter, read refuses, pending refuses,
report attempts zero sends, render has null content, and status has no channels.
Each names `no_transport_declared`: retain the question and its existing parked
row; record `question transport skipped (no_transport_declared)` and continue
other rows. Do not retry, mint a replacement, infer an answer or use an old
transport path. A missing, malformed or incomplete declared adapter refuses by
name too. It never falls back to the empty adapter or a sender.

**Read-only attachment checks live in the declared question-socket adapter.**
Its report composition and runner live beside the adapter, not in the close.
Its constructor receives home and environment from
the socket. Transport state and checkout overrides belong to that environment
(`HERALD_STATE_DIR`, `HERALD_REPO`), not this skill's config or report input.
No secret is resolved here and no secret value enters a socket record.
The adapter checks the existing six required environment names before spawning;
an unconfigured report attempts zero sends and names what is absent.
Declaring or arming an adapter on a live machine is a separate supervised change.

The adapter's shared render/send composition preserves the current message bytes:
600-character summary, five action rows (a note control costs a second row),
bounded question and skipped-question tails, the full-close link, visible clamping
and counted elisions. Malformed ids, absent/symlinked/unreadable/malformed records,
answered or expired questions, malformed expiry and over-budget controls are
named skips. A missing transport record is `no-record`, even when its question
reference exists. An answer arriving before composition removes that control.
The adapter never marks an answer, creates a sink directory or mints anything.

Existing control identity, first-answer-wins semantics, dead-by wording, the
freshness warning and the never-edited warning remain intact. A later answer can
leave this report looking live; the warning says so. This does not grant an answer
new authority: a note cannot authorize an act and a tap cannot merge or deploy.

**Failure and concurrent writers.** Native transport code owns ask, answer and
pitch records; close only reads them. The socket retries every failed attempted
send once, including unknown outcomes. A zero-attempt refusal or unconfigured
result does not retry. Duplicate controls identify the same create-once answer;
a lost send response may produce a duplicate report. A fresh close can resend;
there is no cross-invocation send-once guarantee. Failures and omissions remain
visible in Delivery's `log`, `skipped` and `elisions`; they never fail the close.

**Delivery stamping is separate from sending.** `delivery.py` always selects
local output; `wakeup_report` config selects question status and the mirror config
selects Desktop. Explicit channel selections are filtered from adapter-owned
status. Configured presence stamps retain their existing bytes, but a presence
stamp is compatibility reporting, **not a send receipt**. Status calls no sender.
The bounded pending delivery region, cutover guard and ledger dual-write remain
unchanged. Run the existing close delivery invocation, with the `report_dir`
that `harness_paths.py` printed.
No `report_dir` in the `harness_paths.py` print means stop and show its stderr reason, never the default folder.

```
python3 skills/session-handoff/delivery.py --stage1 <stage1-file> [--paste-block <paste-block-file>] --report-dir <printed report_dir> --wakeup-body <step 5b banner> --date <YYYY-MM-DD> --session <N> [--scratch <this session's scratch dir>]
```

After the stamp lands, the existing `session.closed` dual-write uses `--db` or
`LEDGER_DB`, within `CLOSE_LEDGER_DEADLINE_SECONDS` (default 3). It creates no DB.
A refusal is STOP-AND-REPORT for the ledger half only; keep the markdown close.

Verification: `python3 -m pytest skills/session-handoff/tests/test_wakeup_report.py
skills/session-handoff/tests/test_delivery.py`. The offline runner smoke is
`node --experimental-strip-types skills/session-handoff/tests/wakeup_report_runner_smoke.mjs`
with a supplied adapter checkout; fetch and environment are synthetic.
