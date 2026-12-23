"""Pure row-item close-key identity; no ledger imports or URL normalization."""
from __future__ import annotations

import hashlib
import re

KEY_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._@+-")
CYCLE = re.compile(r"[1-9][0-9]*")


def enc(component: str) -> str:
    """Rule KE: every byte outside letters, digits and ._@+- becomes %XX."""
    if not isinstance(component, str) or not component:
        raise RuntimeError(f"bad key component {component!r}")
    return "".join(
        chr(byte) if byte in KEY_SAFE else f"%{byte:02X}" for byte in component.encode("utf-8")
    )


def sha12(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def close_key(item: str, cycle: str, url: str | None, why: str) -> str:
    """Prefix shared by the producer's note/state keys, preserving URL spelling."""
    return f"row-item:close:{enc(item)}:{cycle}:{sha12((url or '') + chr(10) + why)}"


def bound_close_note(key: str, item: str, url: str, why: str) -> bool:
    """Only exact producer note keys with a positive decimal event-id cycle.

    Encoded item, URL/reason digest, suffix and separators must match exactly.
    This is trusted-writer attribution, not authentication of the note writer.
    """
    if not isinstance(key, str):
        return False
    parts = key.split(":")
    return (len(parts) == 6 and CYCLE.fullmatch(parts[3]) is not None
            and key == close_key(item, parts[3], url, why) + ":note")
