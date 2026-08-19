import re
from dataclasses import replace
from datetime import date, datetime

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.showcase_site.diensten.models import Service
from apps.showcase_site.diensten.rendering import format_price

from . import integrations
from .constants import FOLLOW_UP_CONSENT_TEXT
from .drafts import (
    CONFIRMATION_SESSION_KEY,
    PENDING_NOTIFICATION_SESSION_KEY,
    SESSION_KEY,
    clear_booking_draft,
    confirmation_summary,
    get_booking_state,
    get_submission_key,
    invalidate_after_address,
    invalidate_after_date,
    invalidate_after_discount,
    invalidate_after_services,
    invalidate_after_vehicle,
    restart_booking,
    rotate_submission_nonce,
    save_booking_state,
)
from .forms import (
    BookingCustomerForm,
    BookingDateTimeForm,
    BookingReviewForm,
    BookingServiceForm,
)
from .location import (
    LocationError,
    LocationRouteResult,
    ResolvedPlace,
    resolve_location_route,
)
from .services import (
    BookingDraft,
    BookingOutcome,
    DiscountedQuoteResult,
    calculate_combined_duration,
    calculate_discounted_quote,
    create_confirmed_appointment,
    get_automatic_appointment_discount,
)
from .models import Appointment
from .pricing import calculate_quote, format_euro, format_kilometres, quote_fingerprint
from .selectors import (
    get_available_starts,
    get_bookable_services,
    get_month_availability,
    has_future_availability_schedule,
)


SERVICES_STEP = 'services'
VEHICLE_DATE_STEP = 'vehicle_date'
TIME_STEP = 'time'
CUSTOMER_STEP = 'customer'
REVIEW_STEP = 'review'
STEPS = (SERVICES_STEP, VEHICLE_DATE_STEP, CUSTOMER_STEP, REVIEW_STEP)
STEP_LABELS = {
    SERVICES_STEP: _('Diensten en voertuig'),
    VEHICLE_DATE_STEP: _('Datum en tijdstip'),
    CUSTOMER_STEP: _('Uw gegevens'),
    REVIEW_STEP: _('Controleren'),
}
BACK_STEPS = {
    VEHICLE_DATE_STEP: SERVICES_STEP,
    CUSTOMER_STEP: VEHICLE_DATE_STEP,
    REVIEW_STEP: CUSTOMER_STEP,
}


def _private_response(response):
    response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    response['Cache-Control'] = 'no-store'
    response['Referrer-Policy'] = 'same-origin'
    return response


def _booking_redirect():
    return _private_response(redirect('showcase_site:booking'))


def _availability_error(message, *, status=400):
    return _private_response(JsonResponse({'error': str(message)}, status=status))


def booking_availability(request):
    if request.method != 'GET':
        return _private_response(HttpResponseNotAllowed(['GET']))

    month_value = request.GET.get('month', '')
    if not re.fullmatch(r'\d{4}-\d{2}', month_value):
        return _availability_error(_('Kies een geldige maand.'))
    try:
        month_start = date.fromisoformat(f'{month_value}-01')
    except ValueError:
        return _availability_error(_('Kies een geldige maand.'))

    at = timezone.now()
    current_month = timezone.localdate(at).replace(day=1)
    if month_start < current_month:
        return _availability_error(_('Kies de huidige maand of een toekomstige maand.'))

    state = request.session.get(SESSION_KEY)
    if not isinstance(state, dict) or not isinstance(state.get('data'), dict):
        return _availability_error(_('Kies eerst uw diensten.'))
    selection = calculate_combined_duration(state['data'].get('service_ids', ()))
    if not selection.is_valid:
        return _availability_error(_('Kies eerst opnieuw uw diensten.'))

    availability = get_month_availability(
        month_start.year,
        month_start.month,
        selection.duration_minutes,
        at=at,
    )
    times_by_date = {
        date_value: [
            {
                'value': start.isoformat(),
                'label': timezone.localtime(start).strftime('%H:%M'),
            }
            for start in starts
        ]
        for date_value, starts in availability.starts_by_date.items()
    }
    response = JsonResponse(
        {
            'month': month_value,
            'today': timezone.localdate(at).isoformat(),
            'available_dates': list(availability.available_dates),
            'times_by_date': times_by_date,
            'can_navigate_previous': month_start > current_month,
            'can_navigate_next': month_start.year < 9999,
            'has_future_schedule': has_future_availability_schedule(at=at),
        }
    )
    return _private_response(response)


