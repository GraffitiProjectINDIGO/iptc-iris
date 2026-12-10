"""Built-in JPEG reader: standard and Extended XMP, Photoshop XMP, and duplicates."""

from __future__ import annotations

import hashlib
import shutil
import struct
from pathlib import Path

import pytest

from iptc_iris import DRAFT_STANDARD
from iptc_iris.io import load_metadata_file, run_metadata_tool

_SOI = b"\xff\xd8"
_EOI = b"\xff\xd9"
_NOTE_NS = " xmlns:xmpNote='http://ns.adobe.com/xmp/note/'"


def _xmp(body: str, attributes: str = "") -> bytes:
    return (
        "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
        "<rdf:Description rdf:about='' xmlns:Iptc4xmpExt='http://iptc.org/std/Iptc4xmpExt/2008-02-29/'"
        f"{attributes}>{body}</rdf:Description></rdf:RDF></x:xmpmeta>"
    ).encode()


def _regions(*ids: str) -> str:
    items = "".join(f"<rdf:li rdf:parseType='Resource'><Iptc4xmpExt:rId>{i}</Iptc4xmpExt:rId></rdf:li>" for i in ids)
    return f"<Iptc4xmpExt:ImageRegion><rdf:Bag>{items}</rdf:Bag></Iptc4xmpExt:ImageRegion>"


def _depth(*ids: str) -> str:
    items = "".join(f"<rdf:li>{i}</rdf:li>" for i in ids)
    return f"<Iptc4xmpExt:ImageRegionDepthOrder><rdf:Seq>{items}</rdf:Seq></Iptc4xmpExt:ImageRegionDepthOrder>"


def _segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def _standard(packet: bytes) -> bytes:
    return _segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + packet)


def _extended(packet: bytes, guid: str, chunk_size: int = 40_000, skip_chunk: int | None = None) -> bytes:
    segments = b""
    for number, offset in enumerate(range(0, len(packet), chunk_size)):
        if number == skip_chunk:
            continue
        header = b"http://ns.adobe.com/xmp/extension/\0" + guid.encode() + struct.pack(">II", len(packet), offset)
        segments += _segment(0xE1, header + packet[offset : offset + chunk_size])
    return segments


def _split(standard_body: str, extended_body: str, **kwargs) -> bytes:
    """Return standard XMP plus Extended XMP segments, as a JPEG writer splits a large packet."""

    extended = _xmp(extended_body)
    guid = hashlib.md5(extended).hexdigest().upper()
    standard = _xmp(standard_body, f"{_NOTE_NS} xmpNote:HasExtendedXMP='{guid}'")
    return _standard(standard) + _extended(extended, guid, **kwargs)


def _photoshop(packet: bytes) -> bytes:
    resource = b"8BIM" + struct.pack(">H", 0x0424) + b"\0\0" + struct.pack(">I", len(packet)) + packet
    if len(packet) % 2:
        resource += b"\0"
    return _segment(0xED, b"Photoshop 3.0\0" + resource)


def _load(tmp_path: Path, segments: bytes, image: bytes = _SOI + _EOI):
    path = tmp_path / "image.jpg"
    path.write_bytes(image[:2] + segments + image[2:])
    return load_metadata_file(path, standard=DRAFT_STANDARD)


def _ids(regions) -> list[str]:
    return [region["rId"] for region in regions.as_diagnostic_dict_list()]


def _codes(metadata) -> list[str]:
    return [issue.code for issue in metadata.source_issues]


def test_standard_xmp_only(tmp_path):
    metadata = _load(tmp_path, _standard(_xmp(_regions("a", "b") + _depth("b", "a"))))

    assert _ids(metadata.image_regions) == ["a", "b"]
    assert metadata.image_regions.depth_order == ["b", "a"]
    assert metadata.source_issues == ()
    assert metadata.ignored_image_regions == ()


