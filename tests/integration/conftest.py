import shutil

import pytest

from integration.world import World


@pytest.fixture
def world(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("git is required for integration tests")
    return World(tmp_path, monkeypatch)
