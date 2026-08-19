from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.showcase_site.diensten.models import Service


class WeeklyAvailabilityWindow(models.Model):
    class Weekday(models.IntegerChoices):
        MONDAY = 0, _('Maandag')
        TUESDAY = 1, _('Dinsdag')
        WEDNESDAY = 2, _('Woensdag')
        THURSDAY = 3, _('Donderdag')
        FRIDAY = 4, _('Vrijdag')
        SATURDAY = 5, _('Zaterdag')
        SUNDAY = 6, _('Zondag')

    weekday = models.PositiveSmallIntegerField(_('Weekdag'), choices=Weekday.choices)
    starts_at = models.TimeField(_('Starttijd'))
    ends_at = models.TimeField(_('Eindtijd'))
    label = models.CharField(_('Label'), max_length=120, blank=True)
    is_active = models.BooleanField(_('Actief'), default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('weekday', 'starts_at', 'pk')
        verbose_name = _('wekelijkse beschikbaarheid')
        verbose_name_plural = _('wekelijkse beschikbaarheid')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(weekday__gte=0, weekday__lte=6),
                name='showcase_weekly_weekday_valid',
            ),
            models.CheckConstraint(
                condition=models.Q(starts_at__lt=models.F('ends_at')),
                name='showcase_weekly_start_before_end',
            ),
        ]

    def __str__(self):
        return f'{self.get_weekday_display()} {self.starts_at:%H:%M}–{self.ends_at:%H:%M}'

    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.starts_at >= self.ends_at:
            raise ValidationError({'ends_at': _('De eindtijd moet na de starttijd liggen.')})


class OneOffAvailabilityWindow(models.Model):
    date = models.DateField(_('Datum'))
    starts_at = models.TimeField(_('Starttijd'))
    ends_at = models.TimeField(_('Eindtijd'))
    label = models.CharField(_('Label'), max_length=120, blank=True)
    is_active = models.BooleanField(_('Actief'), default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('date', 'starts_at', 'pk')
        verbose_name = _('eenmalige beschikbaarheid')
        verbose_name_plural = _('eenmalige beschikbaarheid')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(starts_at__lt=models.F('ends_at')),
                name='showcase_once_start_before_end',
            ),
        ]

    def __str__(self):
        return f'{self.date:%d/%m/%Y} {self.starts_at:%H:%M}–{self.ends_at:%H:%M}'

    def clean(self):
        super().clean()
        errors = {}
        if self.starts_at and self.ends_at and self.starts_at >= self.ends_at:
            errors['ends_at'] = _('De eindtijd moet na de starttijd liggen.')
        if self.date and self._state.adding and self.date < timezone.localdate():
            errors['date'] = _('Kies vandaag of een toekomstige datum.')
        if self.pk and self.date and self.starts_at and self.ends_at:
            previous = type(self).objects.filter(pk=self.pk).values(
                'date', 'starts_at', 'ends_at', 'is_active'
            ).first()
            if previous:
                schedule_changed = any(
                    previous[field] != getattr(self, field)
                    for field in ('date', 'starts_at', 'ends_at', 'is_active')
                )
                starts_at = timezone.make_aware(
                    datetime.combine(previous['date'], previous['starts_at'])
                )
                if schedule_changed and starts_at <= timezone.now():
                    errors['date'] = _(
                        'Een beschikbaarheidsperiode die al gestart is, kan niet meer worden gewijzigd.'
                    )
        if errors:
            raise ValidationError(errors)


class UnavailabilityPeriod(models.Model):
    class Reason(models.TextChoices):
        HOLIDAY = 'holiday', _('Feestdag')
        PUBLIC_HOLIDAY = 'public_holiday', _('Wettelijke feestdag')
        VACATION = 'vacation', _('Vakantie')
        OTHER = 'other', _('Andere sluiting')

    reason = models.CharField(_('Reden'), max_length=20, choices=Reason.choices)
    label = models.CharField(_('Label'), max_length=120, blank=True)
    starts_at = models.DateTimeField(_('Start'))
    ends_at = models.DateTimeField(_('Einde'))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('starts_at', 'pk')
        verbose_name = _('onbeschikbare periode')
        verbose_name_plural = _('onbeschikbare periodes')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(starts_at__lt=models.F('ends_at')),
                name='showcase_unavail_start_before_end',
            ),
        ]

    def __str__(self):
        return self.label or str(self.get_reason_display())

    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.starts_at >= self.ends_at:
            raise ValidationError({'ends_at': _('Het einde moet na de start liggen.')})


