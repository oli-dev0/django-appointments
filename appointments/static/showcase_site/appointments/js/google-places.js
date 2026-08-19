(() => {
  'use strict';

  const root = document.querySelector('[data-google-location]');
  if (!root || root.dataset.initialized === 'true') {
    return;
  }
  root.dataset.initialized = 'true';

  const mount = root.querySelector('[data-location-widget], #booking-address-widget-mount');
  const prompt = root.querySelector('[data-location-prompt]');
  const privacy = root.querySelector('[data-location-privacy]');
  const placeIdInput = root.querySelector('[name="google_place_id"]');
  const displayInput = root.querySelector('[name="google_place_display"]');
  const selected = root.querySelector('[data-location-selected]');
  const selectedAddress = root.querySelector('[data-location-selected-address]');
  const replaceButton = root.querySelector('[data-location-replace]');
  const houseNumberStep = root.querySelector('[data-house-number-step]');
  const houseNumberInput = root.querySelector('[data-house-number]');
  const houseNumberCheck = root.querySelector('[data-house-number-check]');
  const status = root.querySelector('[data-location-status]');
  const fallback = root.querySelector('[data-location-fallback]');
  const form = root.closest('form');
  const continueButton = form?.querySelector('button[name="action"][value="continue"]');
  let autocomplete;
  let selectedStreet;
  let selectionVersion = 0;

  if (!mount || !placeIdInput || !displayInput || !selected || !selectedAddress || !status) {
    return;
  }

  const setStatus = (message) => {
    status.textContent = message;
  };

  const setAddressSearchVisible = (visible) => {
    mount.hidden = !visible;
    if (prompt) {
      prompt.hidden = !visible;
    }
    if (privacy) {
      privacy.hidden = !visible;
    }
  };

  const componentValue = (place, type) => place.addressComponents
    ?.find((component) => component.types.includes(type))
    ?.longText?.trim() || '';

  const normalizedValue = (value) => value.toLocaleLowerCase('nl-BE')
    .replace(/[^\p{L}\p{N}]/gu, '');

  const hasCompleteAddress = (place) => Boolean(
    place.id
    && place.formattedAddress
    && componentValue(place, 'street_number')
    && componentValue(place, 'route')
    && componentValue(place, 'postal_code')
    && componentValue(place, 'country'),
  );

  const streetPreview = (place) => {
    const route = componentValue(place, 'route');
    const postalCode = componentValue(place, 'postal_code');
    const locality = componentValue(place, 'locality') || componentValue(place, 'postal_town');
    const cityLine = [postalCode, locality].filter(Boolean).join(' ');
    return { streetLine: route, cityLine };
  };

  const renderSelectedAddress = (streetLine, cityLine = '') => {
    const lines = [streetLine, cityLine].filter(Boolean);
    selectedAddress.replaceChildren();
    lines.forEach((line, index) => {
      if (index) {
        selectedAddress.append(document.createElement('br'));
      }
      selectedAddress.append(document.createTextNode(line));
    });
  };

  const renderFormattedAddress = (address) => {
    const [streetLine = address, cityLine = ''] = address.split(',').map((part) => part.trim());
    renderSelectedAddress(streetLine, cityLine);
  };

  const hideHouseNumberStep = () => {
    selectedStreet = undefined;
    if (houseNumberStep) {
      houseNumberStep.hidden = true;
    }
    if (houseNumberInput) {
      houseNumberInput.value = '';
    }
  };

  const acceptAddress = (place) => {
    const streetLine = [
      componentValue(place, 'route'),
      componentValue(place, 'street_number'),
    ].filter(Boolean).join(' ');
    const cityLine = [
      componentValue(place, 'postal_code'),
      componentValue(place, 'locality') || componentValue(place, 'postal_town'),
    ].filter(Boolean).join(' ');
    placeIdInput.value = place.id;
    displayInput.value = place.formattedAddress;
    renderSelectedAddress(streetLine, cityLine);
    selected.hidden = false;
    setAddressSearchVisible(false);
    hideHouseNumberStep();
    if (continueButton) {
      continueButton.disabled = false;
    }
    setStatus('');
  };

  const showUnavailable = () => {
    selectionVersion += 1;
    placeIdInput.value = '';
    selected.hidden = true;
    setAddressSearchVisible(false);
    hideHouseNumberStep();
    if (fallback) {
      fallback.hidden = false;
    }
    if (continueButton) {
      continueButton.disabled = true;
    }
    setStatus(root.dataset.unavailableText);
  };

  const clearSelection = ({ keepDisplay = false } = {}) => {
    selectionVersion += 1;
    placeIdInput.value = '';
    if (!keepDisplay) {
      displayInput.value = '';
      selectedAddress.textContent = '';
    }
    selected.hidden = true;
    setAddressSearchVisible(true);
    hideHouseNumberStep();
    if (continueButton) {
      continueButton.disabled = true;
    }
  };

  if (placeIdInput.value && displayInput.value) {
    setAddressSearchVisible(false);
    selected.hidden = false;
    renderFormattedAddress(displayInput.value);
  } else if (continueButton) {
    continueButton.disabled = true;
  }

  replaceButton?.addEventListener('click', () => {
    clearSelection();
    setStatus('');
    autocomplete?.focus();
  });

  const checkHouseNumber = async () => {
    const houseNumber = houseNumberInput?.value.trim() || '';
    if (
      !selectedStreet
      || !houseNumber
      || houseNumber.length > 20
      || !/\d/u.test(houseNumber)
      || !/^[\p{L}\p{N} ./-]+$/u.test(houseNumber)
    ) {
      setStatus(root.dataset.houseNumberErrorText);
      houseNumberInput?.focus();
      return;
    }

    const version = ++selectionVersion;
    houseNumberInput.disabled = true;
    houseNumberCheck.disabled = true;
    setStatus(root.dataset.houseNumberCheckingText);
    try {
      const { AutocompleteSuggestion } = await window.google.maps.importLibrary('places');
      const query = [
        `${selectedStreet.route} ${houseNumber}`,
        selectedStreet.postalCode,
        selectedStreet.locality,
        selectedStreet.country,
      ].filter(Boolean).join(', ');
      const response = await AutocompleteSuggestion.fetchAutocompleteSuggestions({
        input: query,
        includedPrimaryTypes: ['street_address', 'premise', 'subpremise'],
        includedRegionCodes: ['be'],
        locationBias: {
          center: { lat: 50.8503, lng: 4.3517 },
          radius: 50000,
        },
      });
      for (const suggestion of response.suggestions || []) {
        const place = suggestion.placePrediction?.toPlace();
        if (!place) {
          continue;
        }
        await place.fetchFields({ fields: ['id', 'formattedAddress', 'addressComponents'] });
        const sameNumber = normalizedValue(componentValue(place, 'street_number'))
          === normalizedValue(houseNumber);
        const sameStreet = normalizedValue(componentValue(place, 'route'))
          === normalizedValue(selectedStreet.route);
        const samePostalCode = !selectedStreet.postalCode
          || normalizedValue(componentValue(place, 'postal_code'))
            === normalizedValue(selectedStreet.postalCode);
        if (sameNumber && sameStreet && samePostalCode && hasCompleteAddress(place)) {
          if (version === selectionVersion) {
            acceptAddress(place);
          }
          return;
        }
      }
      if (version === selectionVersion) {
        setStatus(root.dataset.houseNumberErrorText);
        houseNumberInput.focus();
      }
    } catch {
      if (version === selectionVersion) {
        setStatus(root.dataset.fetchErrorText);
      }
    } finally {
      houseNumberInput.disabled = false;
      houseNumberCheck.disabled = false;
    }
  };

  houseNumberCheck?.addEventListener('click', checkHouseNumber);
  houseNumberInput?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      void checkHouseNumber();
    }
  });

  form?.addEventListener('submit', (event) => {
    if (event.submitter !== continueButton || !placeIdInput.value) {
      return;
    }
    continueButton.disabled = true;
    setStatus(root.dataset.calculatingText);
  });

  const apiKey = root.dataset.googleBrowserKey;
  if (!apiKey) {
    showUnavailable();
    return;
  }

  const loadGoogle = () => new Promise((resolve, reject) => {
    if (window.google?.maps?.importLibrary) {
      resolve();
      return;
    }
    const callbackName = '__showcaseGoogleMapsReady';
    const url = new URL('https://maps.googleapis.com/maps/api/js');
    url.search = new URLSearchParams({
      key: apiKey,
      v: 'quarterly',
      libraries: 'places',
      language: 'nl',
      region: 'BE',
      loading: 'async',
      auth_referrer_policy: 'origin',
      callback: callbackName,
    }).toString();
    const script = document.createElement('script');
    script.src = url.toString();
    script.async = true;
    script.referrerPolicy = 'strict-origin-when-cross-origin';
    window[callbackName] = () => {
      delete window[callbackName];
      resolve();
    };
    script.onerror = (error) => {
      delete window[callbackName];
      reject(error);
    };
    document.head.append(script);
  });

  const initialize = async () => {
    try {
      await loadGoogle();
      const { PlaceAutocompleteElement } = await window.google.maps.importLibrary('places');
      autocomplete = new PlaceAutocompleteElement();
      autocomplete.id = 'booking-address-widget';
      autocomplete.placeholder = root.dataset.readyText;
      autocomplete.setAttribute(
        'aria-describedby',
        mount.getAttribute('aria-describedby') || 'booking-location-status',
      );
      autocomplete.locationBias = {
        center: { lat: 50.8503, lng: 4.3517 },
        radius: 50000,
      };
      autocomplete.includedRegionCodes = ['be'];
      autocomplete.includedPrimaryTypes = ['route', 'street_address', 'premise', 'subpremise'];
      autocomplete.addEventListener('gmp-error', showUnavailable);
      autocomplete.addEventListener('input', () => {
        selectionVersion += 1;
        if (placeIdInput.value) {
          clearSelection({ keepDisplay: true });
          setStatus('');
        }
      });
      autocomplete.addEventListener('gmp-select', async ({ placePrediction }) => {
        const version = ++selectionVersion;
        placeIdInput.value = '';
        if (continueButton) {
          continueButton.disabled = true;
        }
        try {
          const place = placePrediction.toPlace();
          await place.fetchFields({ fields: ['id', 'formattedAddress', 'addressComponents'] });
          if (
            version !== selectionVersion
            || !place.id
            || !place.formattedAddress
          ) {
            return;
          }
          if (hasCompleteAddress(place)) {
            acceptAddress(place);
            return;
          }
          const route = componentValue(place, 'route');
          const country = componentValue(place, 'country');
          if (!route || !country || !houseNumberStep || !houseNumberInput) {
            clearSelection({ keepDisplay: true });
            setStatus(root.dataset.fetchErrorText);
            return;
          }
          selectedStreet = {
            route,
            postalCode: componentValue(place, 'postal_code'),
            locality: componentValue(place, 'locality') || componentValue(place, 'postal_town'),
            country,
          };
          displayInput.value = '';
          const preview = streetPreview(place);
          renderSelectedAddress(preview.streetLine, preview.cityLine);
          selected.hidden = false;
          setAddressSearchVisible(false);
          houseNumberStep.hidden = false;
          setStatus(root.dataset.houseNumberText);
          houseNumberInput.focus();
        } catch {
          if (version !== selectionVersion) {
            return;
          }
          clearSelection({ keepDisplay: true });
          setStatus(root.dataset.fetchErrorText);
          if (fallback) {
            fallback.hidden = false;
          }
        }
      });
      mount.replaceChildren(autocomplete);
      if (!placeIdInput.value) {
        setAddressSearchVisible(true);
      }
      if (fallback) {
        fallback.hidden = true;
      }
      setStatus('');
    } catch {
      showUnavailable();
    }
  };

  void initialize();
})();
