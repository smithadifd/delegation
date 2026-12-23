#!/usr/bin/env python3
"""Wave-card templating — the wave card renders from JSON through one
stdlib script instead of a per-close hand re-skin (BT4).

Normative sources:
  `<roadmaps>/wave-current.md` § Queue BT, row BT4 — a request at the § Session #242 close (2026-09-01) to
    template the card so it is never re-skinned by hand. The (GI)
    kickoff's own input (ac): "a `wave_card.py` in the session-handoff skill,
    stdlib, fed the same per-item JSON the CI-sweep/PR-count rails take plus
    the contract fields, one fixed token set/theme; saving ~5-10 min per
    close and one less hand-narrated surface." BT4's own contract OUTCOME
    (v3): "`python3 skills/session-handoff/wave_card.py --items <json>
    [--contracts <json>] > card.html` emits one self-contained page,
    byte-stable on a fixed input, and session-handoff's card step calls it
    ⊢ runnable (golden fixture + a SKILL.md line that names the script)."
  `skills/session-handoff/pr_count_autodiff.py` — the
    sibling input-shape convention this module matches: a pure-function
    core fed already-derived per-item JSON (never a live `gh`/`git` call
    this module makes itself), a CLI reading a JSON file via an explicit
    flag, one clearly-named seam under test.
  `skills/session-handoff/SKILL.md` § 3b(c) "The wave-card
    artifact" — "goals -> items -> outcomes -> decisions, structured to be
    skimmable (Andrew's 07-21 election)"; this module's `render_wave_card`
    is that layout, mechanized: the header section is the goals (eyebrow /
    title / lede / stat strip), the items table's OUTCOME column is
    `references/ledger-formats.md` § *The outcome table*'s five-term
    vocabulary (DONE / DEFERRED / BLOCKED / ROUTED / HELD), and the decisions
    digest aggregates each item's contract `decisions` beside its own
    canonical pointer (its `pr_refs`, or the bare item id when the row named
    none) — the same "digest carries the pointer, never just the prose"
    rule SKILL.md already states for the hand-built card.

Fixed token set/theme (Q1, DEFAULTABLE, contract's own default: "the neutral
light+dark token set of the last three cards, no per-wave restyle"). Derived
from the three most recent saved wave-card artifacts in the session-handoff
wave-card log folder under the harness's log root —
2026-08-29-wave-bo.html (most complete: light `:root` + a
`prefers-color-scheme: dark` override block, the same shape this row needs),
cross-checked against 2026-08-18-wave-ay.html and
2026-08-11-wave-ar.html for palette agreement (all three: a neutral
paper/ink gray ground, a teal accent in the #0E..#2E7D..78 range, green
"good", amber "attn", red "crit"). This module keeps that palette and drops
the external Google Fonts `<link>` those three cards all loaded — a genuine
network dependency this row's "no external dependencies, inline CSS/JS only"
requirement forbids — falling through to each font stack's own local/system
fallback names instead (`-apple-system`, `Menlo`, etc., already present in
the source cards' own `font-family` lists). No `data-theme` JS toggle either
(the three source cards used one): the contract asks for `prefers-color-
scheme` only, so the dark block is a plain `@media` override with no script.

Byte-stability. Every value that reaches the page is either literal fixed
CSS/markup or an `html.escape()`d field straight from the caller's JSON,
rendered in the JSON's own list order (`parse_items`/`parse_contracts` never
sort or pass through an unordered `set`/`dict`-without-insertion-order
structure) — no timestamp, no random id, no wall-clock read anywhere in this
module. The same input therefore always produces the same bytes; the
golden-fixture test in `tests/test_wave_card.py` proves this by running the
CLI twice in one process and diffing the two outputs against each other and
against a committed literal `expected.html`.

Post-review fixes (PR #231, a fresh reviewer + an independent review pass):

1. **The mandatory calibration-checkpoint section (SKILL.md § 3b(d)) was
   entirely missing** — the first version's rendering ended after the
   decisions digest, so the very next real close following the rewired § c
   instructions would have had to hand-splice HTML to satisfy § d's "renders
   on every close" rule, reintroducing the manual-re-skin risk this row
   exists to eliminate. Fixed by adding an optional `--calibration <json>`
   flag (`CalibrationCheckpoint`, `parse_calibration`, `_render_calibration`)
   rendered last, beneath the decisions digest, exactly where § d places it.
   **This module still does not implement § d's six-state decision logic**
   (state-unverifiable / STALE-escalate / STALE-awaiting / outstanding /
   mint / quiet) — § d's own text is explicit that "this step displays, it
   does not re-derive," so the close's step-4 computation resolves which
   state applies and hands this module only the resulting content
   (`state_label`, already-formatted `lines`, and an optional `packet_url`
   for a freshly-minted checkpoint). No business logic is duplicated here.
2. **Malformed input used to crash with a raw traceback.** `_load_json` and
   the `parse_*` functions can raise `OSError` (missing/unreadable file),
   `json.JSONDecodeError` (invalid JSON), `KeyError` (a required field like
   `item_id` missing), or `TypeError` (a non-dict top-level value). `_main`
   now catches all four around the read/parse/render body and reports via
   `parser.error(...)` — argparse's own clean-usage-message-plus-exit(2)
   convention — instead of an unhandled exception reaching the shell.
3. **A contract's `outcome_text` was parsed but never rendered anywhere** —
   the "outcomes" step of SKILL.md's own "goals -> items -> outcomes ->
   decisions" layout had no section at all. Fixed by `_render_outcomes_
   section`: one line per item whose contract carries a non-empty
   `outcome_text`, each paired with its own `<item_id> · <title>` pointer
   (an item with no outcome_text contributes nothing — nothing invented).
4. **The decisions digest paired a PR-less item's decision with its own
   bare id twice** (`"ZZ2 · ZZ2"`) — a literal violation of this module's
   own stated codename-pairing rule ("a bare row id never appears alone").
   Fixed: when an item names no `pr_refs`, the digest pairs the id with the
   item's `title` instead of repeating the id.

Path vocabulary (CS4, D1): `<roadmaps>`, `<standards>`, `<decisions>` are
`harness_root`'s subkeys (`skills/_lib/harness_root.py` — env `HARNESS_ROOT`
> `config.json`'s `harness_root` > the resolver's default), resolved for this
skill by `harness_paths.py`; the bare names are `config.json`'s own keys.
"""

