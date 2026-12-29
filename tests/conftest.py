import pytest
from helpers import ROOT

from pipeline.demo import copy_sources


@pytest.fixture
def repo(tmp_path):
    """A fresh copy of this repository at version 1.0.0, with nothing built yet."""
    return copy_sources(ROOT, tmp_path)
