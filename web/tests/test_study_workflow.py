from datetime import datetime, timedelta, timezone

import pytest
from django.urls import reverse

from core.models import CardReviewNote, Review, UserSettings
from core.services.review import StudyScope, get_next_card, get_today_summary, grade_card_for_user
from core.services.study_limits import StudyLimitReached
from import_md.services import process_markdown_archive

from .test_import_markdown import _build_zip


pytestmark = pytest.mark.django_db
STUDY_TIME = datetime(2026, 12, 9, 10, tzinfo=timezone.utc)


def test_flag_from_study_survives_resync_and_can_be_resolved(client, deck_factory, card_factory):
    root = deck_factory()
    user = root.user
    deck = deck_factory(user=user, parent=root, name='note.md')
    card = card_factory(user=user, deck=deck, source_path='note.md', front_md='Original question', import_id='beef')
    unflagged = card_factory(user=user, deck=deck, front_md='Ordinary card')
    client.force_login(user)

    assert b'Flag for review' in client.get(reverse('review:next')).content
    reveal = client.post(reverse('review:reveal'), {'card_id': card.pk})
    assert b'Flag for review' in reveal.content
    note_url = reverse('cards:review-note', args=[card.pk])
    response = client.post(note_url, {'action': 'save', 'note': 'Make the answer more specific.'}, HTTP_HX_REQUEST='true')
    assert response.status_code == 200
    assert b'Review note saved.' in response.content
    assert b'id="review-panel"' not in response.content
    assert not Review.objects.filter(card=card).exists()

    process_markdown_archive(user=user, deck=root, uploaded_file=_build_zip({'note.md': 'Revised #card id:beef\nAnswer'}))
    note = CardReviewNote.objects.get(card=card)
    assert note.note == 'Make the answer more specific.'
    active = client.get(reverse('cards:list'), {'needs_review': 'on'})
    assert list(active.context['cards']) == [card]
    assert b'note.md' in active.content and b'Make the answer more specific.' in active.content
    assert unflagged not in active.context['cards']

    client.post(note_url, {'action': 'save', 'note': 'Check the source note.'})
    client.post(note_url, {'action': 'resolve'}, HTTP_HX_REQUEST='true')
    note.refresh_from_db()
    assert note.resolved_at is not None
    assert note.note == 'Check the source note.'
    assert not client.get(reverse('cards:list'), {'needs_review': 'on'}).context['cards'].exists()


def test_review_notes_are_private_and_can_be_empty(client, card_factory, user_factory):
    card = card_factory()
    foreign_note_url = reverse('cards:review-note', args=[card.pk])
    client.force_login(user_factory())
    assert client.post(foreign_note_url, {'action': 'save', 'note': 'Foreign'}).status_code == 404
    assert not CardReviewNote.objects.exists()

    client.force_login(card.user)
    assert client.get(foreign_note_url).status_code == 405
    response = client.post(foreign_note_url, {'action': 'save', 'note': 'x' * 2001}, HTTP_HX_REQUEST='true')
    assert b'Ensure this value has at most 2000 characters' in response.content
    assert not CardReviewNote.objects.exists()
    client.post(foreign_note_url, {'action': 'save', 'note': ''})
    assert CardReviewNote.objects.get(card=card).note == ''


def test_parent_limit_counts_distinct_cards_and_applies_across_scopes(deck_factory, card_factory):
    root = deck_factory(daily_study_limit=1)
    user = root.user
    left = deck_factory(user=user, parent=root)
    right = deck_factory(user=user, parent=root)
    other = deck_factory(user=user)
    first = card_factory(user=user, deck=left)
    second = card_factory(user=user, deck=right, tags=['right'])
    outside = card_factory(user=user, deck=other)

    assert get_today_summary(user, root, now=STUDY_TIME).new_count == 1
    _, review = grade_card_for_user(user=user, card_id=first.pk, rating=2, now=STUDY_TIME)
    assert review.deck_at_review_id == left.pk
    assert review.introduced_new_card is True
    grade_card_for_user(user=user, card_id=first.pk, rating=2, now=STUDY_TIME + timedelta(minutes=1))
    scope = StudyScope(tag='right')
    summary = get_today_summary(user, scope=scope, now=STUDY_TIME)
    assert summary.new_count == 0 and summary.daily_limit_reached
    assert get_next_card(user, scope=scope, now=STUDY_TIME, allow_ahead=True) is None
    assert get_next_card(user, other, now=STUDY_TIME) == outside
    with pytest.raises(StudyLimitReached, match='Daily study limit'):
        grade_card_for_user(user=user, card_id=second.pk, rating=2, now=STUDY_TIME)
    assert not Review.objects.filter(card=second).exists()

    # Moving the graded card leaves its original day's place charged to its prior deck.
    first.deck = other
    first.save(update_fields=['deck'])
    assert get_next_card(user, right, now=STUDY_TIME) is None
    assert get_next_card(user, right, now=STUDY_TIME + timedelta(days=1)) == second


