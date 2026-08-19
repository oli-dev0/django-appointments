'use strict';

document.addEventListener('DOMContentLoaded', () => {
    const premiumInputs = document.querySelectorAll('[data-service-category="premium"]');
    const extraInputs = document.querySelectorAll('[data-service-category="extra"]');

    if (!premiumInputs.length || !extraInputs.length) {
        return;
    }

    const syncExtraInputs = () => {
        const premiumSelected = Array.from(premiumInputs).some((input) => input.checked);

        extraInputs.forEach((input) => {
            input.disabled = !premiumSelected;
            if (!premiumSelected) {
                input.checked = false;
            }
        });
    };

    premiumInputs.forEach((input) => input.addEventListener('change', syncExtraInputs));
    syncExtraInputs();
});
