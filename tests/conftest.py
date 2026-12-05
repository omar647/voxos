import os

import pytest

_GATES = {"mac": "VOXOS_MAC_TESTS", "slow": "VOXOS_SLOW_TESTS", "net": "VOXOS_NET_TESTS"}


def pytest_collection_modifyitems(config, items):
    for item in items:
        for mark, env in _GATES.items():
            if mark in item.keywords and os.environ.get(env) != "1":
                item.add_marker(pytest.mark.skip(reason=f"set {env}=1 to run {mark} tests"))
