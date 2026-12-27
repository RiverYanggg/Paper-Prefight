import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    import make_demo
    d = tmp_path_factory.mktemp("demo")
    make_demo.bad(d / "bad")
    make_demo.clean(d / "clean")
    return d
