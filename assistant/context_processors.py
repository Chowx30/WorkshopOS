from django.conf import settings

from accounts.models import User
from workshops.models import Workshop

from .agent import workshop_ai_enabled


def assistant_widget(request):
    if not settings.GEMINI_ALLOWED_WORKSHOP_IDS:
        return {}
    user = getattr(request, 'user', None)
    if getattr(user, 'role', None) != User.Role.WORKSHOP_ADMIN or not user.is_active:
        return {}
    # Owner pages already resolve this relation. Reuse it without fresh API authorization queries.
    try:
        workshop = user.workshop
    except Workshop.DoesNotExist:
        return {}
    if not workshop_ai_enabled(workshop.pk):
        return {}
    from workspace.models import AccountPreferences
    try:
        preferences = user.workspace_preferences
    except AccountPreferences.DoesNotExist:
        preferences = AccountPreferences(account=user)
    return {
        'show_assistant_widget': True,
        'assistant_speech_configured': preferences.spoken_replies is not None,
        'assistant_spoken_replies': preferences.spoken_replies,
        'assistant_default_mode': preferences.assistant_mode,
    }
