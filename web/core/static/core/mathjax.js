(() => {
    window.MathJax = {
        tex: {
            inlineMath: [['$', '$'], ['\\(', '\\)']],
            displayMath: [['$$', '$$'], ['\\[', '\\]']],
            processEscapes: true,
        },
        options: {
            skipHtmlTags: ['script', 'noscript', 'style', 'textarea', 'pre'],
            processHtmlClass: 'math|math-inline|math-block',
        },
    };

    document.addEventListener('htmx:beforeCleanupElement', ({ detail: { elt } }) => {
        if (elt.localName === 'mjx-container') {
            window.MathJax.typesetClear?.([elt]);
        }
    });

    // MathJax typesets the initial page. Queue each swapped fragment behind that work.
    let queuedTypeset;
    document.addEventListener('htmx:afterSwap', ({ detail: { elt } }) => {
        const mathJax = window.MathJax;
        if (!mathJax.startup?.promise) return;

        queuedTypeset = (queuedTypeset ?? mathJax.startup.promise)
            .then(() => {
                if (elt.isConnected) return mathJax.typesetPromise([elt]);
            })
            .catch(error => console.error('MathJax could not typeset the updated content.', error));
    });
})();
