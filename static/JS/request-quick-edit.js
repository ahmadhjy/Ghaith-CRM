(() => {
    const dialog = document.getElementById('request-quick-edit');
    const content = dialog.querySelector('[data-quick-content]');
    let load;

    function updateStage(form) {
        const stage = form.elements.stage.value;
        for (const fields of form.querySelectorAll('[data-quick-stage]')) {
            fields.hidden = fields.dataset.quickStage !== stage || stage === form.dataset.initialStage;
            for (const input of fields.querySelectorAll('input')) input.disabled = fields.hidden;
        }
    }

    function showForm(html) {
        content.innerHTML = html;
        const form = content.querySelector('[data-quick-form]');
        updateStage(form);
        return form;
    }

    dialog.addEventListener('close', () => load?.abort());
    for (const button of document.querySelectorAll('[data-quick-edit]')) {
        button.addEventListener('click', async () => {
            load?.abort();
            const request = new AbortController();
            load = request;
            content.textContent = 'Loading request…';
            dialog.showModal();
            try {
                const response = await fetch(button.dataset.quickEdit, {signal: request.signal, redirect: 'error'});
                if (!response.ok) throw new Error();
                const html = await response.text();
                if (load !== request || !dialog.open) return;
                const form = showForm(html);
                if (button.hasAttribute('data-focus-destination')) form.elements.destination.focus();
            } catch {
                if (!request.signal.aborted) content.textContent = 'Could not load this request.';
            }
        });
    }

    content.addEventListener('change', event => {
        const input = event.target;
        if (input.name === 'stage') updateStage(input.form);
        if (input.name === 'reasons' && input.value === 'Other' && input.checked &&
            input.form.elements.stage.value === 'done') {
            input.form.querySelector('[data-request-notes] textarea').focus();
        }
    });

    content.addEventListener('submit', async event => {
        const form = event.target;
        if (!form.matches('[data-quick-form]')) return;
        event.preventDefault();
        const save = form.querySelector('[type="submit"]');
        save.disabled = true;
        try {
            const response = await fetch(form.action, {method: 'POST', body: new FormData(form), redirect: 'error'});
            if (response.status === 422) {
                showForm(await response.text());
                return;
            }
            if (!response.ok) throw new Error();
            const result = await response.json();
            if (result.warning) window.alert(result.warning);
            window.location.reload();
        } catch {
            form.querySelector('[data-quick-error]').textContent = 'Could not save this request. Try again.';
            save.disabled = false;
        }
    });
})();
