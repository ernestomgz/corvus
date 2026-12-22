from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Count

from ..models import Review, StudyGoalChange
from .study_limits import StudyDay, study_day_start, with_study_date


@dataclass(frozen=True)
class GoalProgress:
    date: date
    reviewed: int
    target: int | None
    streak: int

    @property
    def completed(self):
        return self.target is not None and self.reviewed >= self.target

    @property
    def remaining(self):
        return max(0, (self.target or 0) - self.reviewed)

    @property
    def halfway(self):
        return self.target is not None and 2 * self.reviewed >= self.target


def goal_history(user, through):
    return list(StudyGoalChange.objects.filter(user=user, effective_on__lte=through)
                .order_by('-effective_on').values_list('effective_on', 'target'))


def goal_target(history, day):
    return next((target for effective_on, target in history if effective_on <= day), None)


def set_study_goal(study_day, target):
    """Apply the first target today. Later edits take effect on the next study day."""
    today = study_day.date
    tomorrow = today + timedelta(days=1)
    user = study_day.user
    history = goal_history(user, tomorrow)
    if not history:
        if target is not None:
            StudyGoalChange.objects.create(user=user, effective_on=today, target=target)
        return
    if target == goal_target(history, today):
        StudyGoalChange.objects.filter(user=user, effective_on=tomorrow).delete()
    else:
        StudyGoalChange.objects.update_or_create(user=user, effective_on=tomorrow, defaults={'target': target})


def daily_review_counts(reviews, config):
    return with_study_date(reviews, 'reviewed_at', config).order_by().values('study_date').annotate(
        reviewed=Count('pk'), distinct_cards=Count('card_id', distinct=True),
    )


def get_goal_progress(user, *, study_day=None):
    study_day = study_day or StudyDay(user)
    today = study_day.date
    history = goal_history(user, today)
    target = goal_target(history, today)
    reviewed = study_day.reviews.order_by().values('card_id').distinct().count()
    streak = 0
    if target is not None:
        if reviewed >= target:
            streak = 1
        yesterday = today - timedelta(days=1)
        if goal_target(history, yesterday) is not None:
            first_day = history[-1][0]
            prior = Review.objects.filter(
                user=user, reviewed_at__gte=study_day_start(first_day, study_day.config),
                reviewed_at__lt=study_day_start(today, study_day.config),
            )
            previous_day = yesterday
            for counts in daily_review_counts(prior, study_day.config).order_by('-study_date').iterator():
                previous_target = goal_target(history, previous_day)
                if (counts['study_date'] != previous_day or previous_target is None
                        or counts['distinct_cards'] < previous_target):
                    break
                streak += 1
                previous_day -= timedelta(days=1)
    return GoalProgress(date=today, reviewed=reviewed, target=target, streak=streak)
