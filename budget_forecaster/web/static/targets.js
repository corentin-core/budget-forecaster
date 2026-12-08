// Progressive enhancement for the target edit page and management list.
// Everything degrades to plain links/forms when JS is off.

(function () {
  // Show period/end only when "recurring" is checked.
  function syncRecurring(toggle) {
    const on = toggle.checked;
    document.querySelectorAll(toggle.dataset.toggles).forEach(function (el) {
      el.hidden = !on;
      el.querySelectorAll('input, select').forEach(function (field) {
        field.disabled = !on;
      });
    });
  }

  document.querySelectorAll('#recurring-toggle').forEach(function (toggle) {
    syncRecurring(toggle);
    toggle.addEventListener('change', function () {
      syncRecurring(toggle);
    });
  });

  // The yearly profile applies to a recurrence of one month or less, the rule
  // of period_takes_month_amounts. An empty month shows the usual amount.
  const profile = document.getElementById('month-profile');
  if (profile) {
    const form = profile.closest('form');
    const recurring = form.querySelector('#recurring-toggle');
    const periodValue = form.querySelector('[name="period_value"]');
    const periodUnit = form.querySelector('[name="period_unit"]');
    const amount = form.querySelector('[name="amount"]');
    const months = profile.querySelectorAll('[data-month-amount]');
    const isShort = function () {
      const n = parseInt(periodValue.value, 10);
      if (!(n > 0)) return false;
      switch (periodUnit.value) {
        case 'days':
          return n <= 31;
        case 'weeks':
          return n <= 4;
        case 'months':
          return n === 1;
        default:
          return false;
      }
    };
    const syncProfile = function () {
      const on = recurring.checked && isShort();
      profile.hidden = !on;
      months.forEach(function (field) {
        field.disabled = !on;
      });
    };
    [recurring, periodValue, periodUnit].forEach(function (el) {
      el.addEventListener('input', syncProfile);
      el.addEventListener('change', syncProfile);
    });
    amount.addEventListener('input', function () {
      months.forEach(function (field) {
        field.placeholder = amount.value;
      });
    });
    syncProfile();
  }

  // One primary action at a time: while the split section is open, Save would
  // submit the form above it and silently ignore the split fields.
  const splitSection = document.querySelector('[data-split-section]');
  const saveButton = document.querySelector('[data-save-button]');
  if (splitSection && saveButton) {
    const syncSplit = function () {
      saveButton.disabled = splitSection.open;
    };
    syncSplit();
    splitSection.addEventListener('toggle', syncSplit);
  }
})();
