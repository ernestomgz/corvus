import pytest
from django.urls import reverse

from core.models import Card, ImportSession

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
