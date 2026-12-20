from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import User
from accounts.portal_forms import PersonalProfileForm
from assistant.agent import SESSION_KEY, authorized_workshop, resolve_pending, workshop_ai_enabled
from assistant.results import ToolError
from assistant.web_state import conversation_for, conversation_lease, gate_request, save_conversation
from config.db_errors import is_unique_conflict
from workshops.models import Workshop

from .access import business_access, owner_workshop, page_context
from .forms import AssistantPreferencesForm, DocumentDefaultsForm, NotificationPreferencesForm, WorkspacePasswordForm
from .models import AccountPreferences, DocumentDefaults, document_defaults


def settings_assistant_enabled(user):
    if user.role != User.Role.WORKSHOP_ADMIN:
        return False
    try:
        return workshop_ai_enabled(user.workshop.pk)
    except Workshop.DoesNotExist:
        return False


@require_http_methods(['GET', 'HEAD', 'POST'])
@sensitive_post_parameters('old_password', 'new_password1', 'new_password2')
@business_access
def settings_page(request, section='account'):
    user = request.user
    owner = user.role == User.Role.WORKSHOP_ADMIN
    ai = settings_assistant_enabled(user)
    sections = {'account': 'Account', 'password': 'Password', 'notifications': 'Notifications'}
    if owner:
        sections.update(workshop='Workshop', documents='Documents')
    if ai:
        sections['assistant'] = 'Ask AI'
    if section not in sections:
        raise Http404

    data = request.POST if request.method == 'POST' else None
    form = None
    if section == 'account':
        form = PersonalProfileForm(data, instance=user)
    elif section == 'password':
        form = WorkspacePasswordForm(user, data)
    elif section == 'workshop':
        if data is not None:
            raise Http404
    elif section == 'documents':
        workshop = owner_workshop(user)
        form = DocumentDefaultsForm(data, instance=document_defaults(workshop))
    else:
        preferences = AccountPreferences.objects.filter(account=user).first() or AccountPreferences(account=user)
        form = (AssistantPreferencesForm(data, instance=preferences) if section == 'assistant'
                else NotificationPreferencesForm(data, instance=preferences, owner=owner))

    if data is not None and form.is_valid():
        if section == 'account':
            try:
                with transaction.atomic():
                    form.save(commit=False).save(update_fields=form.Meta.fields)
            except IntegrityError as error:
                if not is_unique_conflict(error, constraint='accounts_user_username_key', sqlite_target='accounts_user.username'):
                    raise
                form.add_error('username', User._meta.get_field('username').error_messages['unique'])
        elif section == 'password':
            update_session_auth_hash(request, form.save())
        elif section == 'documents':
            DocumentDefaults.objects.update_or_create(workshop=workshop, defaults=form.cleaned_data)
        else:
            AccountPreferences.objects.update_or_create(account=user, defaults=form.cleaned_data)
        if not form.errors:
            messages.success(request, 'Settings saved.')
            return redirect('workspace:settings_section', section=section)

    return render(request, 'workspace/settings.html', page_context(
        request, settings_navigation=True, section=section, section_title=sections[section],
        sections=sections, form=form, owner=owner,
    ), status=400 if data is not None else 200)


@require_POST
@business_access(owner=True)
def clear_assistant(request):
    if request.POST.keys() - {'csrfmiddlewaretoken'}:
        raise Http404
    if not settings_assistant_enabled(request.user):
        raise PermissionDenied
    try:
        workshop = authorized_workshop(request.user)
        conversation, _ = conversation_for(request, workshop)
        if conversation is not None:
            with conversation_lease(conversation) as leased:
                if conversation.state.get(SESSION_KEY, {}).get('pending'):
                    gate_request(leased)
                    reply = resolve_pending(request.user, conversation.state, approved=False)
                    if reply['code'] in ('database_error', 'transaction_required'):
                        raise ToolError(reply['code'], reply['message'])
                conversation.state = {}
                save_conversation(conversation, leased)
    except ToolError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, 'Ask AI history for this browser session was cleared.')
    return redirect('workspace:settings_section', section='assistant')
