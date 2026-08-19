(() => {
  'use strict';

  const calendar = document.querySelector('[data-booking-calendar]');
  if (!calendar) {
    return;
  }

  const dateInput = document.querySelector('#id_date');
  const fallback = document.querySelector('[data-date-fallback]');
  const monthHeading = calendar.querySelector('[data-calendar-month]');
  const daysContainer = calendar.querySelector('[data-calendar-days]');
  const status = calendar.querySelector('[data-calendar-status]');
  const previousButton = calendar.querySelector('[data-calendar-previous]');
  const nextButton = calendar.querySelector('[data-calendar-next]');
  const timeFieldset = document.querySelector('#booking-times');
  const timeOptions = document.querySelector('[data-time-options]');
  const form = calendar.closest('form');
  const initialCheckedTime = timeOptions?.querySelector('input:checked')?.value || '';
  const monthFormatter = new Intl.DateTimeFormat('nl-BE', {
    month: 'long',
    year: 'numeric',
  });
  const dayFormatter = new Intl.DateTimeFormat('nl-BE', {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  });
  let displayedMonth = calendar.dataset.initialMonth;
  let selectedDate = calendar.dataset.selectedDate || dateInput?.value || '';
  let pending = false;
  let latestAvailability = null;

  const parseMonth = (monthValue) => {
    const [year, month] = monthValue.split('-').map(Number);
    return { year, month };
  };

  const monthValue = (year, month) => `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}`;

  const isoDate = (year, month, day) => `${monthValue(year, month)}-${String(day).padStart(2, '0')}`;

  const adjacentMonth = (value, offset) => {
    const { year, month } = parseMonth(value);
    const adjusted = new Date(year, month - 1 + offset, 1);
    return monthValue(adjusted.getFullYear(), adjusted.getMonth() + 1);
  };

  const setStatus = (message, className = '') => {
    status.replaceChildren();
    status.className = `booking-calendar__status ${className}`.trim();
    if (message) {
      const paragraph = document.createElement('p');
      paragraph.textContent = message;
      status.append(paragraph);
    }
  };

  const markEnhanced = () => {
    if (!form.querySelector('[name="calendar_enhanced"]')) {
      const marker = document.createElement('input');
      marker.type = 'hidden';
      marker.name = 'calendar_enhanced';
      marker.value = '1';
      form.append(marker);
    }
  };

  const unmarkEnhanced = () => {
    form.querySelector('[name="calendar_enhanced"]')?.remove();
  };

  const showEmptyStatus = (allMonthsUnavailable) => {
    setStatus(allMonthsUnavailable ? calendar.dataset.allEmptyText : calendar.dataset.emptyText, 'is-empty');
    const link = document.createElement('a');
    link.href = calendar.dataset.contactUrl;
    link.textContent = calendar.dataset.contactLabel;
    status.append(link);
  };

  const renderTimes = (dateValue, times, selectedTime = '') => {
    if (!timeOptions || !timeFieldset) {
      return;
    }
    timeOptions.replaceChildren();
    const list = document.createElement('div');
    times.forEach((time, index) => {
      const label = document.createElement('label');
      const input = document.createElement('input');
      const text = document.createElement('span');
      input.type = 'radio';
      input.name = 'starts_at';
      input.id = `id_starts_at_${index}`;
      input.value = time.value;
      input.checked = time.value === selectedTime;
      label.htmlFor = input.id;
      text.textContent = time.label;
      label.append(input, text);
      list.append(label);
    });
    timeOptions.append(list);
    timeFieldset.dataset.selectedDate = dateValue;
  };

  const focusDateButton = (dateValue) => {
    daysContainer.querySelector(`[data-date="${dateValue}"]`)?.focus();
  };

  const selectDate = (dateValue) => {
    const times = latestAvailability?.times_by_date?.[dateValue] || [];
    if (!times.length) {
      return;
    }
    selectedDate = dateValue;
    dateInput.value = dateValue;
    renderTimes(dateValue, times);
    daysContainer.querySelectorAll('[data-date]').forEach((button) => {
      const isSelected = button.dataset.date === dateValue;
      button.setAttribute('aria-pressed', String(isSelected));
      button.classList.toggle('is-selected', isSelected);
      button.tabIndex = isSelected ? 0 : -1;
    });
    timeFieldset.focus({ preventScroll: true });
    timeFieldset.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  };

  const renderCalendar = (availability) => {
    const { year, month } = parseMonth(availability.month);
    const firstDayOffset = (new Date(year, month - 1, 1).getDay() + 6) % 7;
    const numberOfDays = new Date(year, month, 0).getDate();
    const availableDates = new Set(availability.available_dates);
    monthHeading.textContent = monthFormatter.format(new Date(year, month - 1, 1));
    daysContainer.replaceChildren();

    for (let index = 0; index < firstDayOffset; index += 1) {
      const spacer = document.createElement('span');
      spacer.className = 'booking-calendar__spacer';
      spacer.setAttribute('aria-hidden', 'true');
      daysContainer.append(spacer);
    }

    let firstEnabledButton = null;
    for (let day = 1; day <= numberOfDays; day += 1) {
      const dateValue = isoDate(year, month, day);
      const isPast = dateValue < availability.today;
      const isAvailable = availableDates.has(dateValue);
      const isSelected = isAvailable && dateValue === selectedDate;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = String(day);
      button.dataset.date = dateValue;
      button.setAttribute('role', 'gridcell');
      button.setAttribute('aria-pressed', String(isSelected));
      button.setAttribute(
        'aria-label',
        `${dayFormatter.format(new Date(year, month - 1, day))}${isPast ? ', verstreken' : isAvailable ? ', beschikbaar' : ', niet beschikbaar'}`,
      );
      button.disabled = !isAvailable;
      button.classList.toggle('is-past', isPast);
      button.classList.toggle('is-unavailable', !isPast && !isAvailable);
      button.classList.toggle('is-selected', isSelected);
      button.tabIndex = isSelected ? 0 : -1;
      if (isAvailable && !firstEnabledButton) {
        firstEnabledButton = button;
      }
      button.addEventListener('click', () => selectDate(dateValue));
      daysContainer.append(button);
    }

    if (!daysContainer.querySelector('[aria-pressed="true"]') && firstEnabledButton) {
      firstEnabledButton.tabIndex = 0;
    }
    if (availableDates.size === 0) {
      showEmptyStatus(!availability.has_future_schedule);
    } else {
      setStatus('');
    }
  };

  const setPending = (isPending) => {
    pending = isPending;
    calendar.classList.toggle('is-loading', isPending);
    previousButton.disabled = isPending || !latestAvailability?.can_navigate_previous;
    nextButton.disabled = isPending || !latestAvailability?.can_navigate_next;
    calendar.setAttribute('aria-busy', String(isPending));
  };

  const loadMonth = async (requestedMonth, { focusHeading = false } = {}) => {
    if (pending) {
      return;
    }
    setPending(true);
    setStatus(calendar.dataset.loadingText);
    try {
      const url = new URL(calendar.dataset.availabilityUrl, window.location.origin);
      url.searchParams.set('month', requestedMonth);
      const response = await fetch(url, {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) {
        throw new Error('Availability request failed.');
      }
      const availability = await response.json();
      if (availability.month !== requestedMonth || !Array.isArray(availability.available_dates)) {
        throw new Error('Invalid availability response.');
      }
      displayedMonth = availability.month;
      latestAvailability = availability;
      renderCalendar(availability);
      if (selectedDate && availability.times_by_date[selectedDate]) {
        renderTimes(selectedDate, availability.times_by_date[selectedDate], initialCheckedTime);
      }
      fallback.hidden = true;
      markEnhanced();
      previousButton.disabled = !availability.can_navigate_previous;
      nextButton.disabled = !availability.can_navigate_next;
      if (focusHeading) {
        monthHeading.focus();
      }
    } catch (_error) {
      fallback.hidden = false;
      unmarkEnhanced();
      setStatus(calendar.dataset.errorText, 'is-error');
    } finally {
      setPending(false);
    }
  };

  previousButton.addEventListener('click', () => {
    if (!pending && !previousButton.disabled) {
      loadMonth(adjacentMonth(displayedMonth, -1), { focusHeading: true });
    }
  });
  nextButton.addEventListener('click', () => {
    if (!pending && !nextButton.disabled) {
      loadMonth(adjacentMonth(displayedMonth, 1), { focusHeading: true });
    }
  });

  daysContainer.addEventListener('keydown', (event) => {
    const current = event.target.closest('[data-date]');
    if (!current) {
      return;
    }
    const enabledButtons = [...daysContainer.querySelectorAll('[data-date]:not(:disabled)')];
    const currentIndex = enabledButtons.indexOf(current);
    let target = null;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      target = enabledButtons[currentIndex - 1];
    } else if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      target = enabledButtons[currentIndex + 1];
    } else if (event.key === 'Home') {
      target = enabledButtons[0];
    } else if (event.key === 'End') {
      target = enabledButtons.at(-1);
    } else if (event.key === 'PageUp' && !previousButton.disabled) {
      event.preventDefault();
      loadMonth(adjacentMonth(displayedMonth, -1), { focusHeading: true });
      return;
    } else if (event.key === 'PageDown' && !nextButton.disabled) {
      event.preventDefault();
      loadMonth(adjacentMonth(displayedMonth, 1), { focusHeading: true });
      return;
    } else {
      return;
    }
    event.preventDefault();
    target?.focus();
  });

  document.querySelector('[data-calendar-error-link]')?.addEventListener('click', (event) => {
    event.preventDefault();
    const selectedButton = daysContainer.querySelector('[aria-pressed="true"]');
    (selectedButton || calendar).focus();
  });

  calendar.hidden = false;
  loadMonth(displayedMonth).then(() => {
    if (selectedDate) {
      focusDateButton(selectedDate);
    }
  });
})();
