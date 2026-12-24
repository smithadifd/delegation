#!/usr/bin/env bash
# loop-adapter.sh: the loop's hand-off, handback, PR link and managed close.
# All logic is in loop_adapter.py beside this file (see its docstring for the
# verbs, refusals and output); this entry point only hands over the argv.
# -I: no PYTHONPATH, user site or script-directory module can stand in for the
# vendored ledger the adapter imports.
exec python3 -I "$(dirname "$0")/loop_adapter.py" "$@"