from __future__ import annotations

import html as _html
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------

#: `references/ledger-formats.md` § *The outcome table* — the five outcomes
#: a per-item row can carry, and the tone each one's pill renders in.
_OUTCOME_TONE = {
    "DONE": "good",
    "DEFERRED": "attn",
    "BLOCKED": "crit",
    "ROUTED": "accent",
    "HELD": "attn",
}


@dataclass(frozen=True)
class CardStat:
    """One entry in the header's stat strip (the goals section's own small
    numbers — "16/16 PRs merged," "1 held for Andrew," etc.)."""

    label: str
    value: str
    tone: str = "neutral"


@dataclass(frozen=True)
class WaveHeader:
    """The card's goals section: the eyebrow line, headline, supporting
    lede paragraph, and the stat strip beneath it."""

    eyebrow: str
    title: str
    lede: str
    stats: tuple[CardStat, ...] = ()


@dataclass(frozen=True)
class WaveCardItem:
    """One row of the close's own per-item table — the same `item_id` /
    `outcome` / `pr_refs` shape `pr_count_autodiff.LedgerItemRecord` already
    establishes, plus `title`/`who` for the card's own display (neither
    sibling rail needs those; this one, being a render, does)."""

    item_id: str
    title: str
    who: str = ""
    outcome: str = "DONE"
    pr_refs: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ContractRecord:
    """The v3 contract fields for one item — INTENT / TAG / SLICE / the
    contract's own OUTCOME sentence / its DECISIONS lines — read from the
    optional `--contracts` JSON and matched to a `WaveCardItem` by
    `item_id`. An item with no matching contract renders with these fields
    blank; nothing is inferred or invented to fill the gap."""

    item_id: str
    intent: str = ""
    tag: str = ""
    slice: str = ""
    outcome_text: str = ""
    decisions: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CalibrationCheckpoint:
    """The CALIBRATION CHECKPOINT strip's already-computed content
    (SKILL.md § 3b(d)). Which of the six states applies (quiet / minted /
    outstanding / STALE-escalate / STALE-awaiting / unverifiable) is
    resolved by the close's own step-4 computation, genuinely out of scope
    for a render step — this module receives only the resulting content
    and displays it verbatim, per § d's own "this step displays, it does
    not re-derive" rule.

    `state_label` is a short free-text badge for the section (e.g. "quiet",
    "CAL-CHK-4 MINTED", "STALE — escalated"); `lines` is the strip's body,
    already formatted by the caller per whichever exact grammar
    `calibration.md` §2 / `references/ledger-formats.md` requires for that
    state, rendered as one paragraph per entry, in order; `packet_url`,
    when present, renders as a real hyperlink."""

    state_label: str = ""
    lines: tuple[str, ...] = field(default_factory=tuple)
    packet_url: str | None = None


