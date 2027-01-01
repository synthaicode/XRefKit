import pytest

from .support import Lab


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path / "history.sqlite")
