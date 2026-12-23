"""Keep tests away from the real user profile."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_localappdata(tmp_path_factory, monkeypatch):
    """Game config files the engine edits live under %LOCALAPPDATA%: never the real one in tests."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("localappdata")))