# ---------------------------------------------------------------------------
# JSON-shape parsing — the CLI's three input payloads
# ---------------------------------------------------------------------------


def parse_header(payload: dict) -> WaveHeader:
    """Parse the `--items` JSON's `"header"` object. Every field is
    optional and defaults to an empty string / empty tuple — a caller that
    omits the header entirely still gets a renderable (if blank) card
    rather than a crash."""
    raw = payload.get("header") or {}
    stats = tuple(
        CardStat(
            label=s["label"],
            value=s["value"],
            tone=s.get("tone") or "neutral",
        )
        for s in (raw.get("stats") or [])
    )
    return WaveHeader(
        eyebrow=raw.get("eyebrow") or "",
        title=raw.get("title") or "",
        lede=raw.get("lede") or "",
        stats=stats,
    )


def parse_items(payload: dict) -> list[WaveCardItem]:
    """Parse the `--items` JSON's `"items"` array, in the array's own
    order — this module never sorts or re-orders a caller's list, the same
    "count the list you emit" discipline `pr_count_autodiff.py` already
    keeps applied to rendering rather than counting."""
    items: list[WaveCardItem] = []
    for entry in payload.get("items") or []:
        items.append(
            WaveCardItem(
                item_id=entry["item_id"],
                title=entry.get("title") or "",
                who=entry.get("who") or "",
                outcome=entry.get("outcome") or "DONE",
                pr_refs=tuple(entry.get("pr_refs") or ()),
            )
        )
    return items


def parse_contracts(payload: dict) -> dict[str, ContractRecord]:
    """Parse the optional `--contracts` JSON's `"contracts"` array into a
    `{item_id: ContractRecord}` map. An absent or empty payload parses to
    an empty dict — the caller's `--contracts` flag is genuinely optional
    (the contract's own OUTCOME text: `[--contracts <json>]`)."""
    contracts: dict[str, ContractRecord] = {}
    for entry in payload.get("contracts") or []:
        item_id = entry["item_id"]
        contracts[item_id] = ContractRecord(
            item_id=item_id,
            intent=entry.get("intent") or "",
            tag=entry.get("tag") or "",
            slice=entry.get("slice") or "",
            outcome_text=entry.get("outcome_text") or "",
            decisions=tuple(entry.get("decisions") or ()),
        )
    return contracts


def parse_calibration(payload: dict) -> CalibrationCheckpoint | None:
    """Parse the optional `--calibration` JSON's `"calibration"` object.
    An absent, empty, or falsy payload parses to `None` — the flag is
    genuinely optional, and `render_wave_card` renders no calibration
    section at all when it is `None` (never an empty one), so a caller
    that omits `--calibration` gets byte-identical output to a version of
    this module that never knew the flag existed."""
    raw = payload.get("calibration")
    if not raw:
        return None
    return CalibrationCheckpoint(
        state_label=raw.get("state_label") or "",
        lines=tuple(raw.get("lines") or ()),
        packet_url=raw.get("packet_url") or None,
    )


# ---------------------------------------------------------------------------
# Rendering — the pure HTML-output seam
# ---------------------------------------------------------------------------


def _esc(value: object) -> str:
    """HTML-escape any field before it reaches the page. Every piece of
    caller-supplied text in this module passes through this function
    exactly once — the one place XSS-shaped input or literal `<`/`&`/`"`
    characters get neutralized, and (being a pure function of its input)
    the one place that keeps rendering deterministic."""
    return _html.escape(str(value), quote=True)


