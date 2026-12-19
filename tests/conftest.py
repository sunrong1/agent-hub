import os, sys, stat, pathlib
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import pytest
from hub import db as hubdb

@pytest.fixture
def conn(tmp_path):
    c = hubdb.connect(str(tmp_path / "test.db"))
    hubdb.migrate(c, os.path.join(os.path.dirname(__file__), "..", "migrations"))
    yield c
    c.close()

def _script(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(p)

@pytest.fixture
def fake_hermes(tmp_path):
    return _script(tmp_path, "fake_hermes.sh", '#!/bin/sh\necho "收到"\n')

@pytest.fixture
def fake_slow(tmp_path):
    return _script(tmp_path, "fake_slow.sh", '#!/bin/sh\nsleep 5\necho late\n')

@pytest.fixture
def fake_fail(tmp_path):
    return _script(tmp_path, "fake_fail.sh", '#!/bin/sh\necho boom >&2\nexit 1\n')
