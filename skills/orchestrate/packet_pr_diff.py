#!/usr/bin/env python3
"""Open-PR diff helper for handoff packets.

Alias / re-export of `packet_writer.py`.
"""

from __future__ import annotations

import sys
from skills.orchestrate.packet_writer import (
    diff_open_prs_against_section_3,
    extract_row_id,
    extract_section_3,
    format_lane_entry,
    list_open_roll_prs,
    main,
    pr_matches_section_3,
    reconcile_packet_section_3,
)

__all__ = [
    "diff_open_prs_against_section_3",
    "extract_row_id",
    "extract_section_3",
    "format_lane_entry",
    "list_open_roll_prs",
    "main",
    "pr_matches_section_3",
    "reconcile_packet_section_3",
]

if __name__ == "__main__":
    sys.exit(main())
