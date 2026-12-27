# SPDX-License-Identifier: Apache-2.0
import re
from pathlib import Path

import numpy


def test_import_kmer():
    import kmer  # noqa: F401


def test_numpy_matches_pin():
    text = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text()
    pin = re.search(r'"numpy==([0-9.]+)"', text).group(1)
    assert numpy.__version__ == pin


# ------------------------------------------------------------------------ residual fix R5: oracle.sh exit codes

def test_oracle_verdict_skips_only_when_absent(tmp_path):
    """exit 3 (ORACLE ABSENT) skips; exit 6 (present, not the K-21 pin) and every other nonzero exit fails, carrying
    oracle.sh's own message; a fake oracle.sh stands in for the real one."""
    from conftest import oracle_verdict
    from kmer import vecfmt
    for code, want in ((0, "ok"), (3, "skip"), (6, "fail"), (4, "fail"), (2, "fail")):
        fake = tmp_path / f"oracle_{code}.sh"
        fake.write_text(f'echo "FAKE MESSAGE {code}"\nexit {code}\n')
        c, msg = vecfmt.oracle_check(fake)
        verdict, reason = oracle_verdict(c, msg)
        assert (c, verdict) == (code, want), (c, verdict, reason)
        if want != "ok":
            assert f"FAKE MESSAGE {code}" in reason
        if want == "skip":
            assert reason.startswith("oracle absent")
        if want == "fail":
            assert not reason.startswith("oracle absent")
