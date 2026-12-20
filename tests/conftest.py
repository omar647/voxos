import os

import pytest

@pytest.fixture(autouse=True, scope="session")
def _private_audit_dir(tmp_path_factory):
    """Tests never append to the real logs/audit: every AuditLog() without a folder (cli.make_registry, the
    selfcheck, the registry's examples) writes into a temp folder for the whole run (executors/audit.py)."""
    old = os.environ.get("VOXOS_AUDIT_DIR")
    os.environ["VOXOS_AUDIT_DIR"] = str(tmp_path_factory.mktemp("audit"))
    yield
    if old is None:
        os.environ.pop("VOXOS_AUDIT_DIR", None)
    else:
        os.environ["VOXOS_AUDIT_DIR"] = old


_GATES = {"mac": "VOXOS_MAC_TESTS", "slow": "VOXOS_SLOW_TESTS", "net": "VOXOS_NET_TESTS"}


def pytest_collection_modifyitems(config, items):
    for item in items:
        for mark, env in _GATES.items():
            if mark in item.keywords and os.environ.get(env) != "1":
                item.add_marker(pytest.mark.skip(reason=f"set {env}=1 to run {mark} tests"))


@pytest.fixture(autouse=True)
def _forget_kept_secrets():
    """Secrets one test read from fake sensitive files (core/privacy.keep_private, D112) don't cut another test's
    logs or events."""
    from voxos.core.privacy import forget_kept
    forget_kept()
    yield
    forget_kept()
