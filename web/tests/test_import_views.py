import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Card, CardReviewNote, ImportSession

from .test_import_anki import _build_apkg
from .test_import_markdown import _build_zip

pytestmark = pytest.mark.django_db


def test_markdown_import_view(client, user_factory, deck_factory):
    user = user_factory()
    deck = deck_factory(user=user)
    client.force_login(user)
    archive = _build_zip({'note.md': '#card Question\n\nAnswer'})
    response = client.post(
        reverse('imports:markdown'),
        {'deck': str(deck.id), 'archive': archive},
        follow=True,
    )
    assert response.status_code == 200
    assert 'Preview Markdown Import' in response.content.decode()
    assert not Card.objects.filter(user=user).exists()
    session = ImportSession.objects.get(user=user, status='ready')
    response = client.post(reverse('imports:markdown-preview', args=[session.pk]), {'selected': ['0']})
    assert response.status_code == 302
    assert Card.objects.filter(deck__parent=deck, deck__name='note.md').exists()


def test_preview_applies_only_selected_valid_markdown_cards(client, deck_factory, card_factory):
    root = deck_factory()
    note = deck_factory(user=root.user, parent=root, name='note.md')
    updated = card_factory(user=root.user, deck=note, source_path='note.md', import_id='1a', front_md='Old', back_md='Answer')
    same = card_factory(user=root.user, deck=note, source_path='note.md', import_id='1b', front_md='Same', back_md='Answer')
    client.force_login(root.user)
    archive = _build_zip({
        'note.md': 'Changed #card id:1a\nAnswer\n\nSame #card id:1b\nAnswer\n\nNew #card\nAnswer',
        'skip.md': 'Another #card\nAnswer',
        'invalid.md': 'Incomplete #card',
    })
    response = client.post(reverse('imports:markdown'), {'deck': root.pk, 'archive': archive, 'mode': 'immediate'}, follow=True)
    session = ImportSession.objects.get(user=root.user)
    page = reverse('imports:markdown-preview', args=[session.pk])
    cards = {card['front_md']: card['index'] for card in session.payload['cards']}
    assert {status: count for status, _, count in response.context['filters']} == {
        'all': 5, 'new': 2, 'updated': 1, 'invalid': 1, 'unchanged': 1,
    }
    assert response.context['selected_count'] == 3
    assert b'Missing answer.' in response.content
    assert b'Compare with existing card' in response.content

    forged = client.post(page, {'selected': [cards['Changed'], cards['Incomplete']]}, follow=True)
    assert b'Missing answer.' in forged.content
    session.refresh_from_db()
    assert session.status == 'ready'
    updated.refresh_from_db()
    assert updated.front_md == 'Old'

    response = client.post(page, {'selected': f"{cards['Changed']},{cards['New']}"}, follow=True)
    assert b'skipped 3 (1 invalid)' in response.content
    session.refresh_from_db()
    assert session.status == 'applied'
    assert session.import_record.status == 'partial'
    assert session.import_record.summary['unchanged'] == 1
    assert set(Card.objects.filter(user=root.user).values_list('front_md', flat=True)) == {'Changed', 'Same', 'New'}
    assert set(Card.objects.filter(user=root.user).values_list('pk', flat=True)) >= {updated.pk, same.pk}
    assert not root.user.decks.filter(name__in=['skip.md', 'invalid.md']).exists()

    client.post(page, {'selected': [cards['Another']]})
    assert Card.objects.filter(user=root.user).count() == 3


def test_markdown_import_can_explicitly_skip_preview_for_valid_upload(client, user_factory):
    user = user_factory()
    client.force_login(user)
    response = client.post(reverse('imports:markdown'), {
        'archive': _build_zip({'note.md': 'Question #card\nAnswer'}), 'mode': 'immediate',
    })
    assert response.url == reverse('imports:dashboard')
    assert Card.objects.filter(user=user, front_md='Question').exists()


def test_stale_selection_keeps_preview_open_when_an_id_has_been_used(client, user_factory):
    user = user_factory()
    client.force_login(user)
    upload = reverse('imports:markdown')
    first = client.post(upload, {'archive': _build_zip({'first.md': 'First #card\nAnswer'})})
    second = client.post(upload, {'archive': _build_zip({'second.md': 'Second #card\nAnswer'})})
    client.post(first.url, {'selected': ['0']})
    stale = client.post(second.url, {'selected': ['0']}, follow=True)
    assert b'A card ID in this preview is already in use' in stale.content
    assert b'Preview Markdown Import' in stale.content
    assert list(Card.objects.filter(user=user).values_list('front_md', flat=True)) == ['First']


def test_anki_import_view(client, user_factory, deck_factory, tmp_path):
    user = user_factory()
    deck = deck_factory(user=user)
    client.force_login(user)
    upload = _build_apkg(tmp_path, front='Front', back='Back')
    response = client.post(
        reverse('imports:anki'),
        {'deck': str(deck.id), 'package': upload},
        follow=True,
    )
    assert response.status_code == 200
    assert Card.objects.filter(deck=deck).exists()


