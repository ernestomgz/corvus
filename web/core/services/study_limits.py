from collections import Counter
from datetime import datetime, time, timedelta
from functools import cached_property

from django.contrib.auth import get_user_model
from django.db.models import Case, DateField, Exists, ExpressionWrapper, F, OuterRef, Q, Value, When
from django.db.models.functions import Coalesce, ExtractHour, TruncDate
from django.utils import timezone

from ..models import Deck, Review, UserSettings
from ..scheduling import get_scheduler_config


class StudyLimitReached(Exception):
    pass


def lock_user_study(user):
    get_user_model().objects.select_for_update().values_list('pk', flat=True).get(pk=user.pk)


def study_day_start(day, config):
    return timezone.make_aware(datetime.combine(day, time(hour=config.day_cutoff_hour)))


def with_study_date(queryset, timestamp, config):
    return queryset.alias(local_date=TruncDate(timestamp), local_hour=ExtractHour(timestamp)).annotate(
        study_date=Case(
            When(local_hour__lt=config.day_cutoff_hour,
                 then=ExpressionWrapper(F('local_date') - Value(1), output_field=DateField())),
            default=F('local_date'),
        ),
    )


class StudyDay:
    def __init__(self, user, *, now=None, config=None):
        self.user = user
        self.now = now or timezone.now()
        if timezone.is_naive(self.now):
            self.now = timezone.make_aware(self.now)
        self.config = config or get_scheduler_config()
        local_now = timezone.localtime(self.now)
        cutoff = time(hour=self.config.day_cutoff_hour)
        day = local_now.date()
        if local_now.time() < cutoff:
            day -= timedelta(days=1)
        self.date = day
        start = study_day_start(day, self.config)
        end = study_day_start(day + timedelta(days=1), self.config)
        self.reviews = Review.objects.filter(user=user, reviewed_at__gte=start, reviewed_at__lt=end, reviewed_at__lte=self.now)

    @cached_property
    def new_remaining(self):
        limit = UserSettings.objects.filter(user=self.user).values_list('new_card_daily_limit', flat=True).first()
        if limit is None:
            limit = self.config.new_limit
        if limit <= 0:
            return 0

        # Older rows lack the queue before grading. A first review at interval zero is the best available signal.
        earlier_review = Review.objects.filter(card_id=OuterRef('card_id')).filter(
            Q(reviewed_at__lt=OuterRef('reviewed_at'))
            | Q(reviewed_at=OuterRef('reviewed_at'), pk__lt=OuterRef('pk'))
        )
        introduced = self.reviews.alias(has_earlier_review=Exists(earlier_review)).filter(
            Q(introduced_new_card=True)
            | Q(introduced_new_card__isnull=True, interval_before=0, has_earlier_review=False)
        ).order_by().values('card_id').distinct().count()
        return max(0, limit - introduced)

    @cached_property
    def _decks(self):
        return {
            pk: (parent_id, limit)
            for pk, parent_id, limit in Deck.objects.filter(user=self.user).values_list('pk', 'parent_id', 'daily_study_limit')
        }

    def _ancestors(self, deck_id):
        visited = set()
        while deck_id in self._decks and deck_id not in visited:
            visited.add(deck_id)
            yield deck_id
            deck_id = self._decks[deck_id][0]

    @cached_property
    def _studied_decks(self):
        # The first grade of the day consumes one place for the deck and each capped ancestor.
        return dict(self.reviews.order_by('card_id', 'reviewed_at', 'pk').distinct('card_id').annotate(
            study_deck=Coalesce('deck_at_review_id', 'card__deck_id'),
        ).values_list('card_id', 'study_deck'))

    @cached_property
    def remaining_by_deck(self):
        remaining = {pk: limit for pk, (_, limit) in self._decks.items() if limit is not None}
        if not remaining:
            return remaining
        for deck_id in self._studied_decks.values():
            for ancestor in self._ancestors(deck_id):
                if ancestor in remaining:
                    remaining[ancestor] -= 1
        return remaining

    @cached_property
    def _capped_ancestors(self):
        return {pk: tuple(ancestor for ancestor in self._ancestors(pk) if ancestor in self.remaining_by_deck) for pk in self._decks}

    @cached_property
    def blocked_decks(self):
        full = {pk for pk, places in self.remaining_by_deck.items() if places <= 0}
        return {pk for pk, ancestors in self._capped_ancestors.items() if not full.isdisjoint(ancestors)} if full else set()

    def available(self, states):
        if not self.blocked_decks:
            return states
        return states.filter(~Q(card__deck_id__in=self.blocked_decks) | Q(card_id__in=self._studied_decks))

    def count_in_queue_order(self, candidates):
        counts = Counter()
        remaining = self.remaining_by_deck.copy()
        new_remaining = self.new_remaining
        limited = False
        for card_id, deck_id, queue in candidates:
            if queue == 'new' and not new_remaining:
                limited = True
                continue
            ancestors = () if card_id in self._studied_decks else self._capped_ancestors.get(deck_id, ())
            if any(remaining[ancestor] <= 0 for ancestor in ancestors):
                limited = True
                continue
            for ancestor in ancestors:
                remaining[ancestor] -= 1
            if queue == 'new':
                new_remaining -= 1
            counts[queue] += 1
        return counts, limited

    def check_grade(self, card, *, is_new):
        if card.deck_id in self.blocked_decks and card.pk not in self._studied_decks:
            raise StudyLimitReached('Daily study limit reached for this deck.')
        if is_new and not self.new_remaining:
            raise StudyLimitReached('Daily new card limit reached.')
