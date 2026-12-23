from pathlib import Path

import pytest

from tests import conftest
from tests.support.pyqlib_guardrail import PyQlibStatus, resolve_pyqlib_status


@pytest.mark.guardrail
def test_guardrail_imported_qlib_must_match_pyqlib_distribution():
    status = resolve_pyqlib_status(Path(__file__).resolve().parents[2])

    if not status.available and not status.misconfigured:
        pytest.skip("Microsoft pyqlib is not installed")

    assert status.available, status.reason
    assert status.module_file is not None
    assert status.version is not None


@pytest.mark.guardrail
def test_pyqlib_gate_distinguishes_parameter_id_from_runtime_marker(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    parser = pytest.Function.from_parent(
        request.node.parent, name="test_parser[qlib]", callobj=lambda: None, keywords={"qlib": True}
    )
    runtime = pytest.Function.from_parent(
        request.node.parent, name="test_runtime", callobj=lambda: None
    )
    runtime.add_marker(pytest.mark.qlib)
    missing = PyQlibStatus(available=False, reason="missing", misconfigured=False)
    monkeypatch.setattr(conftest, "resolve_pyqlib_status", lambda root: missing)

    conftest.pytest_collection_modifyitems(request.config, [parser, runtime])

    assert parser.get_closest_marker("skip") is None
    assert runtime.get_closest_marker("skip").kwargs["reason"] == "missing"

    shadowed = PyQlibStatus(available=False, reason="shadowed", misconfigured=True)
    monkeypatch.setattr(conftest, "resolve_pyqlib_status", lambda root: shadowed)
    conftest.pytest_collection_modifyitems(request.config, [parser])
    with pytest.raises(pytest.UsageError, match="shadowed"):
        conftest.pytest_collection_modifyitems(request.config, [runtime])
