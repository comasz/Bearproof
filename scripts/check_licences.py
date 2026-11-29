"""List installed dependency licences and fail on any not compatible with Apache-2.0."""

from __future__ import annotations

import re
import sys
from importlib import metadata

ALLOWED = (
    "mit",
    "bsd",
    "isc",
    "apache",
    "mpl",
    "mozilla public",
    "python software foundation",
    "psf",
    "public domain",
    "unlicense",
    "zlib",
    "0bsd",
    "hpnd",
)
DENIED = re.compile(r"\b(a?gpl|gnu (affero )?general public|lgpl)\b", re.IGNORECASE)
# The project itself, dev-only tooling and the packaging tools every virtualenv
# ships with (pip, setuptools, wheel) are never part of the application.
SKIP = {
    "bearproof",
    "pip",
    "setuptools",
    "wheel",
    "pip-licenses",
    "prettytable",
    "wcwidth",
    "tomli",
}


def licence_text(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    parts = list(meta.get_all("License-Expression", [])) + list(meta.get_all("License", []))
    parts += [c for c in meta.get_all("Classifier", []) if c.startswith("License ::")]
    return " ; ".join(p for p in parts if p).strip()


def is_compatible(text: str) -> bool:
    """True if the licence text names an allowed licence and no GPL-family one."""
    lowered = text.lower()
    if not lowered or DENIED.search(text):
        return False
    return any(token in lowered for token in ALLOWED)


def main() -> int:
    bad: list[str] = []
    for dist in sorted(metadata.distributions(), key=lambda d: (d.metadata["Name"] or "").lower()):
        name = dist.metadata["Name"] or "unknown"
        if name.lower() in SKIP:
            continue
        text = licence_text(dist)
        if not is_compatible(text):
            bad.append(f"{name}: {text or 'no licence declared'}")
    if bad:
        print("Dependencies whose licence is not clearly compatible with Apache-2.0:")
        for line in bad:
            print(f"  {line}")
        return 1
    print("check-licences: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