def test_user_new_card_limit_resets_at_the_study_day_cutoff(deck_factory, card_factory):
    deck = deck_factory()
    user = deck.user
    UserSettings.objects.create(user=user, new_card_daily_limit=1)
    first = card_factory(user=user, deck=deck)
    second = card_factory(user=user, deck=deck)
    before_cutoff = STUDY_TIME.replace(hour=3, minute=58)
    after_cutoff = before_cutoff + timedelta(minutes=2)

    grade_card_for_user(user=user, card_id=first.pk, rating=3, now=before_cutoff)
    assert get_today_summary(user, deck, now=before_cutoff).new_count == 0
    assert get_next_card(user, deck, now=before_cutoff) is None
    assert get_next_card(user, deck, now=before_cutoff, allow_ahead=True) == first
    assert get_next_card(user, deck, now=after_cutoff) == second


def test_legacy_first_review_counts_toward_daily_limits(deck_factory, card_factory):
    deck = deck_factory(daily_study_limit=1)
    user = deck.user
    UserSettings.objects.create(user=user, new_card_daily_limit=1)
    first = card_factory(user=user, deck=deck)
    second = card_factory(user=user, deck=deck)
    Review.objects.create(card=first, user=user, reviewed_at=STUDY_TIME, rating=3, elapsed_days=0,
                          interval_before=0, interval_after=1, ease_before=2.5, ease_after=2.5)
    with pytest.raises(StudyLimitReached, match='Daily study limit'):
        grade_card_for_user(user=user, card_id=second.pk, rating=3, now=STUDY_TIME)
    deck.daily_study_limit = None
    deck.save(update_fields=['daily_study_limit'])
    with pytest.raises(StudyLimitReached, match='Daily new card limit'):
        grade_card_for_user(user=user, card_id=second.pk, rating=3, now=STUDY_TIME)


def test_deck_form_saves_zero_as_a_limit_and_blank_as_unlimited(client, deck_factory, card_factory):
    deck = deck_factory()
    card = card_factory(user=deck.user, deck=deck)
    client.force_login(deck.user)
    url = reverse('decks:edit', args=[deck.pk])
    response = client.post(url, {'name': deck.name, 'daily_study_limit': '0'})
    assert response.status_code == 302
    deck.refresh_from_db()
    assert deck.daily_study_limit == 0
    assert get_next_card(deck.user, deck) is None

    response = client.post(url, {'name': deck.name, 'daily_study_limit': ''})
    assert response.status_code == 302
    deck.refresh_from_db()
    assert deck.daily_study_limit is None
    assert get_next_card(deck.user, deck) == card


def test_web_and_api_enforce_daily_limit_and_undo_restores_the_place(client, deck_factory, card_factory):
    deck = deck_factory(daily_study_limit=1)
    user = deck.user
    first = card_factory(user=user, deck=deck)
    second = card_factory(user=user, deck=deck)
    client.force_login(user)
    grade = reverse('review:grade')
    fields = {'card_id': first.pk, 'deck_id': deck.pk, 'rating': 3}
    response = client.post(grade, fields)
    assert b'Daily study limit reached' in response.content
    assert Review.objects.filter(card=first).count() == 1

    fields['card_id'] = second.pk
    blocked = client.post(grade, fields)
    assert b'Daily study limit reached for this deck.' in blocked.content
    api_response = client.post(reverse('api:review-grade'), {
        'card_id': str(second.pk), 'deck_id': deck.pk, 'rating': 3,
    }, content_type='application/json')
    assert api_response.status_code == 409
    assert not Review.objects.filter(card=second).exists()

    undo = client.post(reverse('review:undo'), {'deck_id': deck.pk})
    assert first.front_md.encode() in undo.content
    assert not Review.objects.filter(card=first).exists()
    client.post(grade, fields)
    assert Review.objects.filter(card=second).count() == 1
