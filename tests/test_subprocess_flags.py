"""Metadata tools must start without a console window on Windows."""

from __future__ import annotations

import subprocess

from iptc_iris import io


def _capture_run(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def fake_run(command, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("iptc_iris.io.subprocess.run", fake_run)
    return calls


def test_exiftool_and_exiv2_calls_hide_the_console_window(monkeypatch):
    calls = _capture_run(monkeypatch)

    io._run_exiftool("exiftool", ["-ver"])
    io._run_exiv2("exiv2", ["--version"])

    expected = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert [call["creationflags"] for call in calls] == [expected, expected]
