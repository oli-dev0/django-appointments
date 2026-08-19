from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.showcase_site.admin_site import ShowcaseOwnerModelAdminMixin, showcase_admin_site

from .constants import OneOffCopyMode
from .forms import (
    AppointmentPhotoConsentAdminForm,
    AppointmentRescheduleForm,
    OneOffAvailabilityAdminForm,
    OneOffAvailabilityCopyForm,
    WeeklyAvailabilityAdminForm,
)
from .models import (
    Appointment,
    AppointmentDay,
    AppointmentService,
    OneOffAvailabilityWindow,
    UnavailabilityPeriod,
    WeeklyAvailabilityWindow,
)
from .services import (
    RescheduleOutcome,
    cancel_appointment,
    copy_one_off_availability,
    reschedule_appointment,
    withdraw_follow_up,
)


class WeeklyAvailabilityAdmin(ShowcaseOwnerModelAdminMixin, admin.ModelAdmin):
    admin_icon = 'admin-icon-clock'
    form = WeeklyAvailabilityAdminForm
    list_display = ('weekday', 'starts_at', 'ends_at', 'label', 'is_active')
    list_filter = ('weekday', 'is_active')
    ordering = ('weekday', 'starts_at', 'pk')


class OneOffAvailabilityAdmin(ShowcaseOwnerModelAdminMixin, admin.ModelAdmin):
    admin_icon = 'admin-icon-clock'
    form = OneOffAvailabilityAdminForm
    change_form_template = (
        'admin/showcase_site_appointments/oneoffavailabilitywindow/change_form.html'
    )
    list_display = ('date_with_weekday', 'starts_at', 'ends_at', 'label', 'is_active')
    list_filter = ('is_active',)
    date_hierarchy = 'date'
    ordering = ('date', 'starts_at', 'pk')

    @admin.display(description=_('Datum'), ordering='date')
    def date_with_weekday(self, obj):
        weekday = ('Ma', 'Di', 'Woe', 'Do', 'Vr', 'Za', 'Zo')[obj.date.weekday()]
        month = (
            'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
            'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
        )[obj.date.month - 1]
        return f'{weekday}, {obj.date.day} {month} {obj.date.year}'

    def get_urls(self):
        custom_urls = [
            path(
                '<path:object_id>/copy/',
                self.admin_site.admin_view(self.copy_view),
                name='showcase_site_appointments_oneoffavailabilitywindow_copy',
            ),
        ]
        return custom_urls + super().get_urls()

    def _window(self, request, object_id):
        window = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not (
            self.has_view_permission(request, window)
            and self.has_change_permission(request, window)
            and self.has_add_permission(request)
        ):
            raise PermissionDenied
        return window

    def copy_view(self, request, object_id):
        window = self._window(request, object_id)
        if request.method not in {'GET', 'POST'}:
            return HttpResponseNotAllowed(['GET', 'POST'])
        today = timezone.localdate()
        form = OneOffAvailabilityCopyForm(
            request.POST if request.method == 'POST' else None,
            source_date=window.date,
            today=today,
        )
        if request.method == 'POST' and form.is_valid():
            conflict_mode = form.cleaned_data['conflict_mode']
            if (
                conflict_mode == OneOffCopyMode.REPLACE
                and not self.has_delete_permission(request)
            ):
                form.add_error(
                    'conflict_mode',
                    _('Je hebt geen toestemming om bestaande periodes te vervangen.'),
                )
            else:
                result = copy_one_off_availability(
                    window,
                    form.cleaned_data['start_date'],
                    form.cleaned_data['end_date'],
                    conflict_mode,
                    today=today,
                )
                self.message_user(
                    request,
                    _(
                        'Kopiëren voltooid. Aangemaakt: %(created)s. '
                        'Vervangen: %(replaced)s. Overgeslagen: %(skipped)s.'
                    )
                    % {
                        'created': result.created,
                        'replaced': result.replaced,
                        'skipped': result.skipped,
                    },
                    messages.SUCCESS if result.created or result.replaced else messages.INFO,
                )
                return redirect(
                    f'{self.admin_site.name}:showcase_site_appointments_oneoffavailabilitywindow_change',
                    window.pk,
                )
        request.current_app = self.admin_site.name
        return render(
            request,
            'admin/showcase_site_appointments/oneoffavailabilitywindow/copy.html',
            {
                **self.admin_site.each_context(request),
                'title': _('Eenmalige beschikbaarheid kopiëren'),
                'opts': self.model._meta,
                'original': window,
                'source_window': window,
                'form': form,
                'change_url': reverse(
                    f'{self.admin_site.name}:showcase_site_appointments_oneoffavailabilitywindow_change',
                    args=(window.pk,),
                ),
                'changelist_url': reverse(
                    f'{self.admin_site.name}:showcase_site_appointments_oneoffavailabilitywindow_changelist'
                ),
            },
        )