def _render_stats(stats: tuple[CardStat, ...]) -> str:
    if not stats:
        return ""
    cells = "".join(
        f'      <div class="stat {_esc(s.tone)}"><b>{_esc(s.value)}</b><span>{_esc(s.label)}</span></div>\n'
        for s in stats
    )
    return f'    <div class="stats">\n{cells}    </div>\n'


def _render_pr_refs(pr_refs: tuple[str, ...]) -> str:
    if not pr_refs:
        return '<span class="muted">(none)</span>'
    return " · ".join(f"<code>{_esc(ref)}</code>" for ref in pr_refs)


def _render_items_table(items: list[WaveCardItem], contracts: dict[str, ContractRecord]) -> str:
    if not items:
        return '  <section>\n    <h2>Items</h2>\n    <p class="muted">No items.</p>\n  </section>\n'
    rows = []
    for item in items:
        contract = contracts.get(item.item_id, ContractRecord(item.item_id))
        tone = _OUTCOME_TONE.get(item.outcome, "neutral")
        rows.append(
            "      <tr>"
            f'<td class="row-id">{_esc(item.item_id)}</td>'
            f"<td>{_esc(item.title)}</td>"
            f'<td class="mono">{_esc(item.who)}</td>'
            f'<td><span class="pill">{_esc(contract.tag)}</span></td>'
            f"<td>{_esc(contract.intent)}</td>"
            f"<td>{_esc(contract.slice)}</td>"
            f'<td><span class="pill {tone}">{_esc(item.outcome)}</span></td>'
            f"<td>{_render_pr_refs(item.pr_refs)}</td>"
            "</tr>\n"
        )
    body = "".join(rows)
    return (
        "  <section>\n"
        "    <h2>Items</h2>\n"
        '    <div class="tablewrap">\n'
        "      <table>\n"
        "        <thead><tr>"
        "<th>ID</th><th>Item</th><th>Who</th><th>Tag</th><th>Intent</th>"
        "<th>Slice</th><th>Outcome</th><th>Refs</th>"
        "</tr></thead>\n"
        f"        <tbody>\n{body}        </tbody>\n"
        "      </table>\n"
        "    </div>\n"
        "  </section>\n"
    )


def _render_outcomes_section(items: list[WaveCardItem], contracts: dict[str, ContractRecord]) -> str:
    """The "outcomes" step of SKILL.md's own "goals -> items -> outcomes ->
    decisions" layout: one line per item whose contract carries a non-empty
    `outcome_text` (the contract's own OUTCOME sentence, e.g. "python3 ...
    ⊢ runnable"), each paired with its own `<item_id> · <title>` pointer —
    the same codename-pairing rule the decisions digest keeps. An item with
    no contract, or a blank `outcome_text`, contributes nothing; nothing is
    invented to fill the gap (post-review fix — the first version parsed
    this field and never rendered it anywhere)."""
    entries = []
    for item in items:
        contract = contracts.get(item.item_id)
        if not contract or not contract.outcome_text:
            continue
        pointer = _esc(item.title) if item.title else _esc(item.item_id)
        entries.append(
            '      <div class="outc"><div class="who">'
            f"{_esc(item.item_id)} · {pointer}</div><p>{_esc(contract.outcome_text)}</p></div>\n"
        )
    if not entries:
        return '  <section>\n    <h2>Outcomes</h2>\n    <p class="muted">No outcome text recorded this wave.</p>\n  </section>\n'
    body = "".join(entries)
    return f'  <section>\n    <h2>Outcomes</h2>\n    <div class="outcomes">\n{body}    </div>\n  </section>\n'


