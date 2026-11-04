import pytest


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path, monkeypatch):
    """Every test gets its own empty workspace, so nothing touches ~/.payments-ops-mcp."""
    ws = tmp_path / "workspace"
    monkeypatch.setenv("PAYMENTS_OPS_DATA_DIR", str(ws))
    return ws
