from config.db_errors import is_unique_conflict


SERVICE_NAME_CONSTRAINT = 'workshop_service_name_unique'
DUPLICATE_SERVICE_NAME = 'A service with this name already exists in your workshop.'


def is_service_name_conflict(error):
    return is_unique_conflict(error, constraint=SERVICE_NAME_CONSTRAINT, sqlite_target=f"index '{SERVICE_NAME_CONSTRAINT}'")


def operating_time_errors(is_closed, opens_at, closes_at):
    if is_closed:
        return {
            field: 'Clear the time for a closed day.'
            for field, value in (('opens_at', opens_at), ('closes_at', closes_at)) if value is not None
        }
    if opens_at is None or closes_at is None:
        return {
            field: 'Enter a time for an open day.'
            for field, value in (('opens_at', opens_at), ('closes_at', closes_at)) if value is None
        }
    if closes_at <= opens_at:
        return {'closes_at': 'Closing time must be later than opening time.'}
    return {}
