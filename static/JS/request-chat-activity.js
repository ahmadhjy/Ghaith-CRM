(() => {
    const badges = [...document.querySelectorAll('[data-chat-request]')];
    if (!badges.length) return;
    const ids = [...new Set(badges.map(badge => badge.dataset.chatRequest))];
    let loading = false;

    function refresh() {
        const now = Date.now();
        for (const badge of badges) {
            const direction = badge.dataset.chatDirection;
            const overdue = direction === 'inbound' && Date.parse(badge.dataset.chatDue) <= now;
            badge.hidden = !direction;
            badge.closest('tr')?.classList.toggle('overdue-lead', overdue);
            badge.classList.toggle('request-chat-activity--replied', direction === 'outbound');
            badge.classList.toggle('request-chat-activity--overdue', overdue);
            badge.querySelector('[data-chat-state]').textContent = direction === 'outbound'
                ? 'Outbound · Replied' : (overdue ? 'Inbound · Reply overdue' : 'Inbound · Awaiting reply');
        }
    }

    async function sync() {
        if (document.hidden || loading) return;
        loading = true;
        try {
            for (let index = 0; index < ids.length; index += 50) {
                const url = new URL(badges[0].dataset.chatUrl, window.location.origin);
                for (const id of ids.slice(index, index + 50)) url.searchParams.append('id', id);
                if (badges[0].dataset.chatPerformance) url.searchParams.set('performance', '1');
                const response = await fetch(url, {headers: {'Accept': 'application/json'}});
                if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) continue;
                const activity = await response.json();
                for (const badge of badges) {
                    const item = activity[badge.dataset.chatRequest];
                    if (!item) continue;
                    badge.dataset.chatDirection = item.direction;
                    badge.dataset.chatDue = item.due;
                    const label = badge.querySelector('[data-chat-due-label]');
                    label.hidden = !item.due_label;
                    label.textContent = item.due_label ? `Due ${item.due_label}` : '';
                }
                refresh();
            }
        } catch {
            // Keep the last known activity when the page is briefly offline.
        } finally {
            loading = false;
        }
    }

    refresh();
    window.setInterval(refresh, 1000);
    window.setInterval(sync, 15000);
    document.addEventListener('visibilitychange', sync);
})();
