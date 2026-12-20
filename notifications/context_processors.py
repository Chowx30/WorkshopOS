from django.utils.functional import SimpleLazyObject

from accounts.models import User

from .views import notices_for


def notification_menu(request):
    user = request.user
    if not user.is_authenticated or user.pk is None or not user.is_active or user.role not in (User.Role.WORKSHOP_ADMIN, User.Role.CUSTOMER):
        return {}
    rows = notices_for(user)
    return {
        'notifications_enabled': True,
        'unread_notices': SimpleLazyObject(lambda: rows.filter(read_at__isnull=True).count()),
        'recent_notices': rows[:5],
    }
