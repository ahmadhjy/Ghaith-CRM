(() => {
    const dialog = document.getElementById('order-status-dialog');
    const form = document.getElementById('order-status-form');
    const errorMessage = document.getElementById('order-status-error');
    const submit = form.querySelector('[type="submit"]');
    const back = document.getElementById('order-status-back');
    let pendingOrder;
    let saving = false;

    async function save(select, status, data = new FormData()) {
        data.set('status', status);
        data.set('current_status', select.dataset.current);
        data.set('csrfmiddlewaretoken', form.elements.csrfmiddlewaretoken.value);
        saving = true;
        select.disabled = submit.disabled = back.disabled = true;
        try {
            const response = await fetch(select.dataset.url, {method: 'POST', body: data});
            const payload = await response.json().catch(() => ({}));
            if (!response.ok || payload.status !== status) {
                throw new Error(payload.error || 'Could not update the order status.');
            }
            window.location.reload();
        } catch (error) {
            select.value = select.dataset.current;
            if (dialog.open) errorMessage.textContent = error.message;
            else window.alert(error.message);
        } finally {
            saving = false;
            select.disabled = submit.disabled = back.disabled = false;
        }
    }

    for (const select of document.querySelectorAll('.order-status')) {
        select.addEventListener('change', () => {
            const status = select.value;
            if (status === select.dataset.current) return;
            if (saving) {
                select.value = select.dataset.current;
                return;
            }
            if (status !== 'cancelled') {
                save(select, status);
                return;
            }
            pendingOrder = select;
            select.value = select.dataset.current;
            form.reset();
            errorMessage.textContent = '';
            dialog.showModal();
        });
    }

    back.addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
    form.addEventListener('submit', event => {
        event.preventDefault();
        if (!saving && pendingOrder) {
            errorMessage.textContent = '';
            save(pendingOrder, 'cancelled', new FormData(form));
        }
    });
})();
