# SPDX-License-Identifier: Apache-2.0
"""Shared by the host-tool tests: no test may open the board. Any os.open or open of /dev/xdma* or of the lab's board lock
file fails the test.

sw/tests is a package (__init__.py) so that this file does not take the name `conftest` from ref/tests/conftest.py,
which ref/tests import by that name, when both directories run in one session."""
import builtins
import importlib.util
import json
import os
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
VECTORS = CORE / "tb" / "vectors"
BOARD = ("/dev/xdma", "fpga_board.lock")


@pytest.fixture(autouse=True)
def no_device(monkeypatch):
    real_os_open, real_open = os.open, builtins.open

    def check(path):
        if isinstance(path, (str, bytes, os.PathLike)) and any(b in os.fsdecode(path) for b in BOARD):
            raise AssertionError(f"a test opened a board device: {path}")

    def os_open(path, *a, **kw):
        check(path)
        return real_os_open(path, *a, **kw)

    def py_open(path, *a, **kw):
        check(path)
        return real_open(path, *a, **kw)
    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(builtins, "open", py_open)


@pytest.fixture(scope="session")
def vector_cases():
    """vector_cases(set, db) -> the committed cases of one database."""
    cache = {}

    def get(name, db):
        if name not in cache:
            cache[name] = json.loads((VECTORS / name / "cases.json").read_text())["cases"]
        return [c for c in cache[name] if c["db"] == db]
    return get


@pytest.fixture(scope="session")
def ref_conftest():
    """ref/tests/conftest.py as a module: its writers of small Kraken 2 databases."""
    spec = importlib.util.spec_from_file_location("km_ref_conftest", CORE / "ref" / "tests" / "conftest.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="session")
def synth_dbs(ref_conftest, tmp_path_factory):
    """The tiny, small and capped databases, built in Python (same presets as the vector sets' oracle-built ones)."""
    root = tmp_path_factory.mktemp("synth")
    for name in ("tiny", "small", "capped"):
        ref_conftest.write_synth_bundle(root, name)
    return {name: root / name / "db" for name in ("tiny", "small", "capped")}
