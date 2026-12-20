const form = document.querySelector('[data-invoice-form]');
if (form) {
    const add = form.querySelector('[data-add-charge]');
    const template = form.querySelector('[data-charge-template]');
    const total = form.elements.namedItem('form-TOTAL_FORMS');
    const maximum = form.elements.namedItem('form-MAX_NUM_FORMS');

    if (add && template && total && maximum) {
        add.hidden = false;
        add.addEventListener('click', () => {
            const index = Number(total.value);
            const limit = Number(maximum.value);
            if (index >= limit) return;

            const charge = template.content.cloneNode(true);
            for (const element of charge.querySelectorAll('[id], [name], [for]')) {
                for (const attribute of ['id', 'name', 'for']) {
                    if (element.hasAttribute(attribute)) {
                        element.setAttribute(attribute, element.getAttribute(attribute).replace('__prefix__', String(index)));
                    }
                }
            }
            const firstInput = charge.querySelector('select');
            form.querySelector('[data-invoice-charges]').append(charge);
            total.value = String(index + 1);
            add.disabled = index + 1 >= limit;
            firstInput?.focus();
        });
    }
}

document.querySelector('[data-print-invoice]')?.addEventListener('click', () => window.print());
