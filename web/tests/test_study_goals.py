from datetime import datetime, timedelta, timezone as utc

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StudyGoalChange, UserSettings
from core.services.review import grade_card_for_user


pytestmark = pytest.mark.django_db


def save_goal(client, target):
    return client.post(reverse('settings:detail'), {
        'daily_study_goal': target,
        'new_card_daily_limit': 20,
        'theme': 'system',
    })


def test_distinct_cards_count_across_scopes_and_undo(client, deck_factory, card_factory, monkeypatch):
    now = datetime(2026, 8, 4, 12, tzinfo=utc.utc)
    monkeypatch.setattr(timezone, 'now', lambda: now)
    deck = deck_factory()
    user = deck.user
    first = card_factory(deck=deck, user=user)
    second = card_factory(deck=deck_factory(user=user), user=user)
    someone_elses_card = card_factory()
    grade_card_for_user(user=someone_elses_card.user, card_id=someone_elses_card.id, rating=2, now=now)
    client.force_login(user)

    dashboard = reverse('review:dashboard')
    initial = client.get(dashboard).content
    assert b'Set a daily goal' in initial
    assert b'raven-normal.webp' in initial
    assert save_goal(client, 2).status_code == 302
    assert client.post(reverse('api:review-grade'), {'card_id': str(first.id), 'rating': 0},
                       content_type='application/json').status_code == 200
    grade = reverse('review:grade')
    undo = reverse('review:undo')
    refresh = reverse('review:goal')
    assert client.post(grade, {'card_id': first.id, 'rating': 2})['HX-Trigger-After-Swap'] == 'study-goal-rated'
    intermediate = client.get(refresh).content
    assert b'1 of 2 cards reviewed' in intermediate
    assert b'One card to go!' in intermediate
    assert client.post(undo)['HX-Trigger-After-Swap'] == 'study-goal-changed'
    assert b'1 of 2 cards reviewed' in client.get(refresh).content

    client.post(grade, {'card_id': second.id, 'rating': 2})
    result = client.get(refresh)
    assert b'2 of 2 cards reviewed' in result.content
    assert b'Goal reached!' in result.content
    assert b'raven-anticipating.webp' in result.content
    assert b'raven-celebrating.webp' in result.content
    assert b'1-day goal streak' in result.content
    client.post(undo)
    assert b'1 of 2 cards reviewed' in client.get(refresh).content

    client.post(grade, {'card_id': second.id, 'rating': 2})
    assert b'2 of 2 cards reviewed' in client.get(dashboard, {'deck_id': deck.id}).content


def test_goal_rollover_and_calendar_preserve_previous_target(client, card_factory, deck_factory, monkeypatch):
    before_cutoff = datetime(2027, 1, 1, 3, 59, tzinfo=utc.utc)
    now = before_cutoff
    monkeypatch.setattr(timezone, 'now', lambda: now)
    first = card_factory()
    user = first.user
    second = card_factory(user=user, deck=deck_factory(user=user))
    client.force_login(user)

    def grade(card, when):
        grade_card_for_user(user=user, card_id=card.id, rating=2, now=when)

    grade(first, before_cutoff - timedelta(days=1))
    grade(first, before_cutoff)
    grade(first, before_cutoff)
    save_goal(client, 1)
    save_goal(client, 2)

    goal_panel = reverse('review:goal')
    assert b'1 of 1 cards reviewed' in client.get(goal_panel).content
    assert b'The saved change starts next study day.' in client.get(reverse('settings:detail')).content

    now = before_cutoff + timedelta(minutes=1)
    response = client.get(goal_panel)
    assert b'0 of 2 cards reviewed' in response.content
    assert b'1-day goal streak' in response.content
    grade(first, now)
    grade(second, now)
    response = client.get(goal_panel)
    assert b'2 of 2 cards reviewed' in response.content
    assert b'2-day goal streak' in response.content

    summary = client.get(reverse('api:analytics-heatmap'), {'year': 2026}).json()
    previous, first_goal_day = summary['days'][-2:]
    assert previous['reviewed'] == 1
    assert previous['goal_target'] is None
    assert first_goal_day == {
        'date': '2026-12-31', 'reviewed': 2, 'due': 0, 'cards_reviewed': 1, 'goal_target': 1, 'goal_met': True,
    }
    detail = client.get(reverse('api:analytics-heatmap-day', args=['2026-12-31'])).json()
    assert len(detail['reviews']) == 2
    assert detail['cards_reviewed'] == 1
    assert detail['goal_met'] is True
    now += timedelta(days=2)
    assert b'0-day goal streak' in client.get(goal_panel).content


def test_settings_can_clear_goal_and_validate_target(client, user_factory, monkeypatch):
    now = datetime(2026, 8, 4, 12, tzinfo=utc.utc)
    monkeypatch.setattr(timezone, 'now', lambda: now)
    user = user_factory()
    client.force_login(user)

    assert save_goal(client, 0).context['form'].has_error('daily_study_goal')
    assert not StudyGoalChange.objects.filter(user=user).exists()
    save_goal(client, 10)
    save_goal(client, 15)
    save_goal(client, 10)
    assert list(StudyGoalChange.objects.filter(user=user).values_list('target', flat=True)) == [10]
    save_goal(client, '')
    assert client.get(reverse('settings:detail')).context['pending_goal_change']
    assert UserSettings.objects.get(user=user).new_card_daily_limit == 20
    assert b'0 of 10 cards reviewed' in client.get(reverse('review:goal')).content
    now += timedelta(days=1)
    assert b'Set a daily goal' in client.get(reverse('review:goal')).content
    save_goal(client, 5)
    assert b'You have no goal today.' in client.get(reverse('settings:detail')).content
    now += timedelta(days=1)
    assert b'0 of 5 cards reviewed' in client.get(reverse('review:goal')).content
