'use strict';
(() => {
    document.getElementById('print-selection')?.addEventListener('click', () => window.print());
    const data = document.getElementById('study-selection-catalog');
    if (!data) return;
    const catalog = JSON.parse(data.textContent);
    const disease = document.getElementById('selection-disease');
    const exposure = document.getElementById('selection-exposure');
    const outcome = document.getElementById('selection-outcome');
    const label = document.getElementById('selection-outcome-label');
    const fill = (select, values) => {
        const previous = select.value;
        select.replaceChildren(...values.map(value => new Option(value, value)));
        if (values.includes(previous)) select.value = previous;
    };
    const updateOutcomes = () => {
        const values = catalog[disease.value][exposure.value];
        fill(outcome, values);
        label.hidden = values.length <= 1;
        disease.form.classList.toggle('selection-filters--outcomes', values.length > 1);
    };
    disease.addEventListener('change', () => {
        fill(exposure, Object.keys(catalog[disease.value]));
        updateOutcomes();
    });
    exposure.addEventListener('change', updateOutcomes);
})();
