#!/usr/bin/env bash
# row-item.sh: the one helper every ledger-sync write goes through.
# All logic is in row_item.py beside this file (see its docstring for the
# verbs, exit codes and output); this entry point only hands over the argv.
exec python3 "$(dirname "$0")/row_item.py" "$@"