class UnavailabilityAdmin(ShowcaseOwnerModelAdminMixin, admin.ModelAdmin):
    admin_icon = 'admin-icon-alert-triangle'
    list_display = ('label_or_reason', 'reason', 'starts_at', 'ends_at')
    list_filter = ('reason',)
    date_hierarchy = 'starts_at'
    ordering = ('starts_at', 'pk')

    @admin.display(description=_('Label'))
    def label_or_reason(self, obj):
        return obj.label or obj.get_reason_display()


class AppointmentServiceInline(ShowcaseOwnerModelAdminMixin, admin.TabularInline):
    model = AppointmentService
    fields = ('service_name', 'duration_minutes', 'unit_price', 'line_total', 'display_order')
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


class AppointmentAdmin(ShowcaseOwnerModelAdminMixin, admin.ModelAdmin):
    admin_icon = 'admin-icon-calendar'
    form = AppointmentPhotoConsentAdminForm
    change_form_template = 'admin/showcase_site_appointments/appointment/change_form.html'
    list_display = (
        'starts_at',
        'status',
        'customer_name',
        'vehicle_type',
        'vehicle_make_model',
        'estimated_total',
        'discount_code_snapshot',
        'discount_amount',
        'follow_up_opted_in',
        'photo_consent',
        'follow_up_due_at',
        'follow_up_sent_at',
        'follow_up_withdrawn_at',
        'public_reference',
    )
    list_filter = ('status', 'vehicle_type', 'photo_consent', 'starts_at')
    search_fields = ('customer_name', 'customer_email', 'customer_phone', 'public_reference')
    date_hierarchy = 'starts_at'
    ordering = ('-starts_at', '-pk')
    inlines = (AppointmentServiceInline,)
    fields = (
        'public_reference',
        'status',
        'vehicle_type',
        'vehicle_make_model',
        'starts_at',
        'ends_at',
        'combined_duration_minutes',
        'service_subtotal',
        'travel_distance_km',
        'route_distance_metres',
        'travel_fee',
        'discount_amount',
        'discount_code',
        'discount_code_snapshot',
        'discount_type_snapshot',
        'discount_value_snapshot',
        'estimated_total',
        'quote_calculated_at',
        'price_disclaimer_snapshot',
        'customer_name',
        'customer_email',
        'customer_phone',
        'customer_address',
        'customer_notes',
        'terms_accepted_at',
        'follow_up_opted_in',
        'follow_up_consent_snapshot',
        'follow_up_consented_at',
        'follow_up_withdrawn_at',
        'follow_up_due_at',
        'follow_up_sent_at',
        'photo_consent',
        'photo_consent_text',
        'photo_consent_change_note',
        'photo_consent_source',
        'photo_consent_snapshot',
        'photo_consented_at',
        'photo_consent_withdrawn_at',
        'photo_consent_change_log',
        'booking_notification_sent_at',
        'cancelled_at',
        'created_at',
        'updated_at',
    )
    readonly_fields = tuple(
        field
        for field in fields
        if field not in {
            'photo_consent',
            'photo_consent_text',
            'photo_consent_change_note',
        }
    )

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields

    def save_model(self, request, obj, form, change):
        transition_at = form.photo_consent_transition_at
        if transition_at is not None:
            action = (
                _('toestemming vastgelegd')
                if obj.photo_consent
                else _('toestemming ingetrokken')
            )
            actor = request.user.get_username() or str(request.user.pk)
            note = form.cleaned_data['photo_consent_change_note']
            entry = _('%(date)s — %(action)s door %(actor)s: %(note)s') % {
                'date': timezone.localtime(transition_at).strftime('%d/%m/%Y %H:%M'),
                'action': action,
                'actor': actor,
                'note': note,
            }
            if obj.photo_consent:
                entry = _(
                    '%(entry)s Bron: door de eigenaar vastgelegd. Toestemmingstekst: %(snapshot)s'
                ) % {
                    'entry': entry,
                    'snapshot': obj.photo_consent_snapshot,
                }
            obj.photo_consent_change_log = '\n'.join(
                item for item in (obj.photo_consent_change_log.strip(), entry) if item
            )
        super().save_model(request, obj, form, change)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('day').prefetch_related(
            'service_snapshots'
        )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        custom_urls = [
            path(
                '<path:object_id>/cancel/',
                self.admin_site.admin_view(self.cancel_view),
                name='showcase_site_appointments_appointment_cancel',
            ),
            path(
                '<path:object_id>/reschedule/',
                self.admin_site.admin_view(self.reschedule_view),
                name='showcase_site_appointments_appointment_reschedule',
            ),
            path(
                '<path:object_id>/withdraw-follow-up/',
                self.admin_site.admin_view(self.withdraw_follow_up_view),
                name='showcase_site_appointments_appointment_withdraw_follow_up',
            ),
        ]
        return custom_urls + super().get_urls()

    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        extra_context = {
            **(extra_context or {}),
            'show_save': True,
            'show_save_and_continue': False,
            'show_save_and_add_another': False,
            'show_delete': False,
        }
        return super().changeform_view(request, object_id, form_url, extra_context)

    def _appointment(self, request, object_id):
        appointment = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.has_change_permission(request, appointment):
            raise PermissionDenied
        return appointment

    def _action_context(self, request, appointment, title, **extra):
        request.current_app = self.admin_site.name
        return {
            **self.admin_site.each_context(request),
            'title': title,
            'opts': self.model._meta,
            'original': appointment,
            'appointment': appointment,
            'change_url': reverse(
                f'{self.admin_site.name}:showcase_site_appointments_appointment_change',
                args=(appointment.pk,),
            ),
            **extra,
        }

    def cancel_view(self, request, object_id):
        appointment = self._appointment(request, object_id)
        if request.method not in {'GET', 'POST'}:
            return HttpResponseNotAllowed(['GET', 'POST'])
        if request.method == 'POST':
            _appointment, changed = cancel_appointment(appointment)
            if changed:
                self.message_user(request, _('De afspraak is geannuleerd.'), messages.SUCCESS)
            else:
                self.message_user(request, _('De afspraak was al geannuleerd.'), messages.INFO)
            return redirect(
                f'{self.admin_site.name}:showcase_site_appointments_appointment_change',
                appointment.pk,
            )
        return render(
            request,
            'admin/showcase_site_appointments/appointment/cancel_confirmation.html',
            self._action_context(request, appointment, _('Afspraak annuleren')),
        )

    def reschedule_view(self, request, object_id):
        appointment = self._appointment(request, object_id)
        if request.method not in {'GET', 'POST'}:
            return HttpResponseNotAllowed(['GET', 'POST'])
        form = AppointmentRescheduleForm(
            request.POST or None,
            appointment=appointment,
            at=timezone.now(),
        )
        if request.method == 'POST' and form.is_valid():
            result = reschedule_appointment(appointment, form.cleaned_data['starts_at'])
            if result.outcome in {RescheduleOutcome.UPDATED, RescheduleOutcome.UNCHANGED}:
                message = (
                    _('De afspraak is verplaatst.')
                    if result.outcome is RescheduleOutcome.UPDATED
                    else _('Het tijdstip is niet gewijzigd.')
                )
                self.message_user(request, message, messages.SUCCESS)
                return redirect(
                    f'{self.admin_site.name}:showcase_site_appointments_appointment_change',
                    appointment.pk,
                )
            if result.outcome is RescheduleOutcome.CANCELLED:
                form.add_error(None, _('Een geannuleerde afspraak kan niet worden verplaatst.'))
            else:
                form.add_error(None, _('Dit tijdstip is niet meer beschikbaar.'))
        return render(
            request,
            'admin/showcase_site_appointments/appointment/reschedule.html',
            self._action_context(
                request,
                appointment,
                _('Afspraak verplaatsen'),
                form=form,
            ),
        )

    def withdraw_follow_up_view(self, request, object_id):
        appointment = self._appointment(request, object_id)
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        _appointment, changed = withdraw_follow_up(appointment)
        self.message_user(
            request,
            _('De toestemming voor opvolgcontact is ingetrokken.')
            if changed
            else _('De toestemming voor opvolgcontact was al ingetrokken.'),
            messages.SUCCESS if changed else messages.INFO,
        )
        return redirect(
            f'{self.admin_site.name}:showcase_site_appointments_appointment_change',
            appointment.pk,
        )


class HiddenInternalAdmin(ShowcaseOwnerModelAdminMixin, admin.ModelAdmin):
    def has_module_permission(self, request):
        return False

    def has_view_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


showcase_admin_site.register(WeeklyAvailabilityWindow, WeeklyAvailabilityAdmin)
showcase_admin_site.register(OneOffAvailabilityWindow, OneOffAvailabilityAdmin)
showcase_admin_site.register(UnavailabilityPeriod, UnavailabilityAdmin)
showcase_admin_site.register(Appointment, AppointmentAdmin)
showcase_admin_site.register(AppointmentDay, HiddenInternalAdmin)
showcase_admin_site.register(AppointmentService, HiddenInternalAdmin)
