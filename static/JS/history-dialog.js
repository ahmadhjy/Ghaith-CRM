(() => {
    const dialog = document.getElementById('history-dialog');
    const heading = document.getElementById('history-title');
    const content = document.getElementById('history-content');
    let activeRequest;

    dialog.addEventListener('close', () => {
        if (!dialog.open) activeRequest?.abort();
    });

    for (const button of document.querySelectorAll('[data-history-url]')) {
        button.addEventListener('click', async () => {
            activeRequest?.abort();
            const request = new AbortController();
            activeRequest = request;
            heading.textContent = button.dataset.historyTitle;
            content.textContent = 'Loading history…';
            dialog.showModal();
            try {
                const response = await fetch(button.dataset.historyUrl, {
                    signal: request.signal, redirect: 'error',
                });
                if (!response.ok) throw new Error('History unavailable.');
                const html = await response.text();
                if (activeRequest === request && dialog.open) content.innerHTML = html;
            } catch {
                if (activeRequest === request && dialog.open) {
                    content.textContent = 'Could not load history. Close this window and try again.';
                }
            }
        });
    }
})();
