"""Pool-gate census fixture: Q pattern and wrapper answers.

The pattern table and wrapper forms are the ones the census asks for. This
file does not name an adapters path.
"""
import re


class DomainRefusal(ValueError):
    """The facade preserves these named domain errors across call()."""

    def __init__(self, token, detail):
        self.token = token
        self.detail = detail
        super().__init__(f"{token}: {detail}")


PATTERNS = {
    "antigravity": "omp -p .*google-antigravity/",
    "gemini": "omp -p .*google-antigravity/",
    "codex": "codex exec",
    "grok": "grok -p",
    "xai": "omp -p .*--model xai-oauth/",
    "openai-codex": "omp -p .*--model openai-codex/",
}
WRAPPER_ARGV0 = r"(?:codex|/(?:[^\s/]*/)*codex)"
# A space on each side of "--", anything or nothing after "omp ", and
# wildcards that cross newlines.
WRAPPER_GLOB_FORM = re.compile(WRAPPER_ARGV0 + r" sandbox .* -- omp .*", re.DOTALL)
# One line with no separate space before "--". It never matches across a newline.
WRAPPER_ONE_LINE_FORM = re.compile(WRAPPER_ARGV0 + r" sandbox .*-- omp .+")


def call(entry, operation, request):
    """Answer the census questions. Other entries are not used by these tests."""
    if entry == "Q" and operation == "pattern":
        pool = request["pool"]
        if pool not in PATTERNS:
            raise DomainRefusal("lane_engine_pool_unknown", f"unknown pool {pool!r}")
        return {"pool": pool, "pattern": PATTERNS[pool]}
    if entry == "Q" and operation == "wrapper":
        command = request["command"]
        forms = (WRAPPER_GLOB_FORM, WRAPPER_ONE_LINE_FORM)
        return {"is_wrapper": any(form.fullmatch(command) for form in forms)}
    raise DomainRefusal("lane_engine_request_invalid", "unowned entry or operation")
