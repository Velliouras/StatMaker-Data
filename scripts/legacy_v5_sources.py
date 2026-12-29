"""Load exact compatibility sources without depending on repository history."""
from __future__ import annotations

import hashlib
from pathlib import Path

SOURCE_COMMIT = "17fa84485df5e1f46d9a35c919b1a33255a69961"
LEGACY_ROOT = Path(__file__).resolve().parent / "compat" / "v5"
SOURCE_BLOBS = {
    "validate_domestic_cache_provider_identity.py": "4d572254d9f6c315baeaf11c2ab113866d6a986f",
    "patch_app_ready_producer.py": "8ea67c8d26b1ffce0437ff3c17642ddec13ebd03",
    "build_app_ready_from_device.py": "f26932a59ef8b15133d6bee89077e9b39edc94ee",
}


def read_legacy(name: str) -> bytes:
    """Verify the original Git blob identity before returning executable source."""
    if name not in SOURCE_BLOBS:
        raise ValueError("Unknown compatibility source")
    raw = (LEGACY_ROOT / name).read_bytes()
    actual = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    if actual != SOURCE_BLOBS[name]:
        raise RuntimeError(f"Compatibility source integrity mismatch: {name}")
    return raw