def _render_decisions_digest(items: list[WaveCardItem], contracts: dict[str, ContractRecord]) -> str:
    """The decisions-made-on-your-behalf digest, one line per `Dn:` decision,
    each paired with its item's canonical pointer — SKILL.md's own "render
    each item's canonical pointer beside its decisions" rule, mechanized.
    The pointer is the item's `pr_refs` when it named any; otherwise its
    `title` (post-review fix — the first version fell back to the bare
    `item_id` a second time, rendering "ZZ2 · ZZ2" for a PR-less item, a
    literal violation of the very "never a bare id alone" rule this digest
    exists to keep). An item with an empty `decisions` tuple contributes
    nothing; nothing is invented to fill the gap."""
    entries = []
    for item in items:
        contract = contracts.get(item.item_id)
        if not contract or not contract.decisions:
            continue
        if item.pr_refs:
            pointer = _esc(", ".join(item.pr_refs))
        elif item.title:
            pointer = _esc(item.title)
        else:
            pointer = _esc(item.item_id)
        for decision in contract.decisions:
            entries.append(
                '      <div class="dec"><div class="who">'
                f"{_esc(item.item_id)} · {pointer}</div><p>{_esc(decision)}</p></div>\n"
            )
    if not entries:
        return '  <section>\n    <h2>Decisions</h2>\n    <p class="muted">No decisions recorded this wave.</p>\n  </section>\n'
    body = "".join(entries)
    return f'  <section>\n    <h2>Decisions</h2>\n    <div class="decisions">\n{body}    </div>\n  </section>\n'


def _render_calibration(calibration: CalibrationCheckpoint | None) -> str:
    """The CALIBRATION CHECKPOINT strip (SKILL.md § 3b(d)), last, beneath
    the decisions digest — only when the caller passed `--calibration`
    (`calibration is None` renders nothing at all, not an empty section,
    so omitting the flag is byte-identical to a version of this module
    that never had it). Displays `state_label`/`lines`/`packet_url`
    verbatim; the six-state decision logic that produced them lives in the
    close's own step-4 computation, never here (see module docstring)."""
    if calibration is None:
        return ""
    parts = ['  <section>\n    <h2>Calibration checkpoint</h2>\n    <div class="calibration">\n']
    if calibration.state_label:
        parts.append(f'      <span class="pill accent">{_esc(calibration.state_label)}</span>\n')
    for line in calibration.lines:
        parts.append(f"      <p>{_esc(line)}</p>\n")
    if calibration.packet_url:
        url = _esc(calibration.packet_url)
        parts.append(f'      <p>Packet: <a href="{url}">{url}</a></p>\n')
    parts.append("    </div>\n  </section>\n")
    return "".join(parts)


