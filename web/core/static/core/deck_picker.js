(() => {
    const initialized = new WeakSet();
    const normalize = text => text.normalize('NFD').replace(/\p{M}/gu, '').toLocaleLowerCase();

    function setup(picker) {
        if (initialized.has(picker)) return;
        const select = picker.querySelector('select');
        const controls = picker.querySelector('[data-deck-search]');
        if (!select || !controls || Array.from(select.options).filter(option => option.value).length < 2) return;

        initialized.add(picker);
        const input = controls.querySelector('input');
        const status = controls.querySelector('[data-deck-search-status]');
        const options = Array.from(select.options);
        const labels = new Map(options.map(option => [option, normalize(option.textContent)]));

        function filter() {
            const selected = select.value;
            const terms = normalize(input.value).trim().split(/\s+/).filter(Boolean);
            const matches = options.filter(option => option.value && terms.every(term => labels.get(option).includes(term)));
            const allowed = new Set(matches);
            select.replaceChildren(...options.filter(option => !option.value || option.value === selected || allowed.has(option)));
            select.value = selected;
            status.textContent = terms.length ? `${matches.length} matching ${matches.length === 1 ? 'deck' : 'decks'}` : '';
        }

        input.addEventListener('input', filter);
        input.addEventListener('keydown', event => {
            if (event.key === 'Enter') {
                event.preventDefault();
                select.focus();
            }
        });
        select.addEventListener('change', () => {
            input.value = '';
            filter();
        });
        controls.hidden = false;
    }

    function setupAll(root) {
        if (!root?.querySelectorAll) return;
        if (root.matches?.('[data-deck-picker]')) setup(root);
        for (const picker of root.querySelectorAll('[data-deck-picker]')) setup(picker);
    }

    setupAll(document);
    document.addEventListener('htmx:load', event => setupAll(event.detail.elt));
})();
