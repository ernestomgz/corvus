import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import Card, Deck


@pytest.mark.django_db(transaction=True)
def test_top_level_deck_name_migration_preserves_existing_data(user_factory):
    target = [('core', '0002_unique_top_level_deck_names')]
    start = [('core', '0001_initial')]
    executor = MigrationExecutor(connection)
    head = executor.loader.graph.leaf_nodes('core')
    executor.migrate(start)
    apps = executor.loader.project_state(start).apps
    deck_model = apps.get_model('core', 'Deck')
    card_model = apps.get_model('core', 'Card')
    state_model = apps.get_model('core', 'SchedulingState')

    user = user_factory()
    first = deck_model.objects.create(user_id=user.pk, name='Shared')
    second = deck_model.objects.create(user_id=user.pk, name='Shared')
    card = card_model.objects.create(user_id=user.pk, deck=second)
    state_id = state_model.objects.create(card=card).pk
    deck_model.objects.create(user_id=user_factory().pk, name='Shared')
    deck_model.objects.create(user_id=user.pk, parent=first, name='Shared')

    try:
        with pytest.raises(RuntimeError, match='Duplicate top-level deck names.*Shared'):
            MigrationExecutor(connection).migrate(target)
        assert deck_model.objects.filter(pk__in=[first.pk, second.pk], name='Shared').count() == 2
        assert card_model.objects.filter(pk=card.pk, deck=second).exists()
    finally:
        deck_model.objects.filter(pk=second.pk).update(name='Shared archive')
        MigrationExecutor(connection).migrate(head)

    card = Card.objects.get(pk=card.pk)
    assert card.deck_id == second.pk
    assert card.scheduling_state.pk == state_id
    with pytest.raises(IntegrityError), transaction.atomic():
        Deck.objects.create(user=user, name='Shared')
