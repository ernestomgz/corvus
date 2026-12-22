(() => {
    const celebrated = new Set();
    const celebrate = () => {
        const goal = document.querySelector('[data-goal-celebration]');
        if (!goal) return;
        const key = `corvus-goal:${goal.dataset.goalUser}`;
        const day = goal.dataset.goalCelebration;
        if (celebrated.has(day)) return;
        celebrated.add(day);
        try {
            if ((localStorage.getItem(key) || '') >= day) return;
            localStorage.setItem(key, day);
        } catch {
            // The page still limits the celebration when browser storage is unavailable.
        }
        goal.classList.add('study-goal-celebrate');
    };

    document.addEventListener('DOMContentLoaded', celebrate);
    document.addEventListener('htmx:afterSwap', celebrate);
})();