def _set_notice(state, message):
    state['notice'] = str(message)


def _reset_date_time_selection(data):
    data.pop('date', None)
    invalidate_after_date(data)


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _parse_datetime(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if timezone.is_aware(parsed) else None


def _normalize_state(state, *, at):
    data = state['data']
    current_step = state.get('current_step', SERVICES_STEP)
    if current_step == TIME_STEP:
        current_step = VEHICLE_DATE_STEP
        state['current_step'] = current_step
    if current_step not in STEPS:
        current_step = SERVICES_STEP
    if current_step == SERVICES_STEP:
        state['current_step'] = current_step
        return None

    selection = calculate_combined_duration(data.get('service_ids', ()))
    if not selection.is_valid:
        data.pop('service_ids', None)
        data.pop('duration_minutes', None)
        invalidate_after_services(data)
        state['current_step'] = SERVICES_STEP
        _set_notice(state, _('Uw dienstenkeuze is gewijzigd. Kies de diensten opnieuw.'))
        return None
    if data.get('duration_minutes') != selection.duration_minutes:
        data['duration_minutes'] = selection.duration_minutes
        invalidate_after_services(data)
        state['current_step'] = VEHICLE_DATE_STEP
        _set_notice(
            state,
            _('De duur van uw diensten is gewijzigd. Kies uw datum en tijdstip opnieuw.'),
        )
        return selection

    if current_step == VEHICLE_DATE_STEP:
        return selection
    if data.get('vehicle_type') not in AppointmentVehicleValues:
        data.pop('vehicle_type', None)
        invalidate_after_date(data)
        state['current_step'] = SERVICES_STEP
        return selection
    selected_date = _parse_date(data.get('date'))
    if selected_date is None or selected_date < timezone.localdate(at):
        data.pop('date', None)
        invalidate_after_date(data)
        state['current_step'] = VEHICLE_DATE_STEP
        _set_notice(state, _('Kies een nieuwe beschikbare datum.'))
        return selection
    starts_at = _parse_datetime(data.get('starts_at'))
    if starts_at is None:
        data.pop('starts_at', None)
        state['current_step'] = VEHICLE_DATE_STEP
        return selection
    if starts_at not in get_available_starts(selected_date, selection.duration_minutes, at=at):
        data.pop('starts_at', None)
        data.pop('quote_fingerprint', None)
        state['current_step'] = VEHICLE_DATE_STEP
        _set_notice(state, _('Het gekozen tijdstip is niet meer beschikbaar. Kies een ander tijdstip.'))
    return selection


AppointmentVehicleValues = set(Appointment.VehicleType.values)


def _form_for_step(step, data, selection, *, post_data=None, at=None):
    bound = (post_data,) if post_data is not None else ()
    if step == SERVICES_STEP:
        return BookingServiceForm(
            *bound,
            initial={
                'services': data.get('service_ids', ()),
                'vehicle_type': data.get('vehicle_type'),
                'vehicle_make_model': data.get('vehicle_make_model', ''),
            },
        )
    if step == VEHICLE_DATE_STEP:
        return BookingDateTimeForm(
            *bound,
            duration_minutes=selection.duration_minutes,
            at=at,
            initial={
                'date': _parse_date(data.get('date')),
                'starts_at': data.get('starts_at'),
            },
        )
    if step == CUSTOMER_STEP:
        resolved_place = ResolvedPlace.from_session(data.get('location'))
        initial = {key: data.get(key, '') for key in CUSTOMER_FIELDS}
        if resolved_place is not None:
            initial.update({
                'google_place_id': resolved_place.place_id,
                'google_place_display': resolved_place.normalized_address,
            })
        return BookingCustomerForm(
            *bound,
            initial=initial,
        )
    return BookingReviewForm(
        *bound,
        initial={
            'discount_code': data.get('discount_code_input', ''),
            'follow_up_opted_in': data.get('follow_up_opted_in', False),
            'photo_consent': data.get('photo_consent', False),
        },
    )


CUSTOMER_FIELDS = (
    'customer_name',
    'customer_email',
    'customer_phone',
    'customer_notes',
)


def _location_error_message(error):
    if error is LocationError.INVALID_SELECTION:
        return _('Kies het adres opnieuw uit de suggesties van Google.')
    if error is LocationError.INCOMPLETE_ADDRESS:
        return _('Kies een volledig straatadres met huisnummer uit de suggesties van Google.')
    if error is LocationError.RATE_LIMITED:
        return _(
            'Er zijn tijdelijk te veel adres- of routeaanvragen. Probeer later opnieuw of neem contact met ons op.'
        )
    if error is LocationError.NO_ROUTE:
        return _(
            'We konden geen autoroute naar dit adres berekenen. Kies een ander adres of neem contact met ons op.'
        )
    if error is LocationError.TIMEOUT:
        return _(
            'De adresdienst reageerde niet op tijd. Probeer opnieuw of neem contact met ons op.'
        )
    if error is LocationError.NOT_CONFIGURED:
        return _(
            'Online adresvalidatie is tijdelijk niet beschikbaar. Neem contact met ons op om een afspraak te maken.'
        )
    return _(
        'Het adres of de route kon niet worden gecontroleerd. Probeer opnieuw of neem contact met ons op.'
    )


def _discount_error_message(error):
    if error == 'invalid_discount_code':
        return _('Gebruik alleen hoofdletters en cijfers in uw kortingscode.')
    return _(
        'Deze kortingscode is niet beschikbaar. Controleer de code of ga verder zonder korting.'
    )


def _review_context(data, selection, *, at):
    starts_at = _parse_datetime(data.get('starts_at'))
    vehicle_labels = dict(Appointment.VehicleType.choices)
    context = {
        'selected_services': selection.services if selection else (),
        'vehicle_label': vehicle_labels.get(data.get('vehicle_type'), ''),
        'vehicle_make_model': data.get('vehicle_make_model', ''),
        'duration_minutes': selection.duration_minutes if selection else 0,
        'selected_date': _parse_date(data.get('date')),
        'selected_time': timezone.localtime(starts_at).strftime('%H:%M') if starts_at else '',
        'customer_address': data.get('customer_address', ''),
        'quote': None,
        'quote_error': '',
        'discount_error': '',
        'discount_source': '',
        'discount_label': '',
        'follow_up_consent_text': FOLLOW_UP_CONSENT_TEXT,
    }
    if not selection or data.get('vehicle_type') not in AppointmentVehicleValues:
        return context

    entered_code = data.get('discount_code_input', '') or None
    quote_result = calculate_discounted_quote(
        selection.services,
        data['vehicle_type'],
        data.get('route'),
        entered_code=entered_code,
        at=at,
        calculated_at=at,
    )
    if not quote_result.is_valid:
        data.pop('quote_fingerprint', None)
        context['quote_error'] = quote_result.error
        context['discount_error'] = quote_result.error
        if quote_result.error not in {'invalid_discount_code', 'discount_code_unavailable'}:
            return context
        fallback = calculate_quote(
            selection.services,
            data['vehicle_type'],
            data.get('route'),
            None,
            calculated_at=at,
        )
        if not fallback.is_valid:
            return context
        data['discount_result'] = None
        quote_result = DiscountedQuoteResult(quote=fallback.quote)

    quote = quote_result.quote
    data['quote_fingerprint'] = quote_fingerprint(quote)
    data['discount_result'] = (
        {
            'amount': str(quote.discount_amount),
            'code': quote.discount_code,
        }
        if quote.discount_code or quote.discount_amount
        else None
    )
    context['discount_source'] = quote_result.selection.source
    context['discount_label'] = quote_result.selection.announcement_title
    context['quote'] = {
        'lines': [
            {
                'service_name': line.service_name,
                'duration_minutes': line.duration_minutes,
                'unit_price': format_euro(line.unit_price),
                'line_total': format_euro(line.line_total),
            }
            for line in quote.lines
        ],
        'distance': format_kilometres(quote.round_trip_distance_km),
        'travel_fee': format_euro(quote.travel_fee),
        'discount': format_euro(quote.discount_amount),
        'discount_code': quote.discount_code,
        'service_subtotal': format_euro(quote.service_subtotal),
        'estimated_total': format_euro(quote.estimated_total),
        'disclaimer': _(
            'De uiteindelijke prijs kan afhangen van de grootte en staat van de wagen. '
            'De weergegeven prijs is een schatting en kan worden aangepast nadat het voertuig is beoordeeld.'
        ),
    }
    return context


def _store_validated_quote_inputs(data, quote, *, route_result=None):
    """Keep only session-safe values needed to render the validated quote."""

    if isinstance(route_result, LocationRouteResult):
        data['route'] = route_result.to_session()
    elif 'route' not in data:
        data['route'] = {'one_way_distance_metres': quote.one_way_distance_metres}
    data['discount_result'] = (
        {
            'amount': str(quote.discount_amount),
            'code': quote.discount_code,
        }
        if quote.discount_code or quote.discount_amount
        else None
    )


def _render_booking(request, state, form, selection, *, status=200):
    step = state['current_step']
    notice = state.pop('notice', '')
    review_context = _review_context(state['data'], selection, at=timezone.now())
    save_booking_state(request, state)
    services = list(form.fields['services'].queryset) if step == SERVICES_STEP else []
    service_groups = [
        {
            'label': label,
            'category': category,
            'services': [
                {
                    'service': service,
                    'minimum_price': format_price(service.minimum_price),
                }
                for service in services
                if service.category == category
            ],
        }
        for category, label in Service.Category.choices
    ]
    if form.is_bound:
        selected_service_values = set(form.data.getlist('services'))
        selected_vehicle_type = form.data.get('vehicle_type', '')
    else:
        selected_service_values = {str(value) for value in form.initial.get('services', ())}
        selected_vehicle_type = form.initial.get('vehicle_type', '')
    selected_premium_service = any(
        service.category == Service.Category.PREMIUM
        and str(service.pk) in selected_service_values
        for service in services
    )
    calendar_selected_date = ''
    current_month = timezone.localdate().replace(day=1)
    calendar_initial_month = current_month.strftime('%Y-%m')
    if step == VEHICLE_DATE_STEP:
        raw_date = form['date'].value()
        if isinstance(raw_date, date):
            calendar_selected_date = raw_date.isoformat()
        elif _parse_date(raw_date) is not None:
            calendar_selected_date = raw_date
        if calendar_selected_date:
            selected_month = date.fromisoformat(calendar_selected_date).replace(day=1)
            calendar_initial_month = max(current_month, selected_month).strftime('%Y-%m')
        if form['date'].errors:
            form.fields['date'].widget.attrs.update(
                {
                    'aria-invalid': 'true',
                    'aria-describedby': f'{form["date"].auto_id}_error',
                }
            )
        if form['starts_at'].errors:
            form.fields['starts_at'].widget.attrs.update(
                {
                    'aria-invalid': 'true',
                    'aria-describedby': f'{form["starts_at"].auto_id}_error',
                }
            )
    response = render(
        request,
        'showcase_site/appointments/booking.html',
        {
            'form': form,
            'current_step': step,
            'steps': [
                {
                    'key': key,
                    'label': STEP_LABELS[key],
                    'number': index,
                    'is_current': key == step,
                }
                for index, key in enumerate(STEPS, start=1)
            ]
            + [
                {
                    'key': 'confirmation',
                    'label': _('Bevestiging'),
                    'number': 5,
                    'is_current': False,
                }
            ],
            'notice': notice,
            'service_groups': service_groups,
            'selected_service_values': selected_service_values,
            'selected_vehicle_type': selected_vehicle_type,
            'selected_premium_service': selected_premium_service,
            'calendar_initial_month': calendar_initial_month,
            'calendar_selected_date': calendar_selected_date,
            'has_back': step in BACK_STEPS,
            'google_maps_browser_key': (
                settings.SHOWCASE_GOOGLE_MAPS_BROWSER_KEY if step == CUSTOMER_STEP else ''
            ),
            **review_context,
        },
        status=status,
    )
    return _private_response(response)


def _build_booking_draft(data):
    return BookingDraft(
        service_ids=tuple(data['service_ids']),
        vehicle_type=data['vehicle_type'],
        vehicle_make_model=data.get('vehicle_make_model', ''),
        starts_at=_parse_datetime(data['starts_at']),
        customer_name=data['customer_name'],
        customer_email=data['customer_email'],
        customer_phone=data['customer_phone'],
        customer_address=data['customer_address'],
        customer_notes=data.get('customer_notes', ''),
        location_place_id=data.get('location_place_id', ''),
        terms_accepted=True,
        route_result=data.get('route'),
        discount_result=data.get('discount_result'),
        quote_fingerprint=data.get('quote_fingerprint'),
        discount_code=data.get('discount_code_input', ''),
        follow_up_opted_in=bool(data.get('follow_up_opted_in', False)),
        photo_consent=bool(data.get('photo_consent', False)),
    )


def _pending_notification_response(request):
    reference = request.session.get(PENDING_NOTIFICATION_SESSION_KEY)
    if not reference:
        return None
    appointment = Appointment.objects.filter(public_reference=reference).first()
    if appointment is None:
        request.session.pop(PENDING_NOTIFICATION_SESSION_KEY, None)
        return None
    retry_failed = False
    if request.method == 'POST' and request.POST.get('action') == 'retry_notification':
        notification = integrations.accept_owner_notification(appointment)
        if notification.accepted:
            request.session[CONFIRMATION_SESSION_KEY] = confirmation_summary(appointment)
            request.session.pop(PENDING_NOTIFICATION_SESSION_KEY, None)
            return _private_response(redirect('showcase_site:booking_confirmation'))
        retry_failed = True
    response = render(
        request,
        'showcase_site/appointments/notification_retry.html',
        {'retry_failed': retry_failed},
        status=503 if retry_failed else 200,
    )
    return _private_response(response)


def booking_start(request):
    if request.method != 'GET':
        return _private_response(HttpResponseNotAllowed(['GET']))
    restart_booking(request)
    return _booking_redirect()


def booking(request):
    if request.method not in {'GET', 'POST'}:
        return _private_response(HttpResponseNotAllowed(['GET', 'POST']))
    pending_response = _pending_notification_response(request)
    if pending_response is not None:
        return pending_response
    at = timezone.now()
    state = get_booking_state(request)
    selection = _normalize_state(state, at=at)
    save_booking_state(request, state)
    step = state['current_step']

    if request.method == 'POST' and request.POST.get('step') != step:
        _set_notice(state, _('Deze stap is intussen gewijzigd. Ga verder vanaf de huidige stap.'))
        save_booking_state(request, state)
        return _booking_redirect()

    if request.method == 'POST' and request.POST.get('action') == 'restart':
        state = restart_booking(request)
        return _booking_redirect()

    if step == SERVICES_STEP and not get_bookable_services_exist():
        form = BookingServiceForm()
        return _render_booking(request, state, form, selection)

    if request.method == 'POST' and request.POST.get('action') == 'back':
        previous_step = BACK_STEPS.get(step, SERVICES_STEP)
        if previous_step == VEHICLE_DATE_STEP:
            _reset_date_time_selection(state['data'])
        state['current_step'] = previous_step
        save_booking_state(request, state)
        return _booking_redirect()

    form = _form_for_step(
        step,
        state['data'],
        selection,
        post_data=request.POST if request.method == 'POST' else None,
        at=at,
    )
    if step == REVIEW_STEP and request.method == 'POST' and request.POST.get('action') == 'apply_discount':
        apply_data = request.POST.copy()
        apply_data['terms_accepted'] = 'on'
        form = _form_for_step(step, state['data'], selection, post_data=apply_data, at=at)
    if request.method != 'POST' or not form.is_valid():
        return _render_booking(request, state, form, selection)

    data = state['data']
    if step == SERVICES_STEP:
        service_ids = [service.pk for service in form.cleaned_data['services']]
        vehicle_type = form.cleaned_data['vehicle_type']
        if service_ids != data.get('service_ids'):
            invalidate_after_services(data)
        if vehicle_type != data.get('vehicle_type'):
            invalidate_after_vehicle(data)
        selection = calculate_combined_duration(service_ids)
        data['service_ids'] = service_ids
        data['duration_minutes'] = selection.duration_minutes
        data['vehicle_type'] = vehicle_type
        data['vehicle_make_model'] = form.cleaned_data['vehicle_make_model']
        _reset_date_time_selection(data)
        state['current_step'] = VEHICLE_DATE_STEP
    elif step == VEHICLE_DATE_STEP:
        selected_date = form.cleaned_data['date'].isoformat()
        if selected_date != data.get('date'):
            invalidate_after_date(data)
        data['date'] = selected_date
        selected_start = form.cleaned_data['starts_at']
        if selected_start is None:
            save_booking_state(request, state)
            return _render_booking(request, state, form, selection)
        data['starts_at'] = selected_start.isoformat()
        state['current_step'] = CUSTOMER_STEP
    elif step == CUSTOMER_STEP:
        submitted_place_id = form.cleaned_data['google_place_id']
        current_place = ResolvedPlace.from_session(data.get('location'))
        if current_place is None or current_place.place_id != submitted_place_id:
            invalidate_after_address(data)
        for field_name in CUSTOMER_FIELDS:
            data[field_name] = form.cleaned_data[field_name]
        save_booking_state(request, state)
        resolution = resolve_location_route(request, submitted_place_id, at=at)
        if not resolution.is_valid:
            retained_place = ResolvedPlace.from_session(data.get('location'))
            if retained_place is None or retained_place.place_id != submitted_place_id:
                form.data = form.data.copy()
                form.data['google_place_id'] = ''
            form.add_error('google_place_id', _location_error_message(resolution.error))
            return _render_booking(request, state, form, selection)
        data['customer_address'] = resolution.route_result.normalized_address
        data['location_place_id'] = submitted_place_id
        state['current_step'] = REVIEW_STEP
    elif step == REVIEW_STEP and request.POST.get('action') == 'apply_discount':
        data['discount_code_input'] = form.cleaned_data['discount_code']
        data['follow_up_opted_in'] = form.cleaned_data['follow_up_opted_in']
        data['photo_consent'] = form.cleaned_data['photo_consent']
        data.pop('discount_result', None)
        data.pop('quote_fingerprint', None)
        save_booking_state(request, state)
        return _booking_redirect()
    else:
        submitted_discount_code = form.cleaned_data['discount_code']
        discount_changed = submitted_discount_code != data.get('discount_code_input', '')
        displayed_quote_fingerprint = data.get('quote_fingerprint')
        if discount_changed:
            invalidate_after_discount(data)
        data['discount_code_input'] = submitted_discount_code
        data['terms_accepted'] = True
        data['follow_up_opted_in'] = form.cleaned_data['follow_up_opted_in']
        data['photo_consent'] = form.cleaned_data['photo_consent']
        entered_discount = get_automatic_appointment_discount(
            timezone.localdate(at), submitted_discount_code or None, at=at
        )
        if not entered_discount.is_valid:
            data.pop('discount_result', None)
            data.pop('quote_fingerprint', None)
            form.add_error('discount_code', _discount_error_message(entered_discount.error))
            save_booking_state(request, state)
            return _render_booking(request, state, form, selection)
        draft = _build_booking_draft(data)
        previous_route = LocationRouteResult.from_session(data.get('route'))
        location_resolution = resolve_location_route(
            request,
            draft.location_place_id,
            at=at,
        )
        if not location_resolution.is_valid:
            data.pop('quote_fingerprint', None)
            form.add_error(None, _location_error_message(location_resolution.error))
            return _render_booking(request, state, form, selection)
        refreshed_route = location_resolution.route_result
        location_changed = (
            refreshed_route.normalized_address != draft.customer_address
            or previous_route is None
            or refreshed_route.one_way_distance_metres
            != previous_route.one_way_distance_metres
        )
        data['customer_address'] = refreshed_route.normalized_address
        data['route'] = refreshed_route.to_session()
        draft = replace(
            draft,
            customer_address=refreshed_route.normalized_address,
            route_result=refreshed_route,
        )
        if location_changed:
            data.pop('quote_fingerprint', None)
            _set_notice(
                state,
                _('De route en prijsraming zijn bijgewerkt. Controleer het nieuwe totaal en bevestig opnieuw.'),
            )
            save_booking_state(request, state)
            return _booking_redirect()
        preparation = integrations.prepare_final_submission(draft)
        if not preparation.is_ready:
            form.add_error(
                None,
                _(
                    'Online boeken is nog niet beschikbaar. Neem voorlopig contact met ons op om een afspraak te maken.'
                ),
            )
            return _render_booking(request, state, form, selection)
        draft = replace(
            draft,
            route_result=preparation.location_result,
            discount_result=preparation.discount_result,
        )
        refreshed_quote = calculate_quote(
            selection.services,
            draft.vehicle_type,
            draft.route_result,
            draft.discount_result,
            calculated_at=at,
        )
        if refreshed_quote.is_valid:
            refreshed_fingerprint = quote_fingerprint(refreshed_quote.quote)
            if discount_changed or refreshed_fingerprint != displayed_quote_fingerprint:
                _store_validated_quote_inputs(
                    data,
                    refreshed_quote.quote,
                    route_result=preparation.location_result,
                )
                data.pop('quote_fingerprint', None)
                _set_notice(
                    state,
                    _('De prijsraming is bijgewerkt. Controleer het nieuwe totaal en bevestig opnieuw.'),
                )
                save_booking_state(request, state)
                return _booking_redirect()
        submission_key = get_submission_key(state)
        if submission_key is None:
            _set_notice(state, _('Uw boekingssessie is verlopen. Controleer uw gegevens opnieuw.'))
            rotate_submission_nonce(state)
            save_booking_state(request, state)
            return _booking_redirect()
        try:
            result = create_confirmed_appointment(draft, submission_key, at=at)
        except DatabaseError:
            form.add_error(None, _('De afspraak kon niet worden opgeslagen. Probeer opnieuw.'))
            return _render_booking(request, state, form, selection, status=503)
        if result.outcome is BookingOutcome.RATE_LIMITED:
            form.add_error(
                None,
                _(
                    'Er zijn tijdelijk te veel boekingsaanvragen. '
                    'Probeer later opnieuw of neem contact met ons op.'
                ),
            )
            return _render_booking(request, state, form, selection, status=429)
        if result.outcome is BookingOutcome.SLOT_UNAVAILABLE:
            invalidate_after_date(data)
            state['current_step'] = VEHICLE_DATE_STEP
            _set_notice(state, _('Het gekozen tijdstip is net ingenomen. Kies een ander tijdstip.'))
            save_booking_state(request, state)
            return _booking_redirect()
        if result.outcome is BookingOutcome.INVALID:
            if result.error in {
                'missing_route_result',
                'invalid_route_result',
                'invalid_route_distance',
                'invalid_discount_result',
                'negative_discount_amount',
                'discount_exceeds_total',
                'invalid_discount_code',
                'discount_code_unavailable',
                'quote_stale',
            }:
                if refreshed_quote.is_valid:
                    _store_validated_quote_inputs(
                        data,
                        refreshed_quote.quote,
                        route_result=preparation.location_result,
                    )
                data.pop('quote_fingerprint', None)
                form.add_error(
                    'discount_code' if result.error in {
                        'invalid_discount_code', 'discount_code_unavailable'
                    } else None,
                    _discount_error_message(result.error)
                    if result.error in {'invalid_discount_code', 'discount_code_unavailable'}
                    else _(
                        'De route of korting kon niet opnieuw worden gevalideerd. '
                        'Controleer uw gegevens opnieuw of neem contact met ons op.'
                    ),
                )
                return _render_booking(request, state, form, selection)
            data.pop('service_ids', None)
            data.pop('duration_minutes', None)
            invalidate_after_services(data)
            state['current_step'] = SERVICES_STEP
            _set_notice(state, _('Uw boekingskeuzes zijn gewijzigd. Begin opnieuw met uw diensten.'))
            save_booking_state(request, state)
            return _booking_redirect()
        notification = integrations.accept_owner_notification(result.appointment)
        if not notification.accepted:
            request.session[PENDING_NOTIFICATION_SESSION_KEY] = str(
                result.appointment.public_reference
            )
            clear_booking_draft(request)
            return _booking_redirect()
        request.session[CONFIRMATION_SESSION_KEY] = confirmation_summary(result.appointment)
        clear_booking_draft(request)
        return _private_response(redirect('showcase_site:booking_confirmation'))

    save_booking_state(request, state)
    return _booking_redirect()


def get_bookable_services_exist():
    return get_bookable_services().exists()


def booking_confirmation(request):
    if request.method != 'GET':
        return _private_response(HttpResponseNotAllowed(['GET']))
    summary = request.session.pop(CONFIRMATION_SESSION_KEY, None)
    if not isinstance(summary, dict):
        return _private_response(redirect(reverse('showcase_site:booking')))
    response = render(
        request,
        'showcase_site/appointments/confirmation.html',
        {'confirmation': summary},
    )
    return _private_response(response)
