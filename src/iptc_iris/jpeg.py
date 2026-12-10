"""Read the Image Region metadata of a JPEG file without an external tool.

A JPEG stores XMP in APP1 segments. A packet larger than one segment (about
64 KB) is split: the standard XMP names the rest in `xmpNote:HasExtendedXMP`,
and the rest follows as Extended XMP in further APP1 segments. Each top-level
property belongs in exactly one of the two parts. Photoshop can keep another
XMP copy in its APP13 resources.

Broken writers sometimes leave the same property in more than one place. This
reader then uses the last copy in the file, with Extended XMP counting as
directly after its standard XMP. That is the copy ExifTool returns as well.
The other copies are kept as ignored copies and reported as warnings.
"""

from __future__ import annotations

import dataclasses
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from .models import NormalizedMetadata, ValidationIssue
from .normalizer import normalize_metadata
from .region import ImageRegionList
from .spec import Standard
from .xmp import xmp_image_region_data

_STANDARD_XMP = b"http://ns.adobe.com/xap/1.0/\0"
_EXTENDED_XMP = b"http://ns.adobe.com/xmp/extension/\0"
_PHOTOSHOP = b"Photoshop 3.0\0"
_PHOTOSHOP_XMP_RESOURCE = 0x0424
_HAS_EXTENDED_XMP = re.compile(rb"HasExtendedXMP\s*(?:=\s*[\"']|>)\s*([0-9A-Fa-f]{32})")
# Markers without a length field.
_STANDALONE_MARKERS = {0x01, *range(0xD0, 0xD8)}


def is_jpeg(data: bytes) -> bool:
    """Return whether data starts like a JPEG file."""

    return data[:3] == b"\xff\xd8\xff"


def extended_xmp_has_image_regions(data: bytes) -> bool:
    """Return whether the Extended XMP of JPEG file data holds Image Region data.

    Extended XMP that cannot be parsed counts as holding Image Region data.
    """

    for source in _xmp_sources(data, []):
        if not source.label.startswith("Extended XMP"):
            continue
        try:
            found = xmp_image_region_data(source.packet)
        except ET.ParseError:
            return True
        if "imageRegion" in found or "imageRegionDepthOrder" in found:
            return True
    return False


@dataclass(slots=True)
class _Source:
    """One XMP packet of the file, with a label for messages."""

    label: str
    packet: bytes


def read_jpeg_metadata(data: bytes, *, standard: Standard) -> NormalizedMetadata:
    """Return the Image Region metadata of JPEG file data.

    Args:
        data: Complete JPEG file data.
        standard: Validation profile stored with the result.

    Returns:
        Normalized metadata. Read problems are in `source_issues`, further
        copies of the Image Region list and depth order in
        `ignored_image_regions` and `ignored_depth_orders`.
    """

    issues: list[ValidationIssue] = []
    sources = _xmp_sources(data, issues)

    found: list[tuple[str, dict[str, Any]]] = []
    for source in sources:
        try:
            found.append((source.label, xmp_image_region_data(source.packet)))
        except ET.ParseError as exc:
            issues.append(
                ValidationIssue("error", "XMP_NOT_READABLE", "", f"The {source.label} is not valid XML: {exc}.")
            )

    if not found and not issues:
        return NormalizedMetadata(source_format="image", raw=None).with_standard(standard)

    data_out: dict[str, Any] = {}
    region_copies = [(label, item["imageRegion"]) for label, item in found if "imageRegion" in item]
    depth_copies = [(label, item["imageRegionDepthOrder"]) for label, item in found if "imageRegionDepthOrder" in item]
    if region_copies:
        data_out["imageRegion"] = region_copies[-1][1]
    if depth_copies:
        data_out["imageRegionDepthOrder"] = depth_copies[-1][1]
    metadata = normalize_metadata(data_out, source_format="embedded-xmp", standard=standard)

    ignored_regions = tuple(
        normalize_metadata({"imageRegion": value}, source_format="embedded-xmp", standard=standard).image_regions
        for _label, value in region_copies[:-1]
    )
    ignored_depth_orders = tuple(value for _label, value in depth_copies[:-1])
    if len(region_copies) > 1:
        described = [
            f"{label} {_describe_regions(regions)}"
            for (label, _value), regions in zip(region_copies, [*ignored_regions, metadata.image_regions], strict=True)
        ]
        issues.append(_duplicate_issue("imageRegion", "Image Region", described, region_copies[-1][0]))
    if len(depth_copies) > 1:
        described = [f"{label} [{', '.join(map(str, value))}]" for label, value in depth_copies]
        issues.append(
            _duplicate_issue("imageRegionDepthOrder", "Image Region Depth Order", described, depth_copies[-1][0])
        )

    if not (issues or ignored_regions or ignored_depth_orders):
        return metadata
    return dataclasses.replace(
        metadata,
        source_issues=tuple(issues),
        ignored_image_regions=ignored_regions,
        ignored_depth_orders=ignored_depth_orders,
    )