def test_jpeg_without_xmp(tmp_path):
    metadata = _load(tmp_path, b"")

    assert metadata.source_format == "image"
    assert not metadata.image_regions


def test_extended_xmp_is_joined_from_several_segments(tmp_path):
    many = [f"r{i}" for i in range(2000)]  # about 150 KB, three Extended XMP segments
    metadata = _load(tmp_path, _split(_depth("r1", "r0"), _regions(*many)))

    assert _ids(metadata.image_regions) == many
    assert metadata.image_regions.depth_order == ["r1", "r0"]
    assert metadata.source_issues == ()


def test_image_region_in_standard_and_extended_xmp(tmp_path):
    metadata = _load(tmp_path, _split(_regions("std"), _regions("ext1", "ext2")))

    assert _ids(metadata.image_regions) == ["ext1", "ext2"]
    assert [_ids(item) for item in metadata.ignored_image_regions] == [["std"]]
    (issue,) = metadata.source_issues
    assert (issue.severity, issue.code, issue.path) == ("warning", "DUPLICATE_XMP_PROPERTY", "imageRegion")
    assert "standard XMP [std]; Extended XMP [ext1, ext2]" in issue.message
    assert "The Extended XMP copy was read" in issue.message


def test_depth_order_in_standard_and_extended_xmp(tmp_path):
    metadata = _load(tmp_path, _split(_regions("a") + _depth("a"), _depth("x")))

    assert metadata.image_regions.depth_order == ["x"]
    assert metadata.ignored_depth_orders == (["a"],)
    assert metadata.ignored_image_regions == ()
    assert [(issue.code, issue.path) for issue in metadata.source_issues] == [
        ("DUPLICATE_XMP_PROPERTY", "imageRegionDepthOrder")
    ]


def test_extended_xmp_with_other_guid_is_ignored(tmp_path):
    stale = _xmp(_regions("stale"))
    segments = _standard(_xmp(_regions("a"))) + _extended(stale, hashlib.md5(stale).hexdigest().upper())

    metadata = _load(tmp_path, segments)

    assert _ids(metadata.image_regions) == ["a"]
    assert [(issue.severity, issue.code) for issue in metadata.source_issues] == [("info", "EXTENDED_XMP_IGNORED")]


def test_incomplete_extended_xmp_is_reported(tmp_path):
    many = [f"r{i}" for i in range(2000)]
    metadata = _load(tmp_path, _split(_regions("a"), _depth(*many), skip_chunk=1))

    assert _ids(metadata.image_regions) == ["a"]
    assert metadata.image_regions.depth_order is None
    assert _codes(metadata) == ["EXTENDED_XMP_MISSING"]
    assert metadata.source_issues[0].severity == "warning"


def test_two_standard_xmp_segments_use_the_last(tmp_path):
    metadata = _load(tmp_path, _standard(_xmp(_regions("first"))) + _standard(_xmp(_regions("second"))))

    assert _ids(metadata.image_regions) == ["second"]
    assert [_ids(item) for item in metadata.ignored_image_regions] == [["first"]]
    assert "standard XMP (segment 1) [first]; standard XMP (segment 2) [second]" in metadata.source_issues[0].message


def test_photoshop_xmp_is_read(tmp_path):
    metadata = _load(tmp_path, _standard(_xmp(_regions("app1"))) + _photoshop(_xmp(_regions("ps"))))

    assert _ids(metadata.image_regions) == ["ps"]
    assert [_ids(item) for item in metadata.ignored_image_regions] == [["app1"]]
    assert "The Photoshop XMP copy was read" in metadata.source_issues[0].message


def test_photoshop_xmp_alone(tmp_path):
    metadata = _load(tmp_path, _photoshop(_xmp(_regions("ps"))))

    assert _ids(metadata.image_regions) == ["ps"]
    assert metadata.source_issues == ()


