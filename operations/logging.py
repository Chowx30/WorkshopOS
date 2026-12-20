import logging


class SafeRequestLog(logging.Filter):
    def filter(self, record):
        status = getattr(record, 'status_code', None)
        exception = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ''
        record.msg = ' '.join([record.name, *(str(part) for part in (status, exception) if part)])
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True
