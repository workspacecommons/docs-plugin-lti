"""Give each mutant's test process its own database, so mutmut can run several at once.

A process takes the first free slot (an ``flock`` held until it exits) and
reuses that slot's database, which ``--reuse-db`` keeps between mutants.
``MUTATION_DB_SLOT`` forces the slot, to create the databases one by one.
"""

import fcntl
import os
import tempfile

import pytest

_locks = []


def _slot():
    forced = os.environ.get("MUTATION_DB_SLOT")
    if forced is not None:
        return int(forced)
    for slot in range(int(os.environ.get("MUTATION_JOBS", "1"))):
        lock = open(f"{tempfile.gettempdir()}/mutation-db-{slot}.lock", "w", encoding="utf-8")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            continue
        _locks.append(lock)
        return slot
    raise RuntimeError("no free database slot for the mutant tests")


@pytest.fixture(scope="session")
def django_db_modify_db_settings():
    """Name the test database after the slot of the process."""
    from django.conf import settings  # pylint: disable=import-outside-toplevel

    slot = _slot()
    for database in settings.DATABASES.values():
        tag = os.environ.get("MUTATION_DB_TAG", "")
        database["NAME"] = f"{database['NAME']}_{tag}_mutation{slot}" if tag else f"{database['NAME']}_mutation{slot}"