class AppointmentDay(models.Model):
    date = models.DateField(_('Datum'), unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('date',)
        verbose_name = _('afspraakdag')
        verbose_name_plural = _('afspraakdagen')

    def __str__(self):
        return f'{self.date:%d/%m/%Y}'


class LocationProviderQuota(models.Model):
    class Operation(models.TextChoices):
        PLACE_DETAILS = 'place_details', _('Place Details')
        ROUTES = 'routes', _('Routes')

    operation = models.CharField(max_length=20, choices=Operation.choices, unique=True)
    window_started_at = models.DateTimeField()
    request_count = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('interne locatielimiet')
        verbose_name_plural = _('interne locatielimieten')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(request_count__gte=0),
                name='showcase_location_quota_count_nonnegative',
            ),
        ]

    def __str__(self):
        return self.get_operation_display()


class AppointmentSubmissionQuota(models.Model):
    window_started_at = models.DateTimeField()
    request_count = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('interne boekingslimiet')
        verbose_name_plural = _('interne boekingslimieten')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(request_count__gte=0),
                name='showcase_booking_quota_count_nonnegative',
            ),
        ]

    def __str__(self):
        return _('Definitieve boekingsaanvragen')


class Appointment(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = 'confirmed', _('Bevestigd')
        CANCELLED = 'cancelled', _('Geannuleerd')

    class VehicleType(models.TextChoices):
        SMALL_CAR = 'small_car', _('Kleine wagen')
        FAMILY_BREAK = 'family_break', _('Gezinswagen / break')
        SUV_CADDY = 'suv_caddy', _('SUV / caddy')

    class PhotoConsentSource(models.TextChoices):
        BOOKING_FORM = 'booking_form', _('Online afsprakenformulier')
        OWNER_RECORDED = 'owner_recorded', _('Door de eigenaar vastgelegd')

    public_reference = models.UUIDField(_('Referentie'), default=uuid4, unique=True, editable=False)
    day = models.ForeignKey(
        AppointmentDay,
        on_delete=models.PROTECT,
        related_name='appointments',
        verbose_name=_('Afspraakdag'),
    )
    status = models.CharField(
        _('Status'), max_length=20, choices=Status.choices, default=Status.CONFIRMED
    )
    vehicle_type = models.CharField(_('Voertuigtype'), max_length=20, choices=VehicleType.choices)
    vehicle_make_model = models.CharField(_('Merk en model'), max_length=50, default='', blank=True)
    starts_at = models.DateTimeField(_('Start'))
    ends_at = models.DateTimeField(_('Einde'))
    combined_duration_minutes = models.PositiveIntegerField(
        _('Totale duur in minuten'), validators=[MinValueValidator(1)]
    )
    service_subtotal = models.DecimalField(
        _('Subtotaal diensten'),
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    travel_distance_km = models.DecimalField(
        _('Heen-en-terugafstand in km'),
        max_digits=10,
        decimal_places=3,
        default=Decimal('0.000'),
        validators=[MinValueValidator(Decimal('0.000'))],
    )
    route_distance_metres = models.PositiveIntegerField(
        _('Enkele routeafstand in meter'), default=0
    )
    travel_fee = models.DecimalField(
        _('Transportkost'),
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    discount_amount = models.DecimalField(
        _('Kortingsbedrag'),
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    estimated_total = models.DecimalField(
        _('Geschat totaal'),
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    discount_code = models.ForeignKey(
        'showcase_site_kortingscodes.DiscountCode',
        verbose_name=_('Kortingscode'),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='appointments',
    )
    discount_code_snapshot = models.CharField(
        _('Kortingscode snapshot'), max_length=64, null=True, blank=True
    )
    discount_type_snapshot = models.CharField(
        _('Kortingstype snapshot'), max_length=16, null=True, blank=True
    )
    discount_value_snapshot = models.DecimalField(
        _('Kortingswaarde snapshot'),
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )
    price_disclaimer_snapshot = models.TextField(
        _('Prijsdisclaimer snapshot'),
        default=(
            'De uiteindelijke prijs kan afhangen van de grootte en staat van de wagen. '
            'De weergegeven prijs is een schatting en kan worden aangepast nadat het voertuig is beoordeeld.'
        ),
    )
    follow_up_opted_in = models.BooleanField(_('Opvolgcontact gewenst'), default=False)
    follow_up_consent_snapshot = models.TextField(
        _('Toestemmingstekst snapshot'), null=True, blank=True
    )
    follow_up_consented_at = models.DateTimeField(
        _('Toestemming gegeven op'), null=True, blank=True
    )
    follow_up_withdrawn_at = models.DateTimeField(
        _('Toestemming ingetrokken op'), null=True, blank=True
    )
    follow_up_due_at = models.DateTimeField(_('Opvolgcontact gepland op'), null=True, blank=True)
    follow_up_sent_at = models.DateTimeField(_('Opvolgmelding verzonden op'), null=True, blank=True)
    photo_consent = models.BooleanField(
        _('Toestemming voor foto\'s op website en sociale media'),
        default=False,
    )
    photo_consent_snapshot = models.TextField(
        _('Tekst fototoestemming'),
        null=True,
        blank=True,
    )
    photo_consented_at = models.DateTimeField(
        _('Fototoestemming gegeven op'),
        null=True,
        blank=True,
    )
    photo_consent_withdrawn_at = models.DateTimeField(
        _('Fototoestemming ingetrokken op'),
        null=True,
        blank=True,
    )
    photo_consent_source = models.CharField(
        _('Bron fototoestemming'),
        max_length=20,
        choices=PhotoConsentSource.choices,
        blank=True,
    )
    photo_consent_change_log = models.TextField(
        _('Historiek wijzigingen fototoestemming'),
        blank=True,
    )
    booking_notification_sent_at = models.DateTimeField(
        _('Boekingsmelding verzonden op'), null=True, blank=True
    )
    quote_calculated_at = models.DateTimeField(_('Offerte berekend op'), null=True, blank=True)
    customer_name = models.CharField(_('Naam klant'), max_length=120)
    customer_email = models.EmailField(_('E-mailadres klant'))
    customer_phone = models.CharField(_('Telefoonnummer klant'), max_length=40)
    customer_address = models.CharField(_('Adres klant'), max_length=500)
    customer_notes = models.TextField(_('Opmerkingen klant'), max_length=2000, blank=True)
    terms_accepted_at = models.DateTimeField(_('Voorwaarden aanvaard op'))
    submission_key_hash = models.CharField(
        _('Hash inzendingssleutel'), max_length=64, unique=True, editable=False
    )
    cancelled_at = models.DateTimeField(_('Geannuleerd op'), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-starts_at', '-pk')
        verbose_name = _('afspraak')
        verbose_name_plural = _('afspraken')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(combined_duration_minutes__gt=0),
                name='showcase_appt_duration_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(service_subtotal__gte=0),
                name='showcase_appt_subtotal_nonnegative',
            ),
            models.CheckConstraint(
                condition=models.Q(travel_distance_km__gte=0),
                name='showcase_appt_distance_nonnegative',
            ),
            models.CheckConstraint(
                condition=models.Q(travel_fee__gte=0),
                name='showcase_appt_travel_fee_nonnegative',
            ),
            models.CheckConstraint(
                condition=models.Q(discount_amount__gte=0),
                name='showcase_appt_discount_nonnegative',
            ),
            models.CheckConstraint(
                condition=models.Q(estimated_total__gte=0),
                name='showcase_appt_total_nonnegative',
            ),
            models.CheckConstraint(
                condition=models.Q(discount_amount__lte=models.F('service_subtotal') + models.F('travel_fee')),
                name='showcase_appt_discount_not_above_gross',
            ),
            models.CheckConstraint(
                condition=models.Q(
                    estimated_total=models.F('service_subtotal')
                    + models.F('travel_fee')
                    - models.F('discount_amount')
                ),
                name='showcase_appt_total_matches_quote',
            ),
            models.CheckConstraint(
                condition=models.Q(starts_at__lt=models.F('ends_at')),
                name='showcase_appt_start_before_end',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status='confirmed', cancelled_at__isnull=True)
                    | models.Q(status='cancelled', cancelled_at__isnull=False)
                ),
                name='showcase_appt_cancel_state_valid',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(follow_up_opted_in=False, follow_up_due_at__isnull=True)
                    | models.Q(follow_up_opted_in=True, follow_up_due_at__isnull=False)
                ),
                name='showcase_appt_follow_up_due_state_valid',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(photo_consent=False)
                    | (
                        models.Q(photo_consent_snapshot__isnull=False)
                        & ~models.Q(photo_consent_snapshot='')
                        & models.Q(photo_consented_at__isnull=False)
                        & ~models.Q(photo_consent_source='')
                        & models.Q(photo_consent_withdrawn_at__isnull=True)
                    )
                ),
                name='showcase_appt_photo_consent_valid',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(photo_consent_withdrawn_at__isnull=True)
                    | (
                        models.Q(photo_consent_snapshot__isnull=False)
                        & ~models.Q(photo_consent_snapshot='')
                        & models.Q(photo_consented_at__isnull=False)
                        & ~models.Q(photo_consent_source='')
                    )
                ),
                name='showcase_appt_photo_withdrawal_valid',
            ),
        ]
        indexes = [
            models.Index(fields=('status', 'starts_at'), name='showcase_appt_status_start'),
            models.Index(fields=('day', 'status', 'starts_at'), name='showcase_appt_day_status_start'),
            models.Index(
                fields=(
                    'follow_up_opted_in',
                    'follow_up_withdrawn_at',
                    'follow_up_due_at',
                    'follow_up_sent_at',
                ),
                name='showcase_appt_follow_up_due',
            ),
        ]

    def __str__(self):
        starts_at = (
            timezone.localtime(self.starts_at)
            if timezone.is_aware(self.starts_at)
            else self.starts_at
        )
        return f'{starts_at:%d/%m/%Y %H:%M} — {self.public_reference}'

    def clean(self):
        super().clean()
        errors = {}
        if self.starts_at and self.ends_at and self.starts_at >= self.ends_at:
            errors['ends_at'] = _('Het einde moet na de start liggen.')
        if self.combined_duration_minutes is not None and self.combined_duration_minutes <= 0:
            errors['combined_duration_minutes'] = _('De totale duur moet positief zijn.')
        for field_name in (
            'service_subtotal',
            'travel_distance_km',
            'travel_fee',
            'discount_amount',
            'estimated_total',
        ):
            value = getattr(self, field_name, None)
            if value is not None and value < 0:
                errors[field_name] = _('Offertewaarden mogen niet negatief zijn.')
        if (
            self.service_subtotal is not None
            and self.travel_fee is not None
            and self.discount_amount is not None
            and self.discount_amount > self.service_subtotal + self.travel_fee
        ):
            errors['discount_amount'] = _('De korting mag niet hoger zijn dan het totaal.')
        if (
            self.service_subtotal is not None
            and self.travel_fee is not None
            and self.discount_amount is not None
            and self.estimated_total is not None
            and self.estimated_total
            != self.service_subtotal + self.travel_fee - self.discount_amount
        ):
            errors['estimated_total'] = _('Het geschatte totaal klopt niet met de offerte.')
        if self.status == self.Status.CONFIRMED and self.cancelled_at is not None:
            errors['cancelled_at'] = _('Een bevestigde afspraak kan geen annulatietijd hebben.')
        if self.status == self.Status.CANCELLED and self.cancelled_at is None:
            errors['cancelled_at'] = _('Een geannuleerde afspraak heeft een annulatietijd nodig.')
        if self.follow_up_opted_in and self.follow_up_due_at is None:
            errors['follow_up_due_at'] = _('Een afspraak met opvolgcontact heeft een geplande datum nodig.')
        if not self.follow_up_opted_in and self.follow_up_due_at is not None:
            errors['follow_up_due_at'] = _('Een afspraak zonder opvolgcontact kan geen geplande datum hebben.')
        if self.photo_consent:
            if not self.photo_consent_snapshot:
                errors['photo_consent_snapshot'] = _(
                    'Bewaar de tekst waarmee de klant instemde.'
                )
            if self.photo_consented_at is None:
                errors['photo_consented_at'] = _(
                    'Bewaar wanneer de klant toestemming gaf.'
                )
            if not self.photo_consent_source:
                errors['photo_consent_source'] = _(
                    'Bewaar via welk kanaal de toestemming werd vastgelegd.'
                )
            if self.photo_consent_withdrawn_at is not None:
                errors['photo_consent_withdrawn_at'] = _(
                    'Actieve toestemming kan geen intrekkingsdatum hebben.'
                )
        if self.photo_consent_withdrawn_at is not None:
            if not self.photo_consent_snapshot:
                errors['photo_consent_snapshot'] = _(
                    'Een intrekking vereist de oorspronkelijke toestemmingstekst.'
                )
            if self.photo_consented_at is None:
                errors['photo_consented_at'] = _(
                    'Een intrekking vereist de oorspronkelijke toestemmingsdatum.'
                )
            if not self.photo_consent_source:
                errors['photo_consent_source'] = _(
                    'Een intrekking vereist de oorspronkelijke toestemmingsbron.'
                )
        if self.day_id and self.starts_at:
            start_date = timezone.localtime(self.starts_at).date()
            if self.day.date != start_date:
                errors['day'] = _('De afspraakdag moet overeenkomen met de startdatum.')
        if errors:
            raise ValidationError(errors)