def test_invalid_xmp_is_an_error_but_other_packets_are_read(tmp_path):
    metadata = _load(tmp_path, _standard(b"<x:xmpmeta><broken") + _photoshop(_xmp(_regions("ps"))))

    assert _ids(metadata.image_regions) == ["ps"]
    assert [(issue.severity, issue.code) for issue in metadata.source_issues] == [("error", "XMP_NOT_READABLE")]
    assert not metadata.valid


def test_damaged_jpeg_keeps_metadata_before_the_damage(tmp_path):
    damaged = _standard(_xmp(_regions("a"))) + b"\xff\xe1\xff\xff"  # segment length beyond the file end

    metadata = _load(tmp_path, damaged)

    assert _ids(metadata.image_regions) == ["a"]
    assert _codes(metadata) == ["JPEG_STRUCTURE_DAMAGED"]


def test_xmp_after_image_data_is_not_read(tmp_path):
    image = _SOI + _segment(0xDA, b"\0" * 10) + _EOI
    path = tmp_path / "image.jpg"
    path.write_bytes(image + _standard(_xmp(_regions("late"))))

    assert not load_metadata_file(path).image_regions


@pytest.mark.parametrize("data", [b"\x89PNG\r\n\x1a\n", b"II*\0", b"", b"not an image"])
def test_other_image_formats_need_a_metadata_tool(tmp_path, data):
    path = tmp_path / "image.png"
    path.write_bytes(data + _xmp(_regions("a")))

    with pytest.raises(ValueError, match="--tool exiftool"):
        load_metadata_file(path)


def test_jpeg_is_detected_by_content_not_suffix(tmp_path):
    path = tmp_path / "image.png"
    path.write_bytes(_SOI + _standard(_xmp(_regions("a"))) + _EOI)

    assert _ids(load_metadata_file(path).image_regions) == ["a"]


@pytest.mark.parametrize(
    "segments",
    [
        pytest.param(_split(_regions("std"), _regions("ext")), id="standard-and-extended"),
        pytest.param(_split(_regions("a") + _depth("a"), _depth("x")), id="depth-order-twice"),
        pytest.param(_standard(_xmp(_regions("first"))) + _standard(_xmp(_regions("second"))), id="two-segments"),
        pytest.param(_standard(_xmp(_regions("app1"))) + _photoshop(_xmp(_regions("ps"))), id="photoshop"),
    ],
)
def test_same_copy_as_exiftool(minimal_jpeg: bytes, tmp_path: Path, segments: bytes):
    exiftool = shutil.which("exiftool")
    if exiftool is None:
        pytest.skip("exiftool must be installed")

    built_in = _load(tmp_path, segments, minimal_jpeg)
    by_exiftool = run_metadata_tool(tmp_path / "image.jpg", "exiftool", executable=exiftool, standard=DRAFT_STANDARD)

    assert _ids(built_in.image_regions) == _ids(by_exiftool.image_regions)
    assert built_in.image_regions.depth_order == by_exiftool.image_regions.depth_order
    assert [_ids(item) for item in built_in.ignored_image_regions] == [
        _ids(item) for item in by_exiftool.ignored_image_regions
    ]
    assert built_in.ignored_depth_orders == by_exiftool.ignored_depth_orders


def test_validate_report_shows_ignored_copy_and_read_warning(tmp_path, capsys):
    from iptc_iris.cli import main

    path = tmp_path / "image.jpg"
    path.write_bytes(_SOI + _split(_regions("std"), _regions("ext1", "ext2")) + _EOI)

    main(["validate", str(path), "--color", "never", "--standard", DRAFT_STANDARD])
    output = capsys.readouterr().out

    assert "Region 1 of 2: rId 'ext1', no regionBoundary" in output
    file_section = output.split("File and region list:\n", 1)[1]
    assert "1 further Image Region copy in the file not used (see warnings)." in file_section
    assert "WARNING DUPLICATE_XMP_PROPERTY" in file_section
