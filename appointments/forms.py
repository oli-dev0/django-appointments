from datetime import datetime, timedelta

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.showcase_site.diensten.models import Service

from .constants import (
    FOLLOW_UP_CONSENT_TEXT,
    MAX_ONE_OFF_COPY_DAYS,
    PHOTO_CONSENT_TEXT,
    OneOffCopyMode,
)
from .models import Appointment, OneOffAvailabilityWindow, WeeklyAvailabilityWindow
from .location import MAX_ADDRESS_LENGTH, MAX_PLACE_ID_LENGTH, is_valid_place_id
from .selectors import get_available_starts, get_bookable_services, localize_wall_time


class BookingServiceForm(forms.Form):
    vehicle_type = forms.ChoiceField(
        label=_('Voertuigtype'),
        choices=Appointment.VehicleType.choices,
        widget=forms.RadioSelect,
        error_messages={'required': _('Kies een voertuigtype.')},
    )
    vehicle_make_model = forms.CharField(
        label=_('Merk en model'),
        max_length=50,
        strip=True,
        widget=forms.TextInput(attrs={
            'placeholder': _('Voer het merk en model van uw auto in.'),
            'maxlength': 50,
        }),
        error_messages={'required': _('Vul het merk en model van uw auto in.')},
    )
    services = forms.ModelMultipleChoiceField(
        label=_('Diensten'),
        queryset=Service.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        error_messages={'required': _('Kies minstens één dienst.')},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['services'].queryset = get_bookable_services()

    def clean_services(self):
        services = self.cleaned_data['services']
        if services and not services.filter(category=Service.Category.PREMIUM).exists():
            raise forms.ValidationError(
                _('Kies minstens één premium behandeling voordat u extra behandelingen kiest.')
            )
        return services


class BookingDateTimeForm(forms.Form):
    date = forms.DateField(
        label=_('Datum'),
        widget=forms.DateInput(attrs={'type': 'date'}),
        error_messages={
            'required': _('Kies een datum.'),
            'invalid': _('Vul een geldige datum in.'),
        },
    )
    starts_at = forms.ChoiceField(
        label=_('Tijdstip'),
        choices=(),
        required=False,
        widget=forms.RadioSelect,
        error_messages={'required': _('Kies een beschikbaar tijdstip.')},
    )

    def __init__(self, *args, duration_minutes, at=None, **kwargs):
        self.duration_minutes = duration_minutes
        self.at = at or timezone.now()
        super().__init__(*args, **kwargs)
        if self.is_bound and self.data.get('calendar_enhanced') == '1':
            self.fields['starts_at'].required = True
        self.fields['date'].widget.attrs['min'] = timezone.localdate(self.at).isoformat()
        selected_date = self.initial.get('date')
        if self.is_bound:
            selected_date = self.data.get('date')
            try:
                selected_date = datetime.strptime(selected_date, '%Y-%m-%d').date()
            except (TypeError, ValueError):
                selected_date = None
        if selected_date is not None:
            available_starts = get_available_starts(
                selected_date,
                self.duration_minutes,
                at=self.at,
            )
            self.fields['starts_at'].choices = [
                (start.isoformat(), timezone.localtime(start).strftime('%H:%M'))
                for start in available_starts
            ]

    def clean_date(self):
        selected_date = self.cleaned_data['date']
        if selected_date < timezone.localdate(self.at):
            raise forms.ValidationError(_('Kies vandaag of een toekomstige datum.'))
        if not get_available_starts(selected_date, self.duration_minutes, at=self.at):
            raise forms.ValidationError(
                _('Er zijn op deze datum geen beschikbare tijdstippen voor uw gekozen diensten.')
            )
        return selected_date

    def clean_starts_at(self):
        submitted = self.cleaned_data['starts_at']
        if not submitted:
            return None
        try:
            parsed = datetime.fromisoformat(submitted)
        except ValueError as error:
            raise forms.ValidationError(_('Kies een geldig beschikbaar tijdstip.')) from error
        available_starts = {
            value for value, _label in self.fields['starts_at'].choices
        }
        if submitted not in available_starts:
            raise forms.ValidationError(_('Dit tijdstip is niet meer beschikbaar.'))
        return parsed


# Kept as an import-compatible alias for callers that used the old form name.
BookingVehicleDateForm = BookingDateTimeForm


class BookingTimeForm(forms.Form):
    starts_at = forms.ChoiceField(
        label=_('Tijdstip'),
        choices=(),
        widget=forms.RadioSelect,
        error_messages={'required': _('Kies een beschikbaar tijdstip.')},
    )

    def __init__(self, *args, selected_date, duration_minutes, at=None, exclude_appointment_id=None, **kwargs):
        self.available_starts = get_available_starts(
            selected_date,
            duration_minutes,
            at=at,
            exclude_appointment_id=exclude_appointment_id,
        )
        super().__init__(*args, **kwargs)
        self.fields['starts_at'].choices = [
            (start.isoformat(), timezone.localtime(start).strftime('%H:%M'))
            for start in self.available_starts
        ]

    def clean_starts_at(self):
        submitted = self.cleaned_data['starts_at']
        try:
            parsed = datetime.fromisoformat(submitted)
        except ValueError as error:
            raise forms.ValidationError(_('Kies een geldig beschikbaar tijdstip.')) from error
        if parsed not in self.available_starts:
            raise forms.ValidationError(_('Dit tijdstip is niet meer beschikbaar.'))
        return parsed


class BookingCustomerForm(forms.Form):
    customer_name = forms.CharField(
        label=_('Naam'),
        max_length=120,
        widget=forms.TextInput(attrs={'autocomplete': 'name'}),
    )
    customer_email = forms.EmailField(
        label=_('E-mailadres'),
        widget=forms.EmailInput(attrs={'autocomplete': 'email'}),
    )
    customer_phone = forms.CharField(
        label=_('Telefoonnummer'),
        max_length=40,
        widget=forms.TextInput(attrs={'autocomplete': 'tel', 'inputmode': 'tel'}),
    )
    google_place_id = forms.CharField(
        label=_('Adres'),
        max_length=MAX_PLACE_ID_LENGTH,
        widget=forms.HiddenInput,
        error_messages={'required': _('Kies een adres uit de suggesties van Google.')},
    )
    google_place_display = forms.CharField(
        label=_('Geselecteerd adres'),
        max_length=MAX_ADDRESS_LENGTH,
        widget=forms.HiddenInput,
        error_messages={'required': _('Kies een adres uit de suggesties van Google.')},
    )
    customer_notes = forms.CharField(
        label=_('Opmerkingen of extra informatie'),
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={'rows': 5}),
    )

    def clean_google_place_id(self):
        place_id = self.cleaned_data['google_place_id'].strip()
        if not is_valid_place_id(place_id):
            raise forms.ValidationError(_('Kies het adres opnieuw uit de suggesties van Google.'))
        return place_id

    def clean_google_place_display(self):
        return self.cleaned_data['google_place_display'].strip()


