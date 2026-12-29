from contextlib import contextmanager
from pathlib import Path

import pytest

from pipeline.common import PipelineError

ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def refused(code: str, message: str = ""):
    """The block has to break exactly this rule."""
    with pytest.raises(PipelineError) as caught:
        yield
    assert caught.value.code == code, caught.value
    assert message in str(caught.value)


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text("utf-8")
    assert old in text, f"{path} does not contain {old!r}"
    path.write_bytes(text.replace(old, new).encode())
