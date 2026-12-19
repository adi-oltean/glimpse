"""The Pages artifact must always come from a new synthetic dataset."""

import base64
import gzip
import json
import os
import re
import subprocess
import sys

from scripts.generate_demo import NOTICE


def test_build_standalone(tmp_path):
    source = tmp_path / "unrelated"
    source.mkdir()
    marker = "DO-NOT-COPY-FROM-CHECKOUT"
    (source / "private.txt").write_text(marker)
    target = tmp_path / "out"
    cmd = [sys.executable, "-m", "scripts.build_pages", "--count", "6", "--output", str(target)]
    env = dict(os.environ, GLIMPSE_DATA_DIR=str(source), GLIMPSE_CONFIGS_DIR=str(source))
    subprocess.run(cmd, check=True, env=env)
    assert {p.name for p in target.iterdir()} == {"index.html", ".nojekyll"}
    html = (target / "index.html").read_text()
    assert 'data-browser="true"' in html and 'data-demo="true"' in html
    assert '<script src=' not in html and '/static/' not in html
    assert 'href="/status"' not in html and "default-src 'none'" in html
    assert "MIT License" in html
    payload = re.search(r'id="demo-data">([^<]+)', html)[1]
    raw = gzip.decompress(base64.b64decode(payload)).decode()
    assert marker not in raw and marker not in html
    data = json.loads(raw)
    assert len(data["records"]) == 6
    assert any(axis["key"] == "application_age" for axis in data["axes"])
    for row in data["records"]:
        assert row["profile"]["email"].endswith("@example.invalid")
        assert NOTICE in row["markdown"]
        assert len(row["evaluations"]) == 7
        assert row["fields"]["wa_score"] > 0
    # A reused output directory could silently publish unrelated files.
    assert subprocess.run(cmd, capture_output=True, env=env).returncode != 0
