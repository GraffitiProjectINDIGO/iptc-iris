from __future__ import annotations

import hashlib
import math
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from conftest import expand_exiv2_command_file

from iptc_iris import IptcProperty, IptcPropertyRegistry
from iptc_iris.io import run_metadata_tool, write_image_regions

# IPTC's example image is not part of the repository; place it in example_data/ to run this test.
EXAMPLE_IMAGE = Path(__file__).resolve().parents[1] / "example_data" / "photo-4iptc-heads.jpg"


@pytest.mark.parametrize("tool", ["exiftool", "exiv2"])
def test_run_metadata_tool_with_installed_executable(tool: str):
    executable = shutil.which(tool)
    if executable is None:
        pytest.skip(f"{tool} is not installed")
    if not EXAMPLE_IMAGE.exists():
        pytest.skip("IPTC example image photo-4iptc-heads.jpg is not available locally")

    metadata = run_metadata_tool(EXAMPLE_IMAGE, tool, executable=executable)
    data = metadata.as_dict()

    assert metadata.valid
    assert "imageRegion" in data
    assert len(data["imageRegion"]) == 4
    assert data["imageRegion"][0]["name"] == {"x-default": "Speaker"}


def test_write_image_regions_preserves_caller_region_shape(capture_tool_calls, tmp_path: Path):
    image = tmp_path / "image.jpg"
    image.write_bytes(b"")
    region = {
        "rId": "region-1",
        "name": {"x-default": "Region name", "de": "Regionsname"},
        "rCtype": [{"identifiers": ["type-uri"], "name": "type name"}],
        "rRole": [{"identifiers": ["role-uri"], "name": "role name"}],
        "XMP-iptcExt:Contributor": [
            {"identifiers": ["person-uri"], "name": "Person Name", "role": ["contributor-role-uri"]}
        ],
        "XMP-dc:Description": {"x-default": "Description text", "de": "Beschreibung"},
        "XMP-dc:Title": {"x-default": "Transcription text", "de": "Transkription"},
        "regionBoundary": {
            "rbShape": "rectangle",
            "rbUnit": "pixel",
            "rbX": 1,
            "rbY": 2,
            "rbW": 3,
            "rbH": 4,
        },
    }

    write_image_regions(image, [region], executable="exiftool", validate=False)

    call = capture_tool_calls[-1]
    assert call.command[-2:] == ["-@", "-"]
    assert call.arguments[-1] == str(image.absolute())
    image_region_arg = call.region_argument
    assert image_region_arg is not None
    assert "RId= region-1" in image_region_arg
    assert "Name-x-default= Region name" in image_region_arg
    assert "Name-de= Regionsname" in image_region_arg
    assert "RCtype= [{Identifier= [type-uri], Name= type name}]" in image_region_arg
    assert "RRole= [{Identifier= [role-uri], Name= role name}]" in image_region_arg
    assert (
        "XMP-iptcExt:Contributor= [{Identifier= [person-uri], Name= Person Name, Role= [contributor-role-uri]}]"
        in image_region_arg
    )
    assert "XMP-dc:Description-x-default= Description text" in image_region_arg
    assert "XMP-dc:Description-de= Beschreibung" in image_region_arg
    assert "XMP-dc:Title-x-default= Transcription text" in image_region_arg
    assert "XMP-dc:Title-de= Transkription" in image_region_arg
    assert "Name= {x-default= type name}" not in image_region_arg
    assert "XMP-dc:Description= {x-default= Description text" not in image_region_arg


def test_write_image_regions_can_emit_exiv2_commands(monkeypatch, tmp_path: Path):
    completed = subprocess.CompletedProcess(["exiv2"], 0, stdout="", stderr="")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((expand_exiv2_command_file(command), kwargs))
        return completed

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    image = tmp_path / "image.jpg"
    image.write_bytes(b"")
    region = {
        "rId": "region-1",
        "name": {"x-default": "Region name", "de": "Regionsname"},
        "rCtype": [{"identifiers": ["type-uri"], "name": "type name"}],
        "rRole": [{"identifiers": ["role-uri"], "name": "role name"}],
        "XMP-iptcExt:Contributor": [
            {"identifiers": ["person-uri"], "name": "Person Name", "role": ["contributor-role-uri"]}
        ],
        "XMP-dc:Description": {"x-default": "Description text", "de": "Beschreibung"},
        "XMP-dc:Title": {"x-default": "Transcription text", "de": "Transkription"},
        "regionBoundary": {
            "rbShape": "rectangle",
            "rbUnit": "pixel",
            "rbX": 1,
            "rbY": 2,
            "rbW": 3,
            "rbH": 4,
        },
    }

    result = write_image_regions(image, [region], executable="exiv2", tool="exiv2", validate=False)

    assert result is completed
    command, kwargs = calls[-1]
    assert '-Mset Xmp.iptcExt.ImageRegion XmpText type="Bag"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1] XmpText type="Struct"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:rId XmpText "region-1"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:Name LangAlt "lang="x-default" Region name"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:Name LangAlt "lang="de" Regionsname"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/dc:description LangAlt "lang="de" Beschreibung"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/dc:title LangAlt "lang="de" Transkription"' in command
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:Contributor XmpText type="Bag"' in command
    contributor = "Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:Contributor[1]"
    assert f'-Mset {contributor}/xmp:Identifier XmpText type="Bag"' in command
    assert f'-Mset {contributor}/xmp:Identifier[1] XmpText "person-uri"' in command
    assert f'-Mset {contributor}/Iptc4xmpExt:Role XmpText type="Bag"' in command
    assert f'-Mset {contributor}/Iptc4xmpExt:Role[1] XmpText "contributor-role-uri"' in command
    assert not any(arg.startswith("-Madd") for arg in command)
    assert kwargs["input"] == ""


