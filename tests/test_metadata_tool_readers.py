"""ExifTool, Exiv2, and XMP sidecar input must produce the same canonical Image Region data."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from iptc_iris import DEFAULT_STANDARD, DRAFT_STANDARD, normalize_metadata, parse_xmp
from iptc_iris.io import run_metadata_tool, write_image_regions
from iptc_iris.models import ValidationIssue

# IPTC's example images are not part of the repository. Tests that read them run only when the
# images have been placed in example_data/ locally.
EXAMPLE_DATA = Path(__file__).resolve().parents[1] / "example_data"

EXIV2_STYLE_XMP = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:dc="http://purl.org/dc/elements/1.1/">
   <Iptc4xmpExt:ImageRegion>
    <rdf:Bag>
     <rdf:li>
      <rdf:Description Iptc4xmpExt:rId="a">
       <Iptc4xmpExt:RegionBoundary>
        <rdf:Description Iptc4xmpExt:rbShape="polygon" Iptc4xmpExt:rbUnit="relative">
         <Iptc4xmpExt:rbVertices>
          <rdf:Seq>
           <rdf:li Iptc4xmpExt:rbX="0.1" Iptc4xmpExt:rbY="0.1"/>
           <rdf:li Iptc4xmpExt:rbX="0.3" Iptc4xmpExt:rbY="0.1"/>
           <rdf:li Iptc4xmpExt:rbX="0.3" Iptc4xmpExt:rbY="0.3"/>
          </rdf:Seq>
         </Iptc4xmpExt:rbVertices>
        </rdf:Description>
       </Iptc4xmpExt:RegionBoundary>
       <Iptc4xmpExt:rCtype>
        <rdf:Bag>
         <rdf:li rdf:parseType="Resource">
          <xmp:Identifier>
           <rdf:Bag><rdf:li>https://example.org/one</rdf:li><rdf:li>https://example.org/two, three</rdf:li></rdf:Bag>
          </xmp:Identifier>
         </rdf:li>
        </rdf:Bag>
       </Iptc4xmpExt:rCtype>
       <dc:description>
        <rdf:Alt><rdf:li xml:lang="x-default">  Text with spaces  </rdf:li><rdf:li xml:lang="de">Text</rdf:li></rdf:Alt>
       </dc:description>
      </rdf:Description>
     </rdf:li>
     <rdf:li>
      <rdf:Description Iptc4xmpExt:rId="b">
       <Iptc4xmpExt:RegionBoundary Iptc4xmpExt:rbShape="rectangle" Iptc4xmpExt:rbUnit="relative"
        Iptc4xmpExt:rbX="0.5" Iptc4xmpExt:rbY="0.5" Iptc4xmpExt:rbW="0.1" Iptc4xmpExt:rbH="0.1"/>
      </rdf:Description>
     </rdf:li>
    </rdf:Bag>
   </Iptc4xmpExt:ImageRegion>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""


def test_xmp_parser_reads_exiv2_style_structures():
    regions = parse_xmp(EXIV2_STYLE_XMP)["imageRegion"]

    assert regions[0]["rId"] == "a"
    assert regions[0]["regionBoundary"]["rbVertices"] == [
        {"rbX": 0.1, "rbY": 0.1},
        {"rbX": 0.3, "rbY": 0.1},
        {"rbX": 0.3, "rbY": 0.3},
    ]
    assert regions[0]["rCtype"] == [{"identifiers": ["https://example.org/one", "https://example.org/two, three"]}]
    assert regions[0]["XMP-dc:Description"] == {"x-default": "  Text with spaces  ", "de": "Text"}
    assert regions[1]["regionBoundary"] == {
        "rbShape": "rectangle",
        "rbUnit": "relative",
        "rbX": 0.5,
        "rbY": 0.5,
        "rbW": 0.1,
        "rbH": 0.1,
    }


def test_exiftool_language_suffix_keys_are_folded_for_langalt_fields():
    metadata = normalize_metadata(
        {
            "imageRegion": [
                {
                    "rId": "a",
                    "Name": "Name",
                    "Name-de": "Name de",
                    "XMP-dc:Description": "Desc",
                    "XMP-dc:Description-de": "Beschreibung",
                    "XMP-iptcExt:PersonInImage": ["Doe, John"],
                    "regionBoundary": {"rbShape": "point", "rbUnit": "relative", "rbCoordinates": "[0.5,0.5]"},
                }
            ]
        },
        standard=DRAFT_STANDARD,
    )

    region = metadata.as_dict()["imageRegion"][0]
    assert region["name"] == {"x-default": "Name", "de": "Name de"}
    assert region["XMP-dc:Description"] == {"x-default": "Desc", "de": "Beschreibung"}
    assert "XMP-dc:Description-de" not in region


def _square(x: float, y: float, size: float) -> list[list[float]]:
    return [[x, y], [x + size, y], [x + size, y + size], [x, y + size], [x, y]]


RICH_DOCUMENT = {
    "imageRegion": [
        {
            "rId": "a",
            "rMemberOf": "b",
            "name": {"x-default": 'Front 日本, "q"', "de": "Vorne"},
            "rCtype": [
                {
                    "identifiers": ["https://example.org/one", "https://example.org/two, with comma"],
                    "name": {"x-default": "type"},
                }
            ],
            "XMP-dc:Description": {"x-default": "Desc", "de": "Beschreibung"},
            "XMP-iptcExt:PersonInImage": ["Doe, John", "Roe, Jane"],
            "regionBoundary": {
                "rbShape": "multipolygon",
                "rbUnit": "relative",
                "rbCoordinates": json.dumps(
                    [[_square(0.1, 0.1, 0.3), _square(0.15, 0.15, 0.05)], [_square(0.6, 0.6, 0.1)]]
                ),
                "rbMbPartDetails": [{"rbMbPdPartIndex": 1, "rbMbPdPartId": "p2", "rbMbPdPartName": "lower, right"}],
            },
        },
        {
            "rId": "b",
            "regionBoundary": {
                "rbShape": "polygon",
                "rbUnit": "relative",
                "rbVertices": [{"rbX": 0.1, "rbY": 0.7}, {"rbX": 0.2, "rbY": 0.7}, {"rbX": 0.2, "rbY": 0.8}],
            },
        },
        {
            "rId": "c",
            "regionBoundary": {"rbShape": "circle", "rbUnit": "pixel", "rbX": 100, "rbY": 100, "rbRx": 20},
        },
    ],
    "imageRegionDepthOrder": ["c", "a"],
    "imageWidth": 2529,
    "imageHeight": 1691,
}


def _canonical(metadata) -> dict:
    data = metadata.as_dict()
    for region in data["imageRegion"]:
        boundary = region["regionBoundary"]
        if isinstance(boundary.get("rbCoordinates"), str):
            boundary["rbCoordinates"] = json.loads(boundary["rbCoordinates"])
    return data


@pytest.mark.parametrize("writer", ["exiftool", "exiv2"])
def test_exiftool_and_exiv2_read_the_same_data(minimal_jpeg: bytes, tmp_path: Path, writer: str):
    exiftool = shutil.which("exiftool")
    exiv2 = shutil.which("exiv2")
    if exiftool is None or exiv2 is None:
        pytest.skip("exiftool and exiv2 must both be installed")
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg)

    write_image_regions(
        image, RICH_DOCUMENT, executable=exiftool if writer == "exiftool" else exiv2, tool=writer, standard=DRAFT_STANDARD
    )
    by_exiftool = _canonical(run_metadata_tool(image, "exiftool", executable=exiftool, standard=DRAFT_STANDARD))
    by_exiv2 = _canonical(run_metadata_tool(image, "exiv2", executable=exiv2, standard=DRAFT_STANDARD))

    assert by_exiftool == by_exiv2
    assert by_exiv2["imageWidth"] == 1
    first = by_exiv2["imageRegion"][0]
    expected = RICH_DOCUMENT["imageRegion"][0]
    assert first["rCtype"][0]["identifiers"] == expected["rCtype"][0]["identifiers"]
    assert first["XMP-iptcExt:PersonInImage"] == ["Doe, John", "Roe, Jane"]
    assert first["XMP-dc:Description"] == {"x-default": "Desc", "de": "Beschreibung"}
    assert first["regionBoundary"]["rbMbPartDetails"] == expected["regionBoundary"]["rbMbPartDetails"]
    assert by_exiv2["imageRegionDepthOrder"] == ["c", "a"]


@pytest.mark.parametrize("image_name", ["photo-4iptc-heads.jpg", "photo-stalactite-stalagmite.jpg"])
def test_exiftool_and_exiv2_read_example_images_identically(image_name: str):
    exiftool = shutil.which("exiftool")
    exiv2 = shutil.which("exiv2")
    if exiftool is None or exiv2 is None:
        pytest.skip("exiftool and exiv2 must both be installed")
    image = EXAMPLE_DATA / image_name
    if not image.exists():
        pytest.skip(f"IPTC example image {image_name} is not available locally")

    by_exiftool = run_metadata_tool(image, "exiftool", executable=exiftool, standard=DRAFT_STANDARD).as_diagnostic_dict()
    by_exiv2 = run_metadata_tool(image, "exiv2", executable=exiv2, standard=DRAFT_STANDARD).as_diagnostic_dict()

    assert by_exiftool == by_exiv2


def _fake_exiv2(monkeypatch, summary_exit_code: int = 0, xmp: str = "", stderr: str = "") -> list[list[str]]:
    """Let `exiv2 -eX-` print `xmp` and `stderr`, and `exiv2 -ps` print a summary with the given exit code."""

    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(command)
        if "-ps" in command:
            stdout = "File name       : image.jpg\nImage size      : 640 x 480\n"
            summary_stderr = "image.jpg: No Exif data found in the file\n" if summary_exit_code == 253 else "error\n"
            return subprocess.CompletedProcess(command, summary_exit_code, stdout=stdout, stderr=summary_stderr)
        return subprocess.CompletedProcess(command, 0, stdout=xmp, stderr=stderr)

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    return commands


_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff\xd9"


@pytest.mark.parametrize("content", [_PNG, _JPEG], ids=["png", "jpeg"])
def test_exiv2_reads_image_size_from_files_without_exif(monkeypatch, tmp_path, content):
    image = tmp_path / "image"
    image.write_bytes(content)
    _fake_exiv2(monkeypatch, summary_exit_code=253)

    metadata = run_metadata_tool(image, "exiv2", executable="exiv2")

    assert (metadata.image_width, metadata.image_height) == (640, 480)
    assert metadata.source_format == "exiv2"


def test_exiv2_summary_errors_other_than_missing_exif_still_raise(monkeypatch, tmp_path):
    image = tmp_path / "image.png"
    image.write_bytes(_PNG)
    _fake_exiv2(monkeypatch, summary_exit_code=255)

    with pytest.raises(subprocess.CalledProcessError):
        run_metadata_tool(image, "exiv2", executable="exiv2")


def test_exiv2_reads_other_formats_from_the_parsed_xmp(monkeypatch, tmp_path):
    image = tmp_path / "image.png"
    image.write_bytes(_PNG)
    commands = _fake_exiv2(monkeypatch, xmp=(_REGION_XMP % ("", "a")))

    metadata = run_metadata_tool(image, "exiv2", executable="exiv2")

    assert [region["rId"] for region in metadata.as_diagnostic_dict()["imageRegion"]] == ["a"]
    assert commands[0][1:] == ["-eX-", str(image)]
    assert metadata.source_issues == ()


def test_exiv2_messages_become_source_issues(monkeypatch, tmp_path):
    image = tmp_path / "image.png"
    image.write_bytes(_PNG)
    _fake_exiv2(
        monkeypatch,
        xmp='<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n',
        stderr="Error: XMP Toolkit error 203: Duplicate property or field node\n"
        "Warning: Failed to decode XMP metadata.\nWarning: Directory Canon has an unexpected next pointer.\n",
    )

    metadata = run_metadata_tool(image, "exiv2", executable="exiv2")

    assert not metadata.image_regions
    assert [(issue.severity, issue.code, issue.path) for issue in metadata.source_issues] == [
        ("warning", "METADATA_TOOL_WARNING", "imageRegion"),
        ("warning", "METADATA_TOOL_WARNING", "imageRegion"),
        ("info", "METADATA_TOOL_WARNING", ""),
    ]
    assert metadata.source_issues[1].message == "Exiv2: Warning: Failed to decode XMP metadata."


def test_exiv2_reads_extended_xmp_of_jpeg_files(minimal_jpeg: bytes, tmp_path: Path):
    """Exiv2 itself returns either the standard or the Extended XMP of a JPEG, never both."""

    exiv2 = shutil.which("exiv2")
    if exiv2 is None:
        pytest.skip("exiv2 must be installed")
    extended = (_REGION_XMP % ("", "extended")).encode()
    guid = hashlib.md5(extended).hexdigest().upper()
    depth = (
        "<Iptc4xmpExt:ImageRegionDepthOrder><rdf:Seq><rdf:li>extended</rdf:li></rdf:Seq>"
        "</Iptc4xmpExt:ImageRegionDepthOrder>"
    )
    standard = (
        "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
        "<rdf:Description rdf:about='' xmlns:Iptc4xmpExt='http://iptc.org/std/Iptc4xmpExt/2008-02-29/'"
        f" xmlns:xmpNote='http://ns.adobe.com/xmp/note/' xmpNote:HasExtendedXMP='{guid}'>{depth}"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
    ).encode()
    segments = _jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + standard) + _jpeg_segment(
        0xE1,
        b"http://ns.adobe.com/xmp/extension/\0" + guid.encode() + struct.pack(">II", len(extended), 0) + extended,
    )
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg[:2] + segments + minimal_jpeg[2:])

    metadata = run_metadata_tool(image, "exiv2", executable=exiv2, standard=DRAFT_STANDARD)

    assert [region["rId"] for region in metadata.as_diagnostic_dict()["imageRegion"]] == ["extended"]
    assert metadata.image_regions.depth_order == ["extended"]
    assert (metadata.image_width, metadata.image_height) == (1, 1)
    assert metadata.source_format == "exiv2"


def _fake_exiftool_read(monkeypatch, document: dict) -> list[str]:
    """Let ExifTool print `document` as its JSON output and return the arguments it received."""

    arguments: list[str] = []

    def fake_run(command, **kwargs):
        arguments.extend(kwargs["input"].splitlines())
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps([document]), stderr="")

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    return arguments


def test_exiftool_read_arguments(monkeypatch):
    arguments = _fake_exiftool_read(monkeypatch, {"SourceFile": "image.jpg"})

    run_metadata_tool("image.jpg", "exiftool", executable="exiftool")

    # -m: without it ExifTool reads only the first 1000 items of a list, e.g. polygon vertices.
    # -a -G1:4: further instances of a tag (second warning, second XMP source) become CopyN keys.
    assert arguments[2:7] == ["-j", "-G1:4", "-a", "-struct", "-m"]


_RECTANGLE = {"RbShape": "rectangle", "RbUnit": "relative", "RbX": 0.1, "RbY": 0.1, "RbW": 0.2, "RbH": 0.2}


def test_exiftool_copy_keys_do_not_change_the_metadata(monkeypatch):
    document = {
        "SourceFile": "image.jpg",
        "XMP-iptcExt:ImageRegion": [{"RId": "a", "RegionBoundary": _RECTANGLE}],
        "XMP-dc:Title": "Title",
        "XMP-dc:Copy1:Title": "Other title",
        "XMP-iptcExt:Copy1:ImageRegion": [{"RId": "old", "RegionBoundary": _RECTANGLE}],
    }
    _fake_exiftool_read(monkeypatch, document)

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool")

    assert [region["rId"] for region in metadata.as_dict()["imageRegion"]] == ["a"]
    assert not any(":Copy" in key for key in metadata.raw[0])
    # Only Image Region and depth order copies are kept, not other tags such as XMP-dc:Title.
    assert [[r["rId"] for r in item.as_diagnostic_dict_list()] for item in metadata.ignored_image_regions] == [["old"]]
    assert metadata.ignored_depth_orders == ()


def test_exiftool_duplicate_image_region_is_reported(monkeypatch):
    _fake_exiftool_read(
        monkeypatch,
        {
            "SourceFile": "image.jpg",
            "XMP-iptcExt:ImageRegion": [{"RId": "a", "RegionBoundary": _RECTANGLE}],
            "XMP-iptcExt:Copy1:ImageRegion": [{"RId": "old1"}, {"RId": "old2"}],
            "XMP-iptcExt:ImageRegionDepthOrder": ["a"],
            "XMP-iptcExt:Copy1:ImageRegionDepthOrder": ["old2", "old1"],
        },
    )

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool", standard=DRAFT_STANDARD)

    issues = {issue.path: issue for issue in metadata.source_issues}
    assert [issue.code for issue in metadata.source_issues] == ["DUPLICATE_XMP_PROPERTY", "DUPLICATE_XMP_PROPERTY"]
    assert "ignored: 2 region(s) [old1, old2]" in issues["imageRegion"].message
    assert "ignored: [old2, old1]" in issues["imageRegionDepthOrder"].message
    assert all(issue.severity == "warning" for issue in metadata.source_issues)
    assert [[r["rId"] for r in item.as_diagnostic_dict_list()] for item in metadata.ignored_image_regions] == [
        ["old1", "old2"]
    ]
    assert metadata.ignored_depth_orders == (["old2", "old1"],)
    assert metadata.with_standard(DEFAULT_STANDARD).ignored_depth_orders == (["old2", "old1"],)


def test_exiftool_read_without_copies_has_no_ignored_copies(monkeypatch):
    _fake_exiftool_read(
        monkeypatch,
        {"SourceFile": "image.jpg", "XMP-iptcExt:ImageRegion": [{"RId": "a", "RegionBoundary": _RECTANGLE}]},
    )

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool")

    assert metadata.ignored_image_regions == ()
    assert metadata.ignored_depth_orders == ()


def test_exiftool_unplaced_image_region_values_are_reported(monkeypatch):
    # A second ImageRegion property in the same packet: ExifTool prints the values
    # it cannot place in the structure as flat keys, even with -m.
    _fake_exiftool_read(
        monkeypatch,
        {
            "SourceFile": "image.jpg",
            "XMP-iptcExt:ImageRegion": [{"RId": "a2", "RegionBoundary": _RECTANGLE}],
            "XMP-iptcExt:ImageRegionID": "a1",
            "XMP-iptcExt:ImageRegionDepthOrder": ["a2"],
        },
    )

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool", standard=DRAFT_STANDARD)

    assert [(issue.code, issue.path) for issue in metadata.source_issues] == [
        ("IMAGE_REGION_NOT_FULLY_READ", "imageRegion")
    ]
    assert "XMP-iptcExt:ImageRegionID" in metadata.source_issues[0].message


def test_exiftool_every_warning_is_reported(monkeypatch):
    _fake_exiftool_read(
        monkeypatch,
        {
            "SourceFile": "image.jpg",
            "ExifTool:Warning": "Ignored non-standard extended XMP (GUID 0123)",
            "ExifTool:Copy1:Warning": "Bad MakerNotes directory",
        },
    )

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool")

    assert [(issue.severity, issue.message) for issue in metadata.source_issues] == [
        ("warning", "ExifTool: Ignored non-standard extended XMP (GUID 0123)"),
        ("info", "ExifTool: Bad MakerNotes directory"),
    ]


@pytest.mark.parametrize(
    ("warning", "severity", "path"),
    [
        ("Ignored non-standard extended XMP (GUID 0123)", "warning", "imageRegion"),
        ("[Minor] Extracted only 1000 Iptc4xmpExt:ImageRegionRegionBoundaryRbVertices items", "warning", "imageRegion"),
        (
            "Duplicate XMP property: Iptc4xmpExt:ImageRegionDepthOrder/rdf:Seq/rdf:li 10",
            "warning",
            "imageRegionDepthOrder",
        ),
        ("Bad MakerNotes directory", "info", ""),
    ],
)
def test_exiftool_read_warnings_become_source_issues(monkeypatch, warning: str, severity: str, path: str):
    region = {
        "RId": "a",
        "RegionBoundary": {"RbShape": "rectangle", "RbUnit": "relative", "RbX": 0.1, "RbY": 0.1, "RbW": 0.2, "RbH": 0.2},
    }
    _fake_exiftool_read(
        monkeypatch, {"SourceFile": "image.jpg", "XMP-iptcExt:ImageRegion": [region], "ExifTool:Warning": warning}
    )

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool")

    issue = ValidationIssue(severity, "METADATA_TOOL_WARNING", path, f"ExifTool: {warning}")
    assert metadata.source_issues == (issue,)
    assert issue in metadata.validate()
    assert issue in metadata.validation_result().issues
    assert (issue in metadata.warnings) == (severity == "warning")
    assert metadata.valid
    assert metadata.with_standard(DRAFT_STANDARD).source_issues == (issue,)


def test_exiftool_read_warning_is_kept_without_image_regions(monkeypatch):
    _fake_exiftool_read(monkeypatch, {"SourceFile": "image.jpg", "ExifTool:Warning": "Ignored non-standard extended XMP"})

    metadata = run_metadata_tool("image.jpg", "exiftool", executable="exiftool")

    assert [issue.code for issue in metadata.validate()] == ["METADATA_TOOL_WARNING", "NO_IMAGE_REGION"]
    assert [issue.code for issue in metadata.warnings] == ["METADATA_TOOL_WARNING", "NO_IMAGE_REGION"]


def test_exiftool_reads_polygons_with_more_than_1000_vertices(minimal_jpeg: bytes, tmp_path: Path):
    exiftool = shutil.which("exiftool")
    if exiftool is None:
        pytest.skip("exiftool must be installed")
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg)
    count = 1200
    vertices = [
        {
            "rbX": round(0.5 + 0.4 * math.cos(2 * math.pi * i / count), 4),
            "rbY": round(0.5 + 0.4 * math.sin(2 * math.pi * i / count), 4),
        }
        for i in range(count)
    ]
    region = {"rId": "big", "regionBoundary": {"rbShape": "polygon", "rbUnit": "relative", "rbVertices": vertices}}
    write_image_regions(image, {"imageRegion": [region]}, executable=exiftool)

    metadata = run_metadata_tool(image, "exiftool", executable=exiftool)

    assert len(metadata.as_dict()["imageRegion"][0]["regionBoundary"]["rbVertices"]) == count
    assert metadata.source_issues == ()


_REGION_XMP = (
    "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
    "<rdf:Description rdf:about='' xmlns:Iptc4xmpExt='http://iptc.org/std/Iptc4xmpExt/2008-02-29/'%s>"
    "<Iptc4xmpExt:ImageRegion><rdf:Bag><rdf:li rdf:parseType='Resource'><Iptc4xmpExt:rId>%s</Iptc4xmpExt:rId>"
    "</rdf:li></rdf:Bag></Iptc4xmpExt:ImageRegion></rdf:Description></rdf:RDF></x:xmpmeta>"
)


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def test_exiftool_reports_image_region_in_standard_and_extended_xmp(minimal_jpeg: bytes, tmp_path: Path):
    """A JPEG whose standard and Extended XMP both hold an ImageRegion, e.g. after an
    Exiv2 write: Exiv2 rewrites only the standard XMP and keeps the Extended XMP."""

    exiftool = shutil.which("exiftool")
    if exiftool is None:
        pytest.skip("exiftool must be installed")
    extended = (_REGION_XMP % ("", "extended")).encode()
    guid = hashlib.md5(extended).hexdigest().upper()
    standard = (
        _REGION_XMP % (f" xmlns:xmpNote='http://ns.adobe.com/xmp/note/' xmpNote:HasExtendedXMP='{guid}'", "standard")
    ).encode()
    segments = _jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + standard) + _jpeg_segment(
        0xE1,
        b"http://ns.adobe.com/xmp/extension/\0" + guid.encode() + struct.pack(">II", len(extended), 0) + extended,
    )
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg[:2] + segments + minimal_jpeg[2:])

    metadata = run_metadata_tool(image, "exiftool", executable=exiftool)

    # ExifTool returns the Extended XMP copy; the standard XMP copy must not vanish silently.
    assert [region["rId"] for region in metadata.as_diagnostic_dict()["imageRegion"]] == ["extended"]
    assert [(issue.code, issue.path) for issue in metadata.source_issues] == [("DUPLICATE_XMP_PROPERTY", "imageRegion")]
    assert "[standard]" in metadata.source_issues[0].message
    # The standard XMP copy is kept complete, so callers can offer it instead.
    (ignored,) = metadata.ignored_image_regions
    assert [region["rId"] for region in ignored.as_diagnostic_dict_list()] == ["standard"]


def test_exiftool_reports_image_region_in_two_png_xmp_chunks(tmp_path: Path):
    exiftool = shutil.which("exiftool")
    if exiftool is None:
        pytest.skip("exiftool must be installed")

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    def xmp_chunk(region_id: str) -> bytes:
        return chunk(b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0" + (_REGION_XMP % ("", region_id)).encode())

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + xmp_chunk("first")
        + xmp_chunk("second")
        + chunk(b"IDAT", zlib.compress(b"\0\0"))
        + chunk(b"IEND", b"")
    )
    image = tmp_path / "image.png"
    image.write_bytes(png)

    metadata = run_metadata_tool(image, "exiftool", executable=exiftool)

    assert len(metadata.as_diagnostic_dict()["imageRegion"]) == 1
    assert [(issue.code, issue.path) for issue in metadata.source_issues] == [("DUPLICATE_XMP_PROPERTY", "imageRegion")]