def _xmp_sources(data: bytes, issues: list[ValidationIssue]) -> list[_Source]:
    """Return the XMP packets of a JPEG in file order, Extended XMP joined in."""

    packets: list[tuple[str, bytes]] = []  # ("standard" | "photoshop", packet) in file order
    # GUID -> (full length, {offset: chunk})
    extended: dict[bytes, tuple[int, dict[int, bytes]]] = {}
    for marker, payload in _segments(data, issues):
        if marker == 0xE1 and payload.startswith(_STANDARD_XMP):
            packets.append(("standard", payload[len(_STANDARD_XMP) :]))
        elif marker == 0xE1 and payload.startswith(_EXTENDED_XMP):
            body = payload[len(_EXTENDED_XMP) :]
            if len(body) >= 40:
                full_length, offset = struct.unpack(">II", body[32:40])
                extended.setdefault(body[:32].upper(), (full_length, {}))[1][offset] = body[40:]
        elif marker == 0xED and payload.startswith(_PHOTOSHOP):
            packet = _photoshop_xmp(payload[len(_PHOTOSHOP) :])
            if packet is not None:
                packets.append(("photoshop", packet))

    sources: list[_Source] = []
    referenced_guids: set[bytes] = set()
    numbered = sum(kind == "standard" for kind, _packet in packets) > 1
    index = 0
    for kind, packet in packets:
        if kind == "photoshop":
            sources.append(_Source("Photoshop XMP", packet))
            continue
        index += 1
        suffix = f" (segment {index})" if numbered else ""
        sources.append(_Source(f"standard XMP{suffix}", packet))
        match = _HAS_EXTENDED_XMP.search(packet)
        if match is None:
            continue
        guid = match.group(1).upper()
        referenced_guids.add(guid)
        joined = _join_extended(extended.get(guid))
        if joined is None:
            issues.append(
                ValidationIssue(
                    "warning",
                    "EXTENDED_XMP_MISSING",
                    "imageRegion",
                    "The standard XMP refers to Extended XMP that is missing or incomplete. "
                    "Metadata stored there, possibly Image Regions, could not be read.",
                )
            )
            continue
        sources.append(_Source(f"Extended XMP{suffix}", joined))

    if set(extended) - referenced_guids:
        issues.append(
            ValidationIssue(
                "info",
                "EXTENDED_XMP_IGNORED",
                "",
                "The file contains Extended XMP that the standard XMP does not refer to, "
                "probably left over from an earlier edit. It was ignored, as ExifTool does.",
            )
        )
    return sources


def _segments(data: bytes, issues: list[ValidationIssue]):
    """Yield (marker, payload) for the JPEG segments before the image data."""

    position = 2
    while position + 4 <= len(data):
        if data[position] != 0xFF:
            issues.append(_damaged_issue())
            return
        marker = data[position + 1]
        if marker == 0xFF:  # fill byte
            position += 1
            continue
        if marker in _STANDALONE_MARKERS:
            position += 2
            continue
        if marker in {0xD9, 0xDA}:  # end of image, start of scan: no metadata follows
            return
        length = int.from_bytes(data[position + 2 : position + 4], "big")
        end = position + 2 + length
        if length < 2 or end > len(data):
            issues.append(_damaged_issue())
            return
        yield marker, data[position + 4 : end]
        position = end


def _photoshop_xmp(resources: bytes) -> bytes | None:
    """Return the XMP packet from Photoshop image resources, if any."""

    position = 0
    while position + 12 <= len(resources) and resources[position : position + 4] == b"8BIM":
        resource_id = int.from_bytes(resources[position + 4 : position + 6], "big")
        name_length = resources[position + 6]
        position += 6 + ((1 + name_length + 1) & ~1)  # Pascal name padded to an even length
        size = int.from_bytes(resources[position : position + 4], "big")
        start = position + 4
        if resource_id == _PHOTOSHOP_XMP_RESOURCE:
            return resources[start : start + size]
        position = start + size + (size & 1)
    return None


def _join_extended(entry: tuple[int, dict[int, bytes]] | None) -> bytes | None:
    """Join Extended XMP chunks; return None when chunks are missing."""

    if entry is None:
        return None
    full_length, chunks = entry
    joined = bytearray()
    for offset in sorted(chunks):
        if offset != len(joined):
            return None
        joined += chunks[offset]
    return bytes(joined) if len(joined) == full_length else None


def _describe_regions(regions: ImageRegionList) -> str:
    ids = [str(region.get("rId")) for region in regions.as_diagnostic_dict_list()]
    return f"[{', '.join(ids)}]"


def _duplicate_issue(path: str, label: str, described: list[str], used: str) -> ValidationIssue:
    return ValidationIssue(
        "warning",
        "DUPLICATE_XMP_PROPERTY",
        path,
        f"{label} data is stored more than once in the file: {'; '.join(described)}. "
        f"The {used} copy was read. Other tools may show another copy.",
    )


def _damaged_issue() -> ValidationIssue:
    return ValidationIssue(
        "warning",
        "JPEG_STRUCTURE_DAMAGED",
        "",
        "The JPEG file structure is damaged. Metadata after the damaged part could not be read.",
    )
