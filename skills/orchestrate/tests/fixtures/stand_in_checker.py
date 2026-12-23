"""Stand-in for a protected gate checker.

The return-check tests commit this text at scripts/check-layers.py. The real
checker is plumbing and is not read.
"""


def main() -> int:
    return 0


raise SystemExit(main())
