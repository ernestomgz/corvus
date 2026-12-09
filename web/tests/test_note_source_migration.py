import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.models import NoteSource


@pytest.mark.django_db(transaction=True)
def test_existing_notes_are_backfilled_as_questions(user_factory):
    executor = MigrationExecutor(connection)
    head = executor.loader.graph.leaf_nodes('core')
    start = [('core', '0002_unique_top_level_deck_names')]
    executor.migrate(start)
    apps = executor.loader.project_state(start).apps
    deck_model = apps.get_model('core', 'Deck')
    card_model = apps.get_model('core', 'Card')
    try:
        user = user_factory()
        root = deck_model.objects.create(user_id=user.pk, name='STEM')
        note_deck = deck_model.objects.create(user_id=user.pk, parent=root, name='BJT.md')
        for path in ['Electronics/BJT.md', 'Electronics/BJT.md', None]:
            card_model.objects.create(user_id=user.pk, deck=note_deck, source_path=path)
    finally:
        MigrationExecutor(connection).migrate(head)

    source = NoteSource.objects.get(user=user)
    assert (source.source_root_deck_id, source.source_path, source.note_type) == (root.id, 'Electronics/BJT.md', 'questions')