class BookingReviewForm(forms.Form):
    discount_code = forms.CharField(
        label=_('Kortingscode'),
        max_length=64,
        required=False,
        widget=forms.TextInput(attrs={'autocomplete': 'off', 'spellcheck': 'false'}),
    )
    terms_accepted = forms.BooleanField(
        label=_('Ik heb de Algemene Voorwaarden gelezen en ga ermee akkoord.'),
        error_messages={'required': _('U moet de Algemene Voorwaarden aanvaarden.')},
    )
    follow_up_opted_in = forms.BooleanField(
        label=FOLLOW_UP_CONSENT_TEXT,
        required=False,
    )
    photo_consent = forms.BooleanField(
        label=_(
            'om foto’s van mijn wagen te maken en te gebruiken '
            'voor voor-en-nafoto’s op de website en sociale media. Persoonlijke gegevens, '
            'zoals de nummerplaat, worden niet zichtbaar weergegeven.'
        ),
        required=False,
    )

    def clean_discount_code(self):
        return self.cleaned_data['discount_code'].strip().upper()


class AppointmentPhotoConsentAdminForm(forms.ModelForm):
    photo_consent_text = forms.CharField(
        label=_('Exacte tekst van de fototoestemming'),
        required=False,
        widget=forms.Textarea(attrs={'rows': 4}),
        help_text=_(
            'Controleer en pas deze tekst aan zodat ze exact overeenkomt met wat aan de '
            'klant werd meegedeeld. Verplicht wanneer u toestemming vastlegt.'
        ),
    )
    photo_consent_change_note = forms.CharField(
        label=_('Notitie bij wijziging fototoestemming'),
        required=False,
        widget=forms.Textarea(attrs={'rows': 3}),
        help_text=_(
            'Verplicht wanneer u de toestemming wijzigt. Noteer hoe de klant de '
            'toestemming gaf of introk, bijvoorbeeld per e-mail of telefonisch.'
        ),
    )

    class Meta:
        model = Appointment
        fields = ('photo_consent',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial_photo_consent = bool(
            self.instance.pk and self.instance.photo_consent
        )
        self.fields['photo_consent_text'].initial = (
            self.instance.photo_consent_snapshot
            if self.initial_photo_consent and self.instance.photo_consent_snapshot
            else str(PHOTO_CONSENT_TEXT)
        )
        self.photo_consent_transition_at = None

    def clean(self):
        cleaned_data = super().clean()
        photo_consent = cleaned_data.get('photo_consent')
        consent_text = cleaned_data.get('photo_consent_text', '').strip()
        note = cleaned_data.get('photo_consent_change_note', '').strip()
        cleaned_data['photo_consent_text'] = consent_text
        cleaned_data['photo_consent_change_note'] = note
        changed = photo_consent is not None and photo_consent != self.initial_photo_consent
        if changed and not note:
            self.add_error(
                'photo_consent_change_note',
                _('Noteer hoe de klant deze toestemming gaf of introk.'),
            )
        if changed and photo_consent and not consent_text:
            self.add_error(
                'photo_consent_text',
                _('Bewaar de exacte tekst waarmee de klant instemde.'),
            )
            cleaned_data['photo_consent'] = self.initial_photo_consent
            return cleaned_data
        if not changed and note:
            self.add_error(
                'photo_consent_change_note',
                _('Wijzig ook de checkbox om deze notitie vast te leggen.'),
            )
            return cleaned_data
        if not changed:
            return cleaned_data

        self.photo_consent_transition_at = timezone.now()
        if photo_consent:
            self.instance.photo_consent_snapshot = consent_text
            self.instance.photo_consented_at = self.photo_consent_transition_at
            self.instance.photo_consent_withdrawn_at = None
            self.instance.photo_consent_source = (
                Appointment.PhotoConsentSource.OWNER_RECORDED
            )
        else:
            self.instance.photo_consent_withdrawn_at = self.photo_consent_transition_at
        return cleaned_data


class WeeklyAvailabilityAdminForm(forms.ModelForm):
    class Meta:
        model = WeeklyAvailabilityWindow
        fields = '__all__'

    def clean(self):
        cleaned_data = super().clean()
        weekday = cleaned_data.get('weekday')
        starts_at = cleaned_data.get('starts_at')
        ends_at = cleaned_data.get('ends_at')
        is_active = cleaned_data.get('is_active')
        if weekday is None or not starts_at or not ends_at or not is_active or starts_at >= ends_at:
            return cleaned_data
        overlap = WeeklyAvailabilityWindow.objects.filter(
            weekday=weekday,
            is_active=True,
            starts_at__lt=ends_at,
            ends_at__gt=starts_at,
        ).exclude(pk=self.instance.pk)
        if overlap.exists():
            self.add_error(
                'starts_at',
                _('Deze actieve periode overlapt met een andere periode op dezelfde weekdag.'),
            )
        return cleaned_data


class OneOffAvailabilityAdminForm(forms.ModelForm):
    class Meta:
        model = OneOffAvailabilityWindow
        fields = '__all__'


class OneOffAvailabilityCopyForm(forms.Form):
    start_date = forms.DateField(
        label=_('Startdatum'),
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
    )
    end_date = forms.DateField(
        label=_('Einddatum'),
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
    )
    conflict_mode = forms.ChoiceField(
        label=_('Bestaande eenmalige beschikbaarheid'),
        choices=(
            (
                OneOffCopyMode.ADD,
                _('Toevoegen naast bestaande beschikbaarheid'),
            ),
            (
                OneOffCopyMode.REPLACE,
                _('Bestaande eenmalige beschikbaarheid op deze datums vervangen'),
            ),
        ),
        widget=forms.RadioSelect,
        help_text=_(
            'Bij vervangen worden alle andere eenmalige beschikbaarheidsperiodes '
            'op de doeldatums verwijderd.'
        ),
    )

    def __init__(self, *args, source_date, today=None, **kwargs):
        self.source_date = source_date
        self.today = today or timezone.localdate()
        super().__init__(*args, **kwargs)
        minimum = self.today.isoformat()
        self.fields['start_date'].widget.attrs['min'] = minimum
        self.fields['end_date'].widget.attrs['min'] = minimum
        initial_date = max(self.today, source_date + timedelta(days=1))
        self.fields['start_date'].initial = initial_date
        self.fields['end_date'].initial = initial_date

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        if not start_date or not end_date:
            return cleaned_data
        if start_date < self.today:
            self.add_error('start_date', _('Kies vandaag of een toekomstige datum.'))
        if end_date < self.today:
            self.add_error('end_date', _('Kies vandaag of een toekomstige datum.'))
        if end_date < start_date:
            self.add_error('end_date', _('De einddatum moet op of na de startdatum liggen.'))
            return cleaned_data
        range_days = (end_date - start_date).days + 1
        if range_days > MAX_ONE_OFF_COPY_DAYS:
            self.add_error(
                'end_date',
                _('Kies een periode van maximaal %(days)s dagen.')
                % {'days': MAX_ONE_OFF_COPY_DAYS},
            )
        if start_date == end_date == self.source_date:
            self.add_error(
                'end_date',
                _('Kies minstens één andere datum dan de brondatum.'),
            )
        return cleaned_data


class AppointmentRescheduleForm(forms.Form):
    date = forms.DateField(label=_('Nieuwe datum'), widget=forms.DateInput(attrs={'type': 'date'}))
    time = forms.TimeField(label=_('Nieuwe starttijd'), widget=forms.TimeInput(attrs={'type': 'time'}))

    def __init__(self, *args, appointment, at=None, **kwargs):
        self.appointment = appointment
        self.at = at or timezone.now()
        super().__init__(*args, **kwargs)
        local_start = timezone.localtime(appointment.starts_at)
        self.fields['date'].initial = local_start.date()
        self.fields['date'].widget.attrs['min'] = timezone.localdate(self.at).isoformat()
        self.fields['time'].initial = local_start.time().replace(tzinfo=None)

    def clean(self):
        cleaned_data = super().clean()
        selected_date = cleaned_data.get('date')
        selected_time = cleaned_data.get('time')
        if not selected_date or not selected_time:
            return cleaned_data
        if selected_date < timezone.localdate(self.at):
            self.add_error('date', _('Kies vandaag of een toekomstige datum.'))
            return cleaned_data
        starts_at = localize_wall_time(selected_date, selected_time)
        if starts_at is None:
            self.add_error('time', _('Dit lokale tijdstip bestaat niet of is dubbelzinnig.'))
            return cleaned_data
        available = get_available_starts(
            selected_date,
            self.appointment.combined_duration_minutes,
            at=self.at,
            exclude_appointment_id=self.appointment.pk,
        )
        if starts_at != self.appointment.starts_at and starts_at not in available:
            self.add_error('time', _('Dit tijdstip is niet beschikbaar.'))
            return cleaned_data
        cleaned_data['starts_at'] = starts_at
        return cleaned_data
