import sqlite3


def is_unique_conflict(error, *, constraint, sqlite_target):
    cause = error.__cause__
    # Match the specific unique constraint so other database errors still surface.
    if getattr(cause, 'sqlstate', None) == '23505':
        return cause.diag.constraint_name == constraint
    return (
        isinstance(cause, sqlite3.IntegrityError)
        and str(cause) == f'UNIQUE constraint failed: {sqlite_target}'
    )
