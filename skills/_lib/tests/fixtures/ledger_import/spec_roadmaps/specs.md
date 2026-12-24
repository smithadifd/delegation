# Synthetic roadmap for item specs

### Ticket: SP1 — Versioned spec row
- Target repo: claude-toolkit
- Prompt: Write the spec from the row's own fields.
- Test: a fixture row imported twice gives one spec.
- Size: S · AI-able: yes (fixture). Merge class: MC-2 (fixture), two families.

### Ticket: SP2 — Row without a prompt
- Target repo: foundry
- Size: M
- AI-able: yes
- Prompt:

### Ticket: SP3 — Inexact size and two merge classes
- Target repo: foundry
- Size: S/M
- AI-able: yes
- Merge class: MC-1 or MC-3
- Prompt: A prompt whose size and merge class are not exact.

## Table tickets

| ID | Item | Target repo | Size | AI-able |
| --- | --- | --- | --- | --- |
| SPT1 | Table row ticket | foundry | S | yes |
