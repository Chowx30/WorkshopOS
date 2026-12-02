(() => {
    // Apply the selected table order while preserving the existing search and date filters.
    document.querySelectorAll('[data-job-sort]').forEach(select => {
        select.addEventListener('change', () => select.form.requestSubmit());
    });
    // Header actions reveal the native status editor before scrolling to it.
    document.querySelectorAll('[data-open-job-status]').forEach(link => {
        link.addEventListener('click', () => {
            const editor = document.getElementById('update-job-status');
            if (editor) editor.open = true;
        });
    });
    // Filter vehicle options locally; Django repeats the ownership checks on every POST.
    const choices = document.getElementById('job-vehicle-choices');
    const customer = document.getElementById('id_customer');
    const vehicle = document.getElementById('id_vehicle');
    const register = document.getElementById('register-job-vehicle');
    if (choices && customer && vehicle) {
        const vehicles = JSON.parse(choices.textContent);
        const registerUrl = register?.getAttribute('href');
        const updateVehicles = () => {
            const selected = vehicle.value;
            vehicle.replaceChildren(new Option('Select this customer’s vehicle', ''));
            vehicles.filter(item => String(item.customer) === customer.value).forEach(item => {
                vehicle.add(new Option(item.label, String(item.id), false, String(item.id) === selected));
            });
            if (register) register.href = customer.value ? `${registerUrl}?customer=${encodeURIComponent(customer.value)}` : registerUrl;
        };
        customer.addEventListener('change', () => { vehicle.value = ''; updateVehicles(); });
        updateVehicles();
    }
    // Row clicks open details; real links retain keyboard access and browser link behavior.
    document.querySelectorAll('tr[data-job-url]').forEach(row => {
        row.addEventListener('click', event => {
            if (event.target.closest('a, button, input, select') || window.getSelection().toString()) return;
            if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) window.location.assign(row.dataset.jobUrl);
        });
    });
})();
