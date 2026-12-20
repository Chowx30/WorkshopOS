from config.db_errors import is_unique_conflict


MAX_STOCK = (1 << 31) - 1
PART_NUMBER_CONSTRAINT = 'inv_workshop_part_number_unique'
DUPLICATE_PART_NUMBER = 'This part number already exists in your workshop.'


def is_part_number_conflict(error):
    return is_unique_conflict(error, constraint=PART_NUMBER_CONSTRAINT, sqlite_target=f"index '{PART_NUMBER_CONSTRAINT}'")
