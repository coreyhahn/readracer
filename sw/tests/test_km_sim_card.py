# SPDX-License-Identifier: Apache-2.0
"""LiveSim's start: a socket's file is there from bind() on, a connection is possible only after listen()."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import km_sim_card as S  # noqa: E402

SLOW = """#!{py} -I
import socket, sys, time
s = socket.socket(socket.AF_UNIX)
s.bind(next(a for a in sys.argv if a.startswith("+sock="))[6:])
time.sleep({wait})
{then}
time.sleep(60)
"""


def simulator(tmp_path, wait, then):
    p = tmp_path / "sim"
    p.write_text(SLOW.format(py=sys.executable, wait=wait, then=then))
    p.chmod(0o755)
    return p


def test_a_simulator_that_is_slow_between_bind_and_listen(tmp_path):
    with S.LiveSim(simulator(tmp_path, 0.7, "s.listen(8)"), tmp_path / "log") as sim:
        S._File(sim.sock).s.close()


def test_a_simulator_that_dies_between_bind_and_listen(tmp_path):
    with pytest.raises(S.SimGone, match="did not start"):
        S.LiveSim(simulator(tmp_path, 0.2, "sys.exit(3)"), tmp_path / "log")
