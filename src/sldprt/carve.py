"""Find and inflate compressed regions of a blob."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .container import MAX_FILE, SECTION_MAGIC, inflate, too_large


@dataclass
class Region:
    kind: str
    offset: int
    data: bytes
    header: dict[str, int]

    @property
    def size(self) -> int:
        return len(self.data)


def carve_sections(blob: bytes, *, limit: int = MAX_FILE) -> list[Region]:
    """The compressed sections of *blob*; refused past *limit* bytes in all."""
    regions: list[Region] = []
    total = 0
    pos = blob.find(SECTION_MAGIC)
    while pos != -1:
        at = pos + len(SECTION_MAGIC)

        end = len(blob)
        if pos >= 4:
            declared = struct.unpack_from("<I", blob, pos - 4)[0]
            if 0 < declared <= len(blob) - pos + 4:
                end = min(end, pos - 4 + 4 + declared)

        parts: list[bytes] = []
        members = 0
        while at + 8 <= end:
            uncomp_sz, comp_sz = struct.unpack_from("<II", blob, at)
            if uncomp_sz == 0 and comp_sz == 0:
                at += 8
                break
            if comp_sz == 0 or at + 8 + comp_sz > end:
                break
            raw = inflate(blob[at + 8 : at + 8 + comp_sz], uncomp_sz)
            if raw is None:
                break
            total += len(raw)
            if total > limit:
                raise too_large("the file", MAX_FILE)
            parts.append(raw)
            members += 1
            at += 8 + comp_sz

        if parts:
            regions.append(
                Region(
                    kind="section",
                    offset=pos,
                    data=b"".join(parts),
                    header={
                        "members": members,
                        "uncompressed": sum(len(p) for p in parts),
                        "consumed": at - pos,
                    },
                )
            )
            pos = blob.find(SECTION_MAGIC, at)
            continue
        pos = blob.find(SECTION_MAGIC, pos + 1)
    return regions