#: Fixed token set/theme (Q1 default) — see module docstring for the source
#: cards this palette is derived from. Light values in `:root`, dark values
#: under one `prefers-color-scheme: dark` override — no per-wave restyle,
#: no JS theme toggle.
_STYLE = """\
  :root {
    --ground: #F3F5F7; --paper: #FFFFFF; --ink: #1B2430; --ink-2: #4A5563; --muted: #6B7785; --line: #D6DCE3;
    --accent: #0F6E78; --accent-soft: #DCEFF1; --attn: #B7791F; --attn-soft: #F7EBD3;
    --good: #2E7D4F; --good-soft: #DCEFE3; --crit: #B3402E; --crit-soft: #F6DED9;
    --mono: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
    --sans: "IBM Plex Sans", -apple-system, "Segoe UI", Helvetica, Arial, sans-serif;
    --display: "Bricolage Grotesque", "IBM Plex Sans", -apple-system, Helvetica, Arial, sans-serif;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --ground: #101418; --paper: #171C22; --ink: #E6EBF0; --ink-2: #B9C2CC; --muted: #8A95A1; --line: #2A323B;
      --accent: #4CC3CC; --accent-soft: #10343A; --attn: #E2A93B; --attn-soft: #3A2E12;
      --good: #5BBF86; --good-soft: #14301F; --crit: #E06B57; --crit-soft: #3B1A14;
    }
  }
  * { box-sizing: border-box; }
  body { background: var(--ground); color: var(--ink); font-family: var(--sans); font-size: 15px; line-height: 1.55; margin: 0; }
  .page { max-width: 62rem; margin: 0 auto; padding: 2.5rem 1.25rem 4rem; }
  h1, h2 { font-family: var(--display); margin: 0; }
  h1 { font-size: clamp(1.6rem, 3.2vw, 2.3rem); font-weight: 700; line-height: 1.15; letter-spacing: -0.01em; }
  h2 { font-size: 1.15rem; font-weight: 700; margin-bottom: .75rem; }
  p { max-width: 68ch; margin: 0; }
  .eyebrow { font-family: var(--mono); font-size: .72rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
  header { display: grid; gap: .9rem; padding-bottom: 1.5rem; margin-bottom: 1.5rem; border-bottom: 1px solid var(--line); }
  .lede { color: var(--ink-2); max-width: 70ch; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(9.5rem, 1fr)); gap: .75rem; margin-top: .5rem; }
  .stat { background: var(--paper); border: 1px solid var(--line); border-radius: 6px; padding: .7rem .85rem; display: grid; gap: .15rem; }
  .stat b { font-family: var(--mono); font-size: 1.3rem; font-weight: 500; font-variant-numeric: tabular-nums; color: var(--ink); }
  .stat span { font-size: .8rem; color: var(--muted); }
  .stat.good b { color: var(--good); } .stat.attn b { color: var(--attn); } .stat.accent b { color: var(--accent); }
  section { padding: 1.25rem 0; border-bottom: 1px solid var(--line); }
  section:last-of-type { border-bottom: 0; }
  .muted { color: var(--muted); }
  .tablewrap { overflow-x: auto; background: var(--paper); border: 1px solid var(--line); border-radius: 6px; }
  table { border-collapse: collapse; width: 100%; font-size: .86rem; }
  th, td { text-align: left; vertical-align: top; padding: .5rem .7rem; border-bottom: 1px solid var(--line); }
  th { font-family: var(--mono); font-size: .68rem; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); font-weight: 500; background: var(--ground); }
  tr:last-child td { border-bottom: 0; }
  .mono { font-family: var(--mono); font-size: .8rem; }
  .row-id { font-family: var(--mono); font-size: .78rem; color: var(--accent); font-weight: 500; }
  .pill { display: inline-block; font-family: var(--mono); font-size: .66rem; letter-spacing: .05em; text-transform: uppercase; padding: .08rem .45rem; border-radius: 999px; border: 1px solid var(--line); color: var(--ink-2); white-space: nowrap; }
  .pill.good { background: var(--good-soft); color: var(--good); border-color: transparent; }
  .pill.attn { background: var(--attn-soft); color: var(--attn); border-color: transparent; }
  .pill.crit { background: var(--crit-soft); color: var(--crit); border-color: transparent; }
  .pill.accent { background: var(--accent-soft); color: var(--accent); border-color: transparent; }
  code { font-family: var(--mono); font-size: .82em; background: var(--paper); border: 1px solid var(--line); border-radius: 3px; padding: 0 .3em; }
  .outcomes, .decisions { display: grid; gap: .55rem; }
  .outc, .dec { display: grid; grid-template-columns: 11rem 1fr; gap: .8rem; font-size: .9rem; padding: .45rem 0; border-bottom: 1px dashed var(--line); }
  .outc:last-child, .dec:last-child { border-bottom: 0; }
  .outc .who, .dec .who { font-family: var(--mono); font-size: .76rem; color: var(--accent); padding-top: .15rem; }
  .outc p, .dec p { max-width: 72ch; color: var(--ink-2); }
  .calibration { display: grid; gap: .5rem; }
  .calibration p { color: var(--ink-2); max-width: 72ch; }
  @media (max-width: 40rem) { .outc, .dec { grid-template-columns: 1fr; gap: .2rem; } }
"""


