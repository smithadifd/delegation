"""The merge-pr gate stub shared by the loop merge tests.

scripts/tests/test_merge_pr_swap.py is plumbing. This module is loop, so a
loop checkout can plant the same stub without that file.
"""

STUB_ENTRY = '''import json, os, signal, sys, time
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "entry-calls.jsonl"), "a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
with open(os.path.join(here, "entry-plan.json")) as handle:
    plan = json.load(handle)
sys.stdout.write(plan.get("stdout", ""))
sys.stdout.flush()
sys.stderr.write(plan.get("stderr", ""))
sys.stderr.flush()
if plan.get("kill_shell"):
    os.kill(os.getppid(), signal.SIGTERM)
    time.sleep(0.5)
if plan.get("signal"):
    os.kill(os.getpid(), plan["signal"])
raise SystemExit(plan.get("rc", 0))
'''
