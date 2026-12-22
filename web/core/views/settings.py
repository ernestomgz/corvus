from __future__ import annotations

import io
from datetime import timedelta

import yaml

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from ..forms import UserSettingsForm
from ..models import UserSettings
from ..services.study_goals import goal_history, goal_target, set_study_goal
from ..services.study_limits import StudyDay, lock_user_study, study_day_start


def _load_settings_for_user(user):
    settings_obj, _ = UserSettings.objects.get_or_create(user=user)
    return settings_obj


@login_required
@transaction.atomic
def settings_detail(request: HttpRequest) -> HttpResponse:
    if request.method == 'POST':
        lock_user_study(request.user)
    study_day = StudyDay(request.user)
    tomorrow = study_day.date + timedelta(days=1)
    history = goal_history(request.user, tomorrow)
    saved_target = goal_target(history, tomorrow)
    settings_obj = _load_settings_for_user(request.user)
    form = UserSettingsForm(
        request.POST if request.method == 'POST' else None, instance=settings_obj, user=request.user,
        initial={'daily_study_goal': saved_target},
    )
    if request.method == 'POST':
        if form.is_valid():
            form.save()
            if form.add_prefix('daily_study_goal') in form.data:
                set_study_goal(study_day, form.cleaned_data['daily_study_goal'])
            messages.success(request, 'Settings saved.')
            return redirect('settings:detail')
    export_url = redirect('settings:export').url
    return render(
        request,
        'core/settings.html',
        {
            'form': form,
            'export_url': export_url,
            'pending_goal_change': bool(history and history[0][0] == tomorrow),
            'active_goal': goal_target(history, study_day.date),
            'goal_reset_at': study_day_start(tomorrow, study_day.config),
        },
    )


@login_required
def settings_export(request: HttpRequest) -> HttpResponse:
    settings_obj = _load_settings_for_user(request.user)
    payload = settings_obj.to_export_payload()
    tomorrow = StudyDay(request.user).date + timedelta(days=1)
    target = goal_target(goal_history(request.user, tomorrow), tomorrow)
    if target is not None:
        payload['daily_study_goal'] = target
    buffer = io.StringIO()
    yaml.safe_dump(payload, buffer, sort_keys=False)
    response = HttpResponse(buffer.getvalue(), content_type='text/yaml')
    response['Content-Disposition'] = 'attachment; filename=\"corvus-settings.yaml\"'
    return response
