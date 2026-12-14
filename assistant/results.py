from dataclasses import dataclass


@dataclass(frozen=True)
class PreparedWrite:
    operation: dict
    preview: dict


def tool_result(action, message, *, code='ok', data=None, missing_fields=(), field_errors=None,
                ambiguous_matches=(), confirmation=None):
    return {
        'action': action,
        'success': code == 'ok',
        'code': code,
        'message': message,
        'data': data if data is not None else {},
        'missing_fields': list(missing_fields),
        'field_errors': field_errors if field_errors is not None else {},
        'ambiguous_matches': list(ambiguous_matches),
        'confirmation_required': code in ('confirmation_required', 'approval_required'),
        'confirmation': confirmation,
    }


class ToolError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_result(self, action):
        return tool_result(action, str(self), code=self.code, **self.details)
