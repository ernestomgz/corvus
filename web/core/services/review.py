from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from typing import Optional

from django.db import transaction
from django.db.models import Case, Count, DateTimeField, Q, Value, When
from django.utils import timezone

from ..models import Card, Deck, Review, SchedulingState, StudySet
from ..scheduling import (
    GradeResult,
    SchedulerConfig,
    ensure_state,
    get_scheduler_config,
    grade_card,
    simulate_rating,
)
from .note_sources import note_type_label, preset_source_types
from .study_limits import StudyDay, lock_user_study

RATING_LABELS = {
    0: 'Again',
    1: 'Hard',
    2: 'Good',
    3: 'Easy',
}


@dataclass(frozen=True)
class TodaySummary:
    new_count: int
    review_count: int
    due_count: int
    daily_limit_reached: bool = False
    can_pull_ahead: bool = False


@dataclass(frozen=True)
class StudyScope:
    deck: Optional[Deck] = None
    tag: Optional[str] = None
    study_set: Optional[StudySet] = None
    decks: list[Deck] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source_paths: list[str] = field(default_factory=list)
    source_root_deck: Optional[Deck] = None
    note_type: Optional[str] = None

    @classmethod
    def from_deck(cls, deck: Deck | None):
        if deck is None:
            return None
        return cls(deck=deck)

    @classmethod
    def from_study_set(cls, study_set: StudySet | None, *, note_type: str | None = None):
        if study_set is None:
            return None
        if study_set.kind == StudySet.KIND_DECK:
            return cls(deck=study_set.deck, study_set=study_set)
        if study_set.kind == StudySet.KIND_TAG:
            return cls(tag=study_set.tag, study_set=study_set)
        if study_set.kind == StudySet.KIND_CUSTOM:
            return cls(
                study_set=study_set,
                decks=list(study_set.decks.all()),
                tags=study_set.tags,
                source_paths=study_set.source_paths,
                source_root_deck=study_set.source_root_deck,
                note_type=note_type,
            )
        return cls(study_set=study_set)

    @property
    def deck_target(self) -> Optional[Deck]:
        if self.deck:
            return self.deck
        if self.study_set and self.study_set.kind == StudySet.KIND_DECK:
            return self.study_set.deck
        return None

    @property
    def tag_value(self) -> Optional[str]:
        if self.tag:
            return self.tag
        if self.study_set and self.study_set.kind == StudySet.KIND_TAG:
            return self.study_set.tag
        return None

    def history_key(self) -> str:
        if self.study_set:
            key = f"study_set:{self.study_set.id}"
            return f"{key}:note_type:{self.note_type}" if self.note_type else key
        deck = self.deck_target
        if deck:
            return f"deck:{deck.id}"
        if self.tag_value:
            return f"tag:{self.tag_value}"
        return 'all'

    @property
    def note_type_label(self) -> str:
        return note_type_label(self.note_type) if self.note_type else ''

    @cached_property
    def note_type_cards(self):
        if not self.note_type or not self.study_set or not self.source_root_deck:
            return Card.objects.none()
        types = preset_source_types(self.study_set)
        return Card.objects.filter(
            user_id=self.study_set.user_id,
            source_path__in=[path for path, kind in types.items() if kind == self.note_type],
            deck_id__in=self.source_root_deck.descendant_ids(),
        )


def _resolve_scope(deck: Optional[Deck], scope: Optional[StudyScope]) -> Optional[StudyScope]:
    if scope:
        return scope
    if deck is not None:
        return StudyScope.from_deck(deck)
    return None


def _scoped_states(user, deck: Optional[Deck] = None, scope: Optional[StudyScope] = None):
    resolved_scope = _resolve_scope(deck, scope)
    qs = SchedulingState.objects.select_related('card', 'card__deck', 'card__review_note').filter(card__user=user)
    if resolved_scope:
        if resolved_scope.note_type:
            return qs.filter(card_id__in=resolved_scope.note_type_cards.values('pk'))
        target_deck = resolved_scope.deck_target
        if target_deck is not None:
            qs = qs.filter(card__deck_id__in=target_deck.descendant_ids())
        tag_value = resolved_scope.tag_value
        if tag_value:
            qs = qs.filter(card__tags__contains=[tag_value])
        # Handle custom scope
        if resolved_scope.decks or resolved_scope.tags or resolved_scope.source_paths:
            q_objects = Q()
            if resolved_scope.decks:
                deck_ids = set()
                for d in resolved_scope.decks:
                    deck_ids.update(d.descendant_ids())
                q_objects |= Q(card__deck_id__in=deck_ids)
            if resolved_scope.tags:
                for tag in resolved_scope.tags:
                    q_objects |= Q(card__tags__contains=[tag])
            if resolved_scope.source_paths:
                source_path_filter = Q(card__source_path__in=resolved_scope.source_paths)
                if resolved_scope.source_root_deck:
                    source_path_filter &= Q(card__deck_id__in=resolved_scope.source_root_deck.descendant_ids())
                q_objects |= source_path_filter
            qs = qs.filter(q_objects)
    return qs


