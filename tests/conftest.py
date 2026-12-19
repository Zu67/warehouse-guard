from __future__ import annotations

import pytest
import yaml

from warehouse_guard.policy import default_policy_text, policy_from_mapping


@pytest.fixture
def policy():
    return policy_from_mapping(yaml.safe_load(default_policy_text()) or {})