def test_write_image_regions_uses_passed_registry_for_exiv2(monkeypatch, tmp_path: Path):
    completed = subprocess.CompletedProcess(["exiv2"], 0, stdout="", stderr="")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((expand_exiv2_command_file(command), kwargs))
        return completed

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    registry = IptcPropertyRegistry(
        {
            "XMP-iptcExt:CustomLangAlt": IptcProperty(
                stable_key="XMP-iptcExt:CustomLangAlt",
                xmp_id="Iptc4xmpExt:CustomLangAlt",
                exiv2_path="Iptc4xmpExt:CustomLangAlt",
                writer_type="LangAlt",
            )
        }
    )
    image = tmp_path / "image.jpg"
    image.write_bytes(b"")
    region = {
        "XMP-iptcExt:CustomLangAlt": {"x-default": "Custom text", "de": "Eigener Text"},
        "regionBoundary": {
            "rbShape": "rectangle",
            "rbUnit": "relative",
            "rbX": 0.1,
            "rbY": 0.2,
            "rbW": 0.3,
            "rbH": 0.4,
        },
    }

    result = write_image_regions(
        image,
        [region],
        executable="exiv2",
        tool="exiv2",
        validate=False,
        registry=registry,
    )

    assert result is completed
    command, _kwargs = calls[-1]
    assert '-Mset Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:CustomLangAlt LangAlt "lang="de" Eigener Text"' in command


def test_write_image_regions_rejects_unregistered_exiv2_region_extra(monkeypatch, tmp_path: Path):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((expand_exiv2_command_file(command), kwargs))
        return subprocess.CompletedProcess(["exiv2"], 0, stdout="", stderr="")

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    image = tmp_path / "image.jpg"
    image.write_bytes(b"")
    region = {
        "XMP-iptcExt:MissingFromRegistry": "value",
        "regionBoundary": {
            "rbShape": "rectangle",
            "rbUnit": "relative",
            "rbX": 0.1,
            "rbY": 0.2,
            "rbW": 0.3,
            "rbH": 0.4,
        },
    }

    with pytest.raises(ValueError, match=r"imageRegion\[0\]\.XMP-iptcExt:MissingFromRegistry"):
        write_image_regions(
            image,
            [region],
            executable="exiv2",
            tool="exiv2",
            validate=False,
            registry=IptcPropertyRegistry(),
        )

    assert calls == []


def _polygon_region(vertex_count: int) -> dict:
    vertices = [
        {
            "rbX": round(0.5 + 0.4 * math.cos(2 * math.pi * i / vertex_count), 6),
            "rbY": round(0.5 + 0.4 * math.sin(2 * math.pi * i / vertex_count), 6),
        }
        for i in range(vertex_count)
    ]
    return {"rId": "big", "regionBoundary": {"rbShape": "polygon", "rbUnit": "relative", "rbVertices": vertices}}


def _jpeg_with_extended_xmp(minimal_jpeg: bytes, extended_body: str) -> bytes:
    extended = (
        "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
        "<rdf:Description rdf:about='' xmlns:Iptc4xmpExt='http://iptc.org/std/Iptc4xmpExt/2008-02-29/'"
        f" xmlns:dc='http://purl.org/dc/elements/1.1/'>{extended_body}</rdf:Description></rdf:RDF></x:xmpmeta>"
    ).encode()
    guid = hashlib.md5(extended).hexdigest().upper()
    standard = (
        "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
        "<rdf:Description rdf:about='' xmlns:xmpNote='http://ns.adobe.com/xmp/note/'"
        f" xmpNote:HasExtendedXMP='{guid}'/></rdf:RDF></x:xmpmeta>"
    ).encode()

    def segment(payload: bytes) -> bytes:
        return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload

    segments = segment(b"http://ns.adobe.com/xap/1.0/\0" + standard) + segment(
        b"http://ns.adobe.com/xmp/extension/\0" + guid.encode() + struct.pack(">II", len(extended), 0) + extended
    )
    return minimal_jpeg[:2] + segments + minimal_jpeg[2:]