def get_today_summary(
    user, deck: Optional[Deck] = None, *, now=None, scope: Optional[StudyScope] = None, study_day: StudyDay | None = None,
) -> TodaySummary:
    study_day = study_day or StudyDay(user, now=now)
    states = _scoped_states(user, deck, scope)
    due = Q(queue_status__in=['learn', 'relearn', 'review'], due_at__lte=study_day.now)
    new = Q(queue_status='new')
    upcoming = ~new & Q(due_at__gt=study_day.now)
    if study_day.remaining_by_deck:
        candidates = states.filter(due | new).annotate(
            priority=Case(When(queue_status__in=['learn', 'relearn'], then=0), When(queue_status='review', then=1), default=2),
            scheduled=Case(When(queue_status='new', then=Value(None)), default='due_at', output_field=DateTimeField()),
        ).order_by('priority', 'scheduled', 'card__created_at', 'card_id').values_list('card_id', 'card__deck_id', 'queue_status')
        counts, limited = study_day.count_in_queue_order(candidates.iterator())
        return TodaySummary(
            new_count=counts['new'], review_count=counts['review'],
            due_count=counts['learn'] + counts['relearn'] + counts['review'], daily_limit_reached=limited,
            can_pull_ahead=study_day.available(states).filter(upcoming).exists(),
        )

    counts = states.aggregate(
        new=Count('pk', filter=new),
        review=Count('pk', filter=Q(queue_status='review', due_at__lte=study_day.now)),
        due=Count('pk', filter=due),
        upcoming=Count('pk', filter=upcoming),
    )
    new_count = min(counts['new'], study_day.new_remaining)
    return TodaySummary(
        new_count=new_count, review_count=counts['review'], due_count=counts['due'],
        daily_limit_reached=new_count < counts['new'], can_pull_ahead=bool(counts['upcoming']),
    )


def get_next_card(
    user,
    deck: Optional[Deck] = None,
    *,
    config: Optional[SchedulerConfig] = None,
    now=None,
    scope: Optional[StudyScope] = None,
    allow_ahead: bool = False,
    study_day: StudyDay | None = None,
) -> Optional[Card]:
    study_day = study_day or StudyDay(user, now=now, config=config)
    now = study_day.now
    states = study_day.available(_scoped_states(user, deck, scope))

    learning = states.filter(queue_status__in=['learn', 'relearn'], due_at__lte=now).order_by('due_at', 'card__created_at', 'card_id')
    state = learning.first()
    if state:
        return state.card

    review_due = states.filter(queue_status='review', due_at__lte=now).order_by('due_at', 'card__created_at', 'card_id').first()
    if review_due:
        return review_due.card

    if study_day.new_remaining:
        new_state = states.filter(queue_status='new').order_by('card__created_at', 'card_id').first()
        if new_state:
            return new_state.card

    if allow_ahead:
        upcoming = states.exclude(queue_status='new').filter(due_at__gt=now).order_by('due_at', 'card__created_at').first()
        if upcoming:
            return upcoming.card
    return None


@transaction.atomic
def grade_card_for_user(
    *,
    user,
    card_id,
    rating: int,
    now=None,
    config: Optional[SchedulerConfig] = None,
) -> tuple[GradeResult, Review]:
    lock_user_study(user)
    card = Card.objects.select_for_update().get(id=card_id, user=user)
    study_day = StudyDay(user, now=now, config=config)
    state = ensure_state(card, study_day.config)
    introduced = state.queue_status == 'new'
    study_day.check_grade(card, is_new=introduced)
    result = grade_card(card, rating, now=study_day.now, config=study_day.config)

    review = Review.objects.create(
        card=card,
        user=user,
        deck_at_review_id=card.deck_id,
        introduced_new_card=introduced,
        rating=rating,
        reviewed_at=study_day.now,
        elapsed_days=result.elapsed_days,
        interval_before=result.interval_before,
        interval_after=result.interval_after,
        ease_before=result.ease_before,
        ease_after=result.ease_after,
    )

    return result, review


def build_rating_previews(card: Card, *, now=None, config: Optional[SchedulerConfig] = None) -> dict[int, dict[str, str]]:
    config = config or get_scheduler_config()
    now = now or timezone.now()
    state = ensure_state(card, config)
    previews: dict[int, dict[str, str]] = {}
    for rating in range(4):
        simulated_state = simulate_rating(state, rating, now=now, config=config)
        due_at = simulated_state.due_at
        previews[rating] = {
            'label': RATING_LABELS[rating],
            'due_at': due_at.isoformat() if due_at else None,
            'humanized': _humanize_due(now, due_at),
        }
    return previews


def _humanize_due(now, due_at: Optional[datetime]) -> str:
    if due_at is None:
        return 'Later'
    delta = due_at - now
    seconds = int(delta.total_seconds())
    if seconds <= 0:
        return 'Now'
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} h"
    days = hours // 24
    if days < 7:
        return f"{days} d"
    weeks = days // 7
    if weeks < 8:
        return f"{weeks} w"
    months = days // 30
    if months < 18:
        return f"{months} mo"
    years = days // 365
    return f"{years} y"
