"""Close receipts: delivery loads nothing the pinned skills release removed.

The pinned-upstream resolver cases sit beside skills/_lib/skills_upstream.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
sys.path.insert(0, str(SKILL_DIR))
import delivery  # noqa: E402


def test_delivery_does_not_reference_the_removed_jev_agreement():
    source = (SKILL_DIR / "delivery.py").read_text(encoding="utf-8").lower()
    assert "jev" not in source, "delivery.py still names the removed Jev agreement"
    assert not hasattr(delivery, "_load_jev_agreement")
    assert not hasattr(delivery, "ADAPTER_JEV_AGREEMENT")
    assert "jev_agreement_path" not in delivery.DeliveryOutcome.__dataclass_fields__


