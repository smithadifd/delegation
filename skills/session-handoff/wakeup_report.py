#!/usr/bin/env python3
"""Compose or send the close through the declared question socket.

Input: JSON object with string banner, summary and mirror; optional askIds list
of existing transport ids. stateDir is refused by name. No mint or sink writes.
Exit 0 rendered/delivered; 2 usage; 3 invalid input; 4 undelivered (close-safe).
"""

import argparse
import datetime
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_lib"))
import question_socket as socket

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_INPUT = 3
EXIT_UNDELIVERED = 4


def _load_input(path):
    with open(path) as handle:
        body = json.load(handle)
    if not isinstance(body, dict):
        raise ValueError("the input must be a JSON object")
    if "stateDir" in body:
        raise ValueError("stateDir is adapter-owned; configure the declared adapter instead")
    for key in ("banner", "summary", "mirror"):
        if not isinstance(body.get(key), str):
            raise ValueError("the input needs a string %r" % key)
    ask_ids = body.get("askIds", [])
    if not isinstance(ask_ids, list):
        raise ValueError("askIds must be a list")
    return body, ask_ids


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command")
    for name in ("render", "send"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--input", required=True)
        p.add_argument("--now-ms", type=int, default=None)
        p.add_argument("--continuation-root", default=None)
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_usage(sys.stderr)
        return EXIT_USAGE
    try:
        body, ask_ids = _load_input(args.input)
        home = os.path.expanduser("~")
        root = args.continuation_root or os.environ.get("LK_CONTINUATION_DIR") or os.path.join(
            home, ".claude", "continuations")
        now = (datetime.datetime.now(datetime.timezone.utc) if args.now_ms is None else
               datetime.datetime.fromtimestamp(args.now_ms / 1000, datetime.timezone.utc))
        report = dict(version=1, banner=body["banner"], summary=body["summary"],
                      full_close=body["mirror"], now=now.isoformat(), questions=[
                          dict(question_id=(
                              socket.checkpoint_question_id(root, ask_id)
                              if isinstance(ask_id, str) and os.path.basename(ask_id) == ask_id
                              and ask_id not in (".", "..") else str(ask_id)),
                               transport_id=str(ask_id)) for ask_id in ask_ids])
        socket.check_report(report)
    except (OSError, ValueError, TypeError, socket.SocketError) as exc:
        sys.stderr.write("could not read %s: %s\n" % (args.input, exc))
        return EXIT_INPUT

    try:
        if args.command == "render":
            rendered = socket.render(report, continuation_root=root)
            output = dict(content=rendered["content"],
                          askIds=[ref["transport_id"] for ref in rendered["attached"]],
                          elisions=rendered["elisions"], skipped=[
                              dict(askId=ref["transport_id"], reason=skip["reason"])
                              for skip in rendered["skipped"] for ref in report["questions"]
                              if ref["question_id"] == skip["question_id"]])
            if rendered["kind"] == "refused":
                output["problems"] = rendered["problems"]
            code = EXIT_OK if rendered["kind"] == "rendered" else EXIT_UNDELIVERED
        else:
            delivery = socket.report(report, continuation_root=root)
            omitted = {skip["question_id"] for skip in delivery["skipped"]}
            lines = delivery["log"]
            if delivery["error"] == "no_transport_declared":
                lines = ["question transport skipped (no_transport_declared)"]
            output = dict(ok=delivery["ok"], attempts=delivery["attempts"],
                          messageId=delivery["message_id"] or "", error=delivery["error"] or "",
                          failsClose=delivery["fails_close"], askIds=[
                              ref["transport_id"] for ref in report["questions"]
                              if ref["question_id"] not in omitted] if delivery["attempts"] else [],
                          log=lines)
            code = EXIT_OK if delivery["ok"] else EXIT_UNDELIVERED
    except socket.SocketError as exc:
        # A broken declaration never falls back to a transport or fails the close.
        output = dict(ok=False, attempts=0, messageId="", error=str(exc),
                      failsClose=False, askIds=[], log=[str(exc)])
        code = EXIT_UNDELIVERED
    json.dump(output, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