class AppointmentEmail(models.Model):
    class Kind(models.TextChoices):
        BOOKING = 'booking', _('Boekingsmelding')
        FOLLOW_UP = 'follow_up', _('Opvolgmelding')

    class Status(models.TextChoices):
        PENDING = 'pending', _('In behandeling')
        SENT = 'sent', _('Verzonden')
        QUEUED = 'queued', _('In wachtrij')
        FAILED = 'failed', _('Mislukt')

    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.CASCADE,
        related_name='email_records',
        verbose_name=_('Afspraak'),
    )
    kind = models.CharField(_('Type'), max_length=20, choices=Kind.choices)
    idempotency_key = models.CharField(_('Idempotentiesleutel'), max_length=100, unique=True)
    post_office_email = models.OneToOneField(
        'post_office.Email',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='showcase_appointment_email',
        verbose_name=_('Post Office e-mail'),
    )
    status = models.CharField(
        _('Verzendstatus'), max_length=20, choices=Status.choices, default=Status.PENDING
    )
    error_category = models.CharField(_('Foutcategorie'), max_length=80, blank=True)
    claimed_at = models.DateTimeField(_('Claim genomen op'), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(_('Verzonden op'), null=True, blank=True)
    failed_at = models.DateTimeField(_('Mislukt op'), null=True, blank=True)

    class Meta:
        ordering = ('-created_at', '-pk')
        verbose_name = _('afspraakmelding')
        verbose_name_plural = _('afspraakmeldingen')
        constraints = [
            models.UniqueConstraint(
                fields=('appointment', 'kind'), name='showcase_appointment_email_kind_unique'
            ),
        ]

    def __str__(self):
        return f'{self.appointment_id} — {self.get_kind_display()}'


class AppointmentService(models.Model):
    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.CASCADE,
        related_name='service_snapshots',
        verbose_name=_('Afspraak'),
    )
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name='appointment_snapshots',
        verbose_name=_('Dienst'),
    )
    service_name = models.CharField(_('Naam dienst'), max_length=120)
    duration_minutes = models.PositiveIntegerField(
        _('Duur in minuten'), validators=[MinValueValidator(1)]
    )
    unit_price = models.DecimalField(
        _('Eenheidsprijs'),
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    line_total = models.DecimalField(
        _('Regeltotaal'),
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    display_order = models.PositiveIntegerField(_('Volgorde'))

    class Meta:
        ordering = ('display_order', 'pk')
        verbose_name = _('dienst bij afspraak')
        verbose_name_plural = _('diensten bij afspraak')
        constraints = [
            models.UniqueConstraint(
                fields=('appointment', 'service'), name='showcase_appt_service_unique'
            ),
            models.CheckConstraint(
                condition=models.Q(duration_minutes__gt=0),
                name='showcase_appt_service_duration_pos',
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='showcase_appt_service_unit_price_nonnegative',
            ),
            models.CheckConstraint(
                condition=models.Q(line_total__gte=0),
                name='showcase_appt_service_line_total_nonnegative',
            ),
        ]

    def __str__(self):
        return self.service_name
