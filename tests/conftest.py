import pytest

from devagent import agent
from devagent.tools import fs


@pytest.fixture(autouse=True)
def _fresh_agent_state():
    """Every test starts with no remembered reads and no remembered permissions."""
    fs.READ_STATE.clear()
    agent.clear_allowlist()
    yield
    fs.READ_STATE.clear()
    agent.clear_allowlist()