def test_unified_upload_routes_markdown_and_anki(client, deck_factory, tmp_path):
    root = deck_factory(name='Sciences')
    deck = deck_factory(user=root.user, parent=root, name='Physics')
    client.force_login(root.user)
    dashboard = client.get(reverse('imports:dashboard'))
    assert dashboard.content.count(b'<input type="file"') == 1
    assert b'Sciences/Physics' in dashboard.content
    assert b'data-deck-picker' in dashboard.content
    assert b'/static/core/deck_picker.js' in dashboard.content

    markdown = client.post(reverse('imports:upload'), {
        'upload': SimpleUploadedFile('Example.MD', b'Question #card\nAnswer'),
    })
    session = ImportSession.objects.get(user=root.user)
    assert markdown.url == reverse('imports:markdown-preview', args=[session.pk])
    assert not Card.objects.filter(user=root.user).exists()

    missing_deck = client.post(reverse('imports:upload'), {'upload': _build_apkg(tmp_path, front='Anki question', back='Answer')})
    assert b'Select a destination deck' in missing_deck.content
    package = _build_apkg(tmp_path, front='Anki question', back='Answer')
    anki = client.post(reverse('imports:upload'), {'upload': package, 'deck': deck.pk}, follow=True)
    assert b'Anki import complete.' in anki.content
    assert Card.objects.filter(deck=deck, front_md='Anki question').exists()


@pytest.mark.parametrize(('upload', 'message'), [
    (lambda: SimpleUploadedFile('unknown.txt', b'Question #card\nAnswer'), b'Choose a Markdown'),
    (lambda: SimpleUploadedFile('broken.zip', b'Question #card\nAnswer'), b'valid ZIP archive'),
    (lambda: _build_zip({'readme.txt': 'No Markdown'}), b'must contain at least one Markdown file'),
])
def test_unified_upload_rejects_unsupported_or_malformed_files(client, user_factory, upload, message):
    user = user_factory()
    client.force_login(user)
    response = client.post(reverse('imports:upload'), {'upload': upload()})
    assert message in response.content
    assert not ImportSession.objects.filter(user=user).exists()


def test_similar_card_update_preserves_identity_and_defaults_to_creating_new_cards(client, deck_factory, card_factory):
    root = deck_factory()
    original = card_factory(user=root.user, deck=root, front_md="What does Kirchhoff's current law state?", back_md='Old answer')
    other_user_card = card_factory(front_md="What does Kirchhoff's current law say?", back_md='Private answer')
    CardReviewNote.objects.create(card=original, note='Check the answer')
    state = original.scheduling_state
    state.interval_days = 12
    state.save(update_fields=['interval_days'])
    original_id = original.import_id
    client.force_login(root.user)
    uploaded_text = "What does Kirchhoff's current law say? #card\nThe sum at a node is zero."

    first = client.post(reverse('imports:upload'), {'upload': _build_zip({'current.md': uploaded_text}), 'deck': root.pk}, follow=True)
    session = ImportSession.objects.get(user=root.user, status='ready')
    preview_url = reverse('imports:markdown-preview', args=[session.pk])
    candidate, = session.payload['cards'][0]['match_candidates']
    assert candidate['card_id'] == str(original.pk)
    assert b'Similar cards' in first.content and b'Create new card' in first.content
    assert b'Private answer' not in first.content

    foreign = client.post(preview_url, {'selected': '0', 'match-0': other_user_card.pk})
    assert b'Choose an existing card from the suggestions' in foreign.content
    assert Card.objects.filter(user=root.user).count() == 1

    result = client.post(preview_url, {'selected': '0', 'match-0': original.pk}, follow=True)
    assert b'Created 0, updated 1' in result.content
    original.refresh_from_db()
    state.refresh_from_db()
    assert original.import_id == original_id
    assert original.deck.full_path() == f'{root.name}/current.md'
    assert original.back_md == 'The sum at a node is zero.'
    assert state.interval_days == 12
    assert original.review_note.note == 'Check the answer'

    second = client.post(reverse('imports:upload'), {'upload': _build_zip({'current.md': uploaded_text}), 'deck': root.pk})
    client.post(second.url, {'selected': '0'})
    assert Card.objects.filter(user=root.user).count() == 2


def test_stale_match_is_rejected_without_overwriting_the_card(client, card_factory):
    existing = card_factory(front_md='What is a bipolar junction transistor?', back_md='Old answer')
    client.force_login(existing.user)
    preview = client.post(reverse('imports:upload'), {'upload': _build_zip({'bjt.md': 'What is a bipolar junction transistor? #card\nImported answer'})})
    existing.back_md = 'Edited after preview'
    existing.save(update_fields=['back_md', 'updated_at'])

    result = client.post(preview.url, {'selected': '0', 'match_updates': f'{{"0":"{existing.pk}"}}'})
    assert b'A suggested card has changed' in result.content
    existing.refresh_from_db()
    assert existing.back_md == 'Edited after preview'
    assert Card.objects.filter(user=existing.user).count() == 1


def test_two_incoming_cards_cannot_update_the_same_suggested_card(client, card_factory):
    existing = card_factory(front_md='What is a bipolar junction transistor?', back_md='Original answer')
    client.force_login(existing.user)
    question = existing.front_md
    preview = client.post(reverse('imports:upload'), {
        'upload': _build_zip({'bjt.md': f'{question} #card\nFirst answer\n\n{question} #card\nSecond answer'}),
    })
    result = client.post(preview.url, {'selected': '0,1', 'match-0': existing.pk, 'match-1': existing.pk})
    assert b'Select each existing card at most once per import.' in result.content
    existing.refresh_from_db()
    assert existing.back_md == 'Original answer'
    assert Card.objects.filter(user=existing.user).count() == 1
