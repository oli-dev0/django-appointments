'use strict';

document.addEventListener('DOMContentLoaded', () => {
    const input = document.querySelector('[name="discount_code"]');
    const button = document.querySelector('.booking-discount-apply');

    if (!input || !button) {
        return;
    }

    const syncButton = () => {
        button.disabled = !input.value.trim();
    };

    input.addEventListener('input', syncButton);
    syncButton();
});
