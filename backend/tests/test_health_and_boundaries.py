import os

import pytest


def test_postgres_acceptance_suite_is_explicitly_opt_in():
    assert os.getenv("RUN_POSTGRES_TESTS", "0") in {"0", "1"}


@pytest.mark.integration
def test_postgres_acceptance_requires_database_opt_in():
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("set RUN_POSTGRES_TESTS=1 with TEST_DATABASE_URL to run PostgreSQL acceptance tests")
