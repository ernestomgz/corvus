(() => {
    const live = document.getElementById('study-goal-live');
    if (!live) return;

    const celebrated = new Set();
    let previous;

    live.addEventListener('htmx:beforeSwap', (event) => {
        if (event.detail.target !== live) return;
        const goal = live.querySelector('[data-goal-day]');
        previous = {
            day: goal.dataset.goalDay,
            completed: goal.hasAttribute('data-goal-celebration'),
            reviewed: goal.querySelector('progress')?.value ?? 0,
        };
    });

    live.addEventListener('htmx:afterSwap', (event) => {
        if (event.detail.target !== live ||
            event.detail.requestConfig.triggeringEvent?.type !== 'study-goal-rated') return;

        const goal = live.querySelector('[data-goal-celebration]');
        if (!goal || !previous) return;
        const key = `corvus-goal:${goal.dataset.goalUser}`;
        const day = goal.dataset.goalCelebration;
        const sameDay = previous.day === day;
        if (sameDay && previous.completed) return;
        if (celebrated.has(day)) return;
        celebrated.add(day);
        try {
            if ((localStorage.getItem(key) || '') >= day) return;
            localStorage.setItem(key, day);
        } catch {
            // The page still limits the celebration when browser storage is unavailable.
        }
        const target = goal.querySelector('progress').max;
        const previousRatio = sameDay ? Math.min(previous.reviewed / target, 1) : 0;
        goal.style.setProperty('--goal-progress-gap', `${100 - previousRatio * 100}%`);
        goal.classList.add('study-goal-celebrate');
    });
})();
