from pathlib import Path

import pytest


def pytest_collection_modifyitems(items):
    contract_directory = Path(__file__).parent
    for item in items:
        if Path(item.path).is_relative_to(contract_directory):
            item.add_marker(pytest.mark.contract)
