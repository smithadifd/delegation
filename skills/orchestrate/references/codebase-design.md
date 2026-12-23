# Codebase design vocabulary

The shared language a builder brief uses when it names **seams** (§ *Writing
briefs*, part 4 — the seam contract). Its only job is to make "which seam?" a
question with one answer instead of five synonyms.

Read this when writing or reviewing a seam contract. It is a reference to
consult, not a procedure to run.

> **Provenance.** Adapted from Matt Pocock's `codebase-design` skill
> (`github.com/mattpocock/skills`, MIT) — itself drawing on Ousterhout's *A
> Philosophy of Software Design* and Feathers' *Working Effectively with Legacy
> Code*. Adopted 2026-08-18 per `harness-vNext.md` (inside `<roadmaps>`) § Wave L
> (L2). Language-agnostic on purpose: the original is TypeScript-shaped and this
> queue spans Python, shell and TS.

## The terms — use these exactly

Do not substitute "component", "service", "API", or "boundary". Consistent
language is the entire point; a brief that drifts vocabulary produces a builder
that tests the wrong surface.

| Term | Means | Do not say |
|---|---|---|
| **Module** | Anything with an interface and an implementation. Deliberately scale-agnostic — a function, a class, a package, a tier-spanning slice. | unit, component, service |
| **Interface** | *Everything* a caller must know to use the module correctly: the type signature, but also invariants, ordering constraints, error modes, required configuration, and performance characteristics. | API, signature (both too narrow — they cover only the type-level surface) |
| **Implementation** | What is inside the module. Distinct from **adapter**: a thing can be a small adapter over a large implementation (a Postgres repo) or a large adapter over a small one (an in-memory fake). | — |
| **Depth** | Leverage at the interface — how much behaviour a caller *or a test* can exercise per unit of interface it must learn. **Deep** = lots of behaviour behind a small interface. **Shallow** = the interface is nearly as complex as the implementation. | — |
| **Seam** | A place where behaviour can be altered without editing in that place; the **location** at which a module's interface lives. Where to put the seam is its own design decision, separate from what goes behind it. | boundary (overloaded with DDD's bounded context) |
| **Adapter** | A concrete thing satisfying an interface at a seam. Names a **role** (which slot it fills), not a substance (what is inside). | — |
| **Leverage** | What callers get from depth: more capability per unit of interface learned. One implementation pays back across N call sites and M tests. | — |
| **Locality** | What maintainers get from depth: change, bugs, knowledge and verification concentrate in one place instead of spreading across callers. Fix once, fixed everywhere. | — |

## The four principles a seam contract leans on

- **The interface is the test surface.** Callers and tests cross the same seam.
  If a test needs to reach *past* the interface to see what it is checking, the
  module is the wrong shape — that is a design finding, not a testing problem.
  This is the principle brief part 4 exists to enforce.
- **Depth is a property of the interface, not the implementation.** A deep
  module may be internally composed of small swappable parts; they simply are
  not part of its interface. A module can have **internal** seams (private to
  its implementation, used by its own tests) as well as the **external** seam at
  its interface. Declare which kind a seam is when it matters.
- **One adapter means a hypothetical seam; two means a real one.** Do not
  introduce a seam unless something actually varies across it. A seam invented
  for a single implementation is a shallow module with extra steps.
- **The module-deletion test.** Imagine deleting the module. If complexity
  *vanishes*, it was a pass-through. If complexity *reappears* across N callers,
  it was earning its keep.

> **Name collision — two different deletion tests.** `portable-core.md` (inside `<standards>`)
> § Harness layer budgets already has a "deletion test", and it is about deleting
> **instructions from a prompt** (would Claude infer this rule from the
> surrounding procedure?). The one above is about deleting a **module**. Same
> name, unrelated subjects. Say "module-deletion test" or "instruction-deletion
> test" whenever both could be meant.

## Designing for testability

Three shapes that make a seam usable without mocking internals:

1. **Accept dependencies, do not create them.** A function that constructs its
   own client has no seam; one that receives it has one for free.
2. **Return results, do not mutate.** A function returning a value is observable
   at its interface; one that edits shared state is observable only by reaching
   past it.
3. **Small surface area.** Fewer entry points and fewer parameters mean fewer
   tests and cheaper setup.

## What this vocabulary is NOT for

- **Not a mandate to refactor.** A brief names seams in the code *as it is*. If
  the honest answer is "there is no seam here without restructuring", that is an
  escalation to the orchestrator (brief part 3's tripwire), not a licence to
  reshape the module mid-build.
- **Not an architecture review.** Scanning a codebase for shallow modules is
  separate work, deliberately deferred (Wave L, L2 — the entropy lens).
