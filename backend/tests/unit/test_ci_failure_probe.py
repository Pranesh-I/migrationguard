import pytest


@pytest.mark.unit
def test_ci_failure_probe():
    assert False, 'intentional CI verification failure'
