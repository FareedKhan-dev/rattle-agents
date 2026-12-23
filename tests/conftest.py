import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rattle_agents import NotSupported, _run  # noqa: E402


def pytest_configure(config):
    config.addinivalue_line("markers", "programs: runs the proved programs, so it needs x86-64 Linux with AVX2")


def pytest_collection_modifyitems(items):
    """On another machine, skip what needs the programs and say why. The records are checked everywhere."""
    try:
        _run.check_machine()
    except NotSupported as e:
        for item in items:
            if item.get_closest_marker("programs"):
                item.add_marker(pytest.mark.skip(reason=str(e)))