@pytest.mark.parametrize(
    "extended_body",
    [
        "<Iptc4xmpExt:ImageRegion><rdf:Bag><rdf:li rdf:parseType='Resource'><Iptc4xmpExt:rId>old</Iptc4xmpExt:rId>"
        "</rdf:li></rdf:Bag></Iptc4xmpExt:ImageRegion>",
        "<Iptc4xmpExt:ImageRegionDepthOrder><rdf:Seq><rdf:li>old</rdf:li></rdf:Seq></Iptc4xmpExt:ImageRegionDepthOrder>",
    ],
    ids=["regions", "depth-order"],
)
def test_exiv2_write_refuses_jpeg_with_image_regions_in_extended_xmp(
    monkeypatch, minimal_jpeg: bytes, tmp_path: Path, extended_body: str
):
    """Exiv2 would keep the Extended XMP, whose old Image Region data other readers still prefer."""

    image = tmp_path / "image.jpg"
    image.write_bytes(_jpeg_with_extended_xmp(minimal_jpeg, extended_body))
    original = image.read_bytes()

    def unexpected_run(*args, **kwargs):
        pytest.fail("Exiv2 must not run for a JPEG with Image Region data in its Extended XMP")

    monkeypatch.setattr("iptc_iris.io.subprocess.run", unexpected_run)
    with pytest.raises(ValueError, match="Image Region data in its Extended XMP, which Exiv2 cannot update"):
        write_image_regions(image, [_polygon_region(4)], executable="exiv2", tool="exiv2", keep_original=True)

    assert image.read_bytes() == original
    assert not Path(f"{image}_original").exists()


def test_exiv2_write_allows_extended_xmp_without_image_regions(minimal_jpeg: bytes, tmp_path: Path):
    executable = shutil.which("exiv2")
    if executable is None:
        pytest.skip("exiv2 is not installed")
    image = tmp_path / "image.jpg"
    image.write_bytes(_jpeg_with_extended_xmp(minimal_jpeg, "<dc:source>other metadata</dc:source>"))

    write_image_regions(image, [_polygon_region(4)], executable=executable, tool="exiv2")

    metadata = run_metadata_tool(image, "exiv2", executable=executable)
    assert [region["rId"] for region in metadata.as_dict()["imageRegion"]] == ["big"]
    assert metadata.source_issues == ()


def test_exiv2_write_passes_values_quoted_in_a_command_file(monkeypatch, tmp_path: Path):
    image = tmp_path / "image.png"
    image.write_bytes(b"\x89PNG")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((list(command), expand_exiv2_command_file(command)))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    region = {**_polygon_region(4), "name": {"x-default": ' "a" \\ b\nc '}}
    write_image_regions(image, [region], executable="exiv2", tool="exiv2", validate=False)

    command, expanded = calls[-1]
    assert command[1] == "-m" and command[-1] == str(image) and len(command) == 4
    name = '-Mset Xmp.iptcExt.ImageRegion[1]/Iptc4xmpExt:Name LangAlt "lang="x-default"  "a" \\\\ b\\nc "'
    assert name in expanded
    assert not Path(command[2]).exists()  # the temporary command file is removed


def test_exiv2_writes_large_polygons(minimal_jpeg: bytes, tmp_path: Path):
    """800 vertices exceeded the Windows command-line limit when passed as -M arguments."""

    executable = shutil.which("exiv2")
    if executable is None:
        pytest.skip("exiv2 is not installed")
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg)

    write_image_regions(image, [_polygon_region(800)], executable=executable, tool="exiv2")

    metadata = run_metadata_tool(image, "exiv2", executable=executable)
    assert len(metadata.as_dict()["imageRegion"][0]["regionBoundary"]["rbVertices"]) == 800


def test_exiv2_reports_xmp_too_large_for_a_jpeg(minimal_jpeg: bytes, tmp_path: Path):
    executable = shutil.which("exiv2")
    if executable is None:
        pytest.skip("exiv2 is not installed")
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg)

    with pytest.raises(ValueError, match="larger than 64 KB.*Use ExifTool"):
        write_image_regions(image, [_polygon_region(1200)], executable=executable, tool="exiv2")

    assert image.read_bytes() == minimal_jpeg


def test_exiv2_round_trips_quotes_and_backslashes(minimal_jpeg: bytes, tmp_path: Path):
    executable = shutil.which("exiv2")
    if executable is None:
        pytest.skip("exiv2 is not installed")
    image = tmp_path / "image.jpg"
    image.write_bytes(minimal_jpeg)
    # Backslashes, including sequences that look like escapes, and surrounding quotes.
    texts = {"x-default": '"quoted"', "de": r"C:\temp\new" + "\\", "fr": r"a\nb \\ c"}
    region = {**_polygon_region(4), "rId": '"id"', "name": texts}

    write_image_regions(image, [region], executable=executable, tool="exiv2")

    written = run_metadata_tool(image, "exiv2", executable=executable).as_dict()["imageRegion"][0]
    assert written["rId"] == '"id"'
    assert written["name"] == texts