def render_wave_card(
    header: WaveHeader,
    items: list[WaveCardItem],
    contracts: dict[str, ContractRecord],
    calibration: CalibrationCheckpoint | None = None,
) -> str:
    """The pure rendering seam this row's OUTCOME names: `header`/`items`/
    `contracts`/(optional)`calibration` in, one self-contained HTML string
    out — goals (header) -> items -> outcomes -> decisions -> calibration
    checkpoint, SKILL.md § 3b's own layout, last section per § d ("last,
    beneath the decisions digest"). No external resource is referenced (no
    `<link>`, no remote font, no CDN script), all CSS/markup is inline, and
    the function reads no clock, no environment, and no filesystem — the
    same call with the same arguments always returns the same string, byte
    for byte. Omitting `calibration` (`None`, the default) renders no
    calibration section at all, so every pre-existing caller's output is
    unchanged by this parameter's addition."""
    parts: list[str] = []
    parts.append("<!DOCTYPE html>\n")
    parts.append('<html lang="en">\n')
    parts.append("<head>\n")
    parts.append('  <meta charset="utf-8">\n')
    parts.append('  <meta name="viewport" content="width=device-width, initial-scale=1">\n')
    parts.append(f"  <title>{_esc(header.title) or 'Wave Card'}</title>\n")
    parts.append(f"  <style>\n{_STYLE}  </style>\n")
    parts.append("</head>\n")
    parts.append("<body>\n")
    parts.append('  <div class="page">\n')
    parts.append("    <header>\n")
    parts.append(f'      <div class="eyebrow">{_esc(header.eyebrow)}</div>\n')
    parts.append(f"      <h1>{_esc(header.title)}</h1>\n")
    parts.append(f'      <p class="lede">{_esc(header.lede)}</p>\n')
    parts.append(_render_stats(header.stats))
    parts.append("    </header>\n")
    parts.append(_render_items_table(items, contracts))
    parts.append(_render_outcomes_section(items, contracts))
    parts.append(_render_decisions_digest(items, contracts))
    parts.append(_render_calibration(calibration))
    parts.append("  </div>\n")
    parts.append("</body>\n")
    parts.append("</html>\n")
    return "".join(parts)


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------


def _load_json(path: str) -> dict:
    raw = Path(path).read_text()
    payload = json.loads(raw) if raw.strip() else {}
    if not isinstance(payload, dict):
        raise TypeError(f"top-level JSON must be an object, got {type(payload).__name__}")
    return payload


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point: `wave_card.py --items <path> [--contracts <path>]
    [--calibration <path>]`, per this row's own contract OUTCOME text (the
    `--calibration` flag is a post-review addition — see module docstring
    fix 1) — writes the rendered HTML to stdout (the caller redirects:
    `> card.html`), exits 0 on success.

    Unlike `pr_count_autodiff.py`'s single stdin-or-positional-path
    convention, this CLI takes named flags (`--items` required,
    `--contracts`/`--calibration` optional) because it genuinely has
    multiple distinct input documents, not one — the shape the contract's
    own OUTCOME text specifies verbatim (see this module's docstring,
    Decision D2). This entry point reads only the files it is given and
    calls neither `git` nor `gh` itself, the same division of labor its
    sibling keeps.

    **Malformed input reports a clean error and exits nonzero, never a raw
    traceback (post-review fix 2).** `_load_json`/`parse_*` can raise
    `OSError` (missing/unreadable file), `json.JSONDecodeError` (invalid
    JSON), `KeyError` (a required field such as `item_id` missing from an
    entry), or `TypeError` (a non-dict top-level JSON value) — all four are
    caught here and reported via `parser.error(...)`, which prints a usage
    line plus the message to stderr and exits 2, argparse's own convention
    for "this invocation is unusable," rather than propagating as an
    unhandled exception.
    """
    import argparse

    parser = argparse.ArgumentParser(
        prog="wave_card.py",
        description=(
            "Render the wave-card HTML artifact from the close's own "
            "per-item JSON (plus the optional v3 contract fields and the "
            "optional calibration-checkpoint content), byte-stable on a "
            "fixed input. See this module's docstring and SKILL.md § 3b(c) "
            "and § 3b(d) for the normative rule."
        ),
    )
    parser.add_argument("--items", required=True, help="Path to the per-item JSON (header + items).")
    parser.add_argument("--contracts", default=None, help="Optional path to the per-item contract-fields JSON.")
    parser.add_argument(
        "--calibration",
        default=None,
        help="Optional path to the calibration-checkpoint JSON (SKILL.md § 3b(d)).",
    )
    args = parser.parse_args(argv)

    try:
        items_payload = _load_json(args.items)
        contracts_payload = _load_json(args.contracts) if args.contracts else {}
        calibration_payload = _load_json(args.calibration) if args.calibration else {}

        header = parse_header(items_payload)
        items = parse_items(items_payload)
        contracts = parse_contracts(contracts_payload)
        calibration = parse_calibration(calibration_payload)

        rendered = render_wave_card(header, items, contracts, calibration)
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        parser.error(f"invalid input ({type(exc).__name__}): {exc}")
        return 2  # pragma: no cover — parser.error() already exits; for type-checkers only.

    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
