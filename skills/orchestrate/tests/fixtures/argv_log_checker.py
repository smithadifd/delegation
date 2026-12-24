"""Log return-check arguments without putting executable code in lane-writable roots."""

import json
import os
import sys

with open(os.environ["CHECKER_ARGV_LOG"], "a", encoding="utf-8") as out:
    out.write(json.dumps(sys.argv[1:]) + "\n")
