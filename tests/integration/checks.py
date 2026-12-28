from contextlib import asynccontextmanager

import pytest
from sqlalchemy.exc import IntegrityError


@asynccontextmanager
async def rejected(session, sqlstate, constraint=None):
    """Require the intended PostgreSQL failure and roll back just the bad write."""
    with pytest.raises(IntegrityError) as failure:
        async with session.begin_nested():
            yield
            await session.flush()
    error = failure.value.orig
    assert error.sqlstate == sqlstate
    if constraint:
        assert error.__cause__.constraint_name == constraint
