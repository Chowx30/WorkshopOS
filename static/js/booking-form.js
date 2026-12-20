document.querySelectorAll('[data-booking-request]').forEach(form => {
    const service = form.elements.service;
    const placeholder = form.querySelector('[data-quote-placeholder]');
    const quotes = form.querySelectorAll('[data-quote]');

    function updateQuote() {
        let hasQuote = false;
        for (const quote of quotes) {
            quote.hidden = quote.dataset.quote !== service.value;
            hasQuote ||= !quote.hidden;
        }
        placeholder.hidden = hasQuote;
    }

    service.addEventListener('change', updateQuote);
    updateQuote();
});
