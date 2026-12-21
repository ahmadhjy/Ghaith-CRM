(() => {
    const form = document.getElementById('request-stage-form');
    const dialog = document.getElementById('request-stage-dialog');
    const feedback = document.getElementById('request-stage-error');
    const fields = [...form.querySelectorAll('[data-stage]')];
    const csrf = form.elements.csrfmiddlewaretoken.value;
    const notesField = document.getElementById('request-stage-notes');
    const notes = form.elements.request_notes;
    let active;
    let saving = false;

    async function post(url, body) {
        const response = await fetch(url, {
            method: 'POST',
            headers: {'X-CSRFToken': csrf, Accept: 'application/json'},
            body,
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
            throw new Error(data.error || 'Could not save. Refresh the page and try again.');
        }
        return data;
    }

    async function save(select, stage, data = new FormData()) {
        data.set('stage', stage);
        saving = true;
        select.disabled = true;
        try {
            const result = await post(select.dataset.url, data);
            if (result.warning) window.alert(result.warning);
            window.location.reload();
        } catch (error) {
            if (dialog.open) feedback.textContent = error.message;
            else window.alert(error.message);
        } finally {
            saving = false;
            select.value = select.dataset.current;
            select.disabled = false;
        }
    }

    function updateNotes() {
        const other = form.querySelector('[data-stage="done"] [value="Other"]');
        const show = active?.stage === 'done' && other?.checked;
        notesField.hidden = !show;
        notes.disabled = !show;
    }
    form.addEventListener('change', updateNotes);

    document.querySelectorAll('.request-stage').forEach(select => {
        select.addEventListener('change', () => {
            const stage = select.value;
            if (!fields.some(field => field.dataset.stage === stage)) {
                save(select, stage);
                return;
            }
            active = {select, stage};
            feedback.textContent = '';
            form.reset();
            document.getElementById('request-stage-heading').textContent =
                select.selectedOptions[0].textContent;
            form.elements.selling_price.value = select.dataset.selling;
            form.elements.net.value = select.dataset.net;
            form.elements.follow_up_date.value = select.dataset.followUp;
            for (const field of fields) {
                field.hidden = field.dataset.stage !== stage;
                for (const input of field.querySelectorAll('input, textarea')) {
                    input.disabled = field.hidden;
                    input.required = !field.hidden && input.type !== 'checkbox';
                }
            }
            notes.value = select.dataset.notes;
            updateNotes();
            select.value = select.dataset.current;
            dialog.showModal();
        });
    });
    document.getElementById('request-stage-cancel').onclick = () => { if (!saving) dialog.close(); };
    dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (saving || !active) return;
        const submit = form.querySelector('[type=submit]');
        submit.disabled = true;
        feedback.textContent = '';
        await save(active.select, active.stage, new FormData(form));
        submit.disabled = false;
    });

    document.querySelectorAll('[data-copy-phone]').forEach(button => {
        let feedbackTimeout;
        button.addEventListener('click', async () => {
            const status = button.nextElementSibling;
            window.clearTimeout(feedbackTimeout);
            try {
                await navigator.clipboard.writeText(button.dataset.copyPhone);
                status.textContent = 'Copied';
            } catch {
                status.textContent = 'Copy failed';
            }
            feedbackTimeout = window.setTimeout(() => { status.textContent = ''; }, 2000);
        });
    });

    document.querySelectorAll('.request-summary-sync').forEach(button => {
        button.addEventListener('click', async () => {
            button.disabled = true;
            button.setAttribute('aria-busy', 'true');
            try {
                let result = await post(button.dataset.url);
                for (let attempt = 0; attempt < 3 && result.status === 'pending'; attempt++) {
                    const delay = result.retry_after_seconds;
                    if (delay > 15) break;
                    await new Promise(resolve => window.setTimeout(resolve, delay * 1000));
                    result = await post(button.dataset.url);
                }
                if (result.status === 'pending') {
                    window.alert(result.message);
                    return;
                }
                const parent = button.closest('.request-summary-actions');
                parent.querySelector('.request-summary-text').textContent = result.summary ||
                    'This conversation has no messages yet.';
                parent.querySelector('.request-summary-date').textContent = result.generated_at
                    ? 'Generated ' + result.generated_at : 'Generation date unavailable';
                parent.querySelector('.request-summary-toggle').setAttribute('aria-expanded', 'true');
            } catch (error) {
                window.alert(error.message);
            } finally {
                button.disabled = false;
                button.removeAttribute('aria-busy');
            }
        });
    });

    document.querySelectorAll('.request-summary-toggle').forEach(button => {
        button.addEventListener('click', () => {
            const wasOpen = button.getAttribute('aria-expanded') === 'true';
            document.querySelectorAll('.request-summary-toggle[aria-expanded="true"]').forEach(open => {
                open.setAttribute('aria-expanded', 'false');
            });
            if (!wasOpen) button.setAttribute('aria-expanded', 'true');
            else button.blur();
        });
        button.addEventListener('keydown', event => {
            if (event.key === 'Escape') {
                button.setAttribute('aria-expanded', 'false');
                button.blur();
            }
        });
    });
})();
