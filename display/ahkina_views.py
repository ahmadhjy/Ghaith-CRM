"""Ahkina inbound events and CRM-owned actions on the Requests list."""

import json
from secrets import compare_digest

from django import forms
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from display.constants import EHKINA_PHONE_PATTERN, REQUEST_OUTCOME_REASONS
from display.forms import outcome_notes, outcome_reason_field
from display.lead_errors import LeadSyncError
from display.models import BlacklistedPhone, CrmUserProfile, EhkinaIgnoredConversation, Lead
from display.phone_utils import contact_phone_key
from display.request_review import requests_with_review_state
from display.services.ahkina import AhkinaError, SummaryPending, config, request_summary_refresh, timestamp
from display.services.lead_close_deal import apply_close_deal

CHANNELS = {'whatsapp': 'Whatsapp', 'facebook': 'Facebook', 'instagram': 'Instagram'}
ACTIVITY_FIELDS = {'incoming': 'last_customer_message_at', 'outgoing': 'last_agent_action_at'}
REQUEST_STAGES = [
    (value, label) for value, label in Lead.STATUS_CHOICES if value != 'finalized'
] + [('sold', 'Sold'), ('lost', 'Lost')]


class ConversationEvent(forms.Form):
    event_id = forms.CharField(max_length=128)
    conversation_id = forms.CharField(max_length=128)
    event = forms.ChoiceField(choices=[('conversation.started', ''), ('message.created', '')])
    occurred_at = forms.CharField(max_length=64)
    direction = forms.ChoiceField(choices=[(key, key) for key in ACTIVITY_FIELDS], required=False)
    actor = forms.ChoiceField(choices=[('agent', ''), ('automation', '')], required=False)
    customer_name = forms.CharField(max_length=100, required=False)
    customer_phone = forms.RegexField(EHKINA_PHONE_PATTERN, required=False)
    country_code = forms.RegexField(r'\A\+[1-9][0-9]{0,2}\Z', required=False)
    assigned_agent_id = forms.CharField(max_length=128, required=False)
    channel = forms.ChoiceField(choices=[(key, key) for key in CHANNELS])
    whatsapp_line = forms.RegexField(EHKINA_PHONE_PATTERN, required=False)
    destination = forms.CharField(max_length=200, required=False)

    def clean(self):
        data = super().clean()
        if data.get('occurred_at'):
            try:
                data['occurred_at'] = timestamp(data['occurred_at'])
                if data['occurred_at'] > timezone.now() + timezone.timedelta(minutes=5):
                    self.add_error('occurred_at', 'Timestamp is in the future.')
            except ValueError as exc:
                self.add_error('occurred_at', str(exc))
        if data.get('event') == 'message.created':
            if not data.get('direction'):
                self.add_error('direction', 'Required for a message event.')
            if data.get('direction') == 'outgoing' and not data.get('actor'):
                self.add_error('actor', 'Required for an outgoing message.')
        if data.get('channel') == 'whatsapp' and not data.get('whatsapp_line'):
            self.add_error('whatsapp_line', 'Required for WhatsApp.')
        if data.get('country_code') and not (data.get('customer_phone') or '').startswith(data['country_code']):
            self.add_error('country_code', 'Must match the customer phone prefix.')
        return data


def apply_conversation_event(data, *, pilot_profile=None):
    pilot = pilot_profile is not None
    whatsapp = data['channel'] == 'whatsapp'
    line = data['whatsapp_line']
    conversation_id = data['conversation_id']
    linked_requests = Lead.objects.select_for_update().filter(ahkina_conversation_id=conversation_id)
    lead = linked_requests.first()
    if lead is None:
        # A concurrent branch may have moved the ID while this query waited on the old row.
        lead = linked_requests.first()
    created = lead is None
    if lead and lead.is_ehkina_pilot != pilot:
        raise ValueError('Conversation belongs to a different integration scope.')
    if lead and pilot and (
        lead.assigned_to_id != pilot_profile.user_id or lead.whatsapp_received_on != line
    ):
        raise ValueError('Conversation is outside the configured pilot account and line.')
    if lead and whatsapp and lead.whatsapp_received_on and lead.whatsapp_received_on != line:
        raise ValueError('This conversation is already linked to a different WhatsApp line.')
    if created:
        if EhkinaIgnoredConversation.objects.filter(conversation_id=conversation_id).exists():
            return None, False
        phone = data['customer_phone']
        if phone:
            blocked_phone = BlacklistedPhone.objects.filter(phone_key=contact_phone_key('', phone)).first()
            if blocked_phone:
                EhkinaIgnoredConversation.objects.get_or_create(
                    conversation_id=conversation_id, defaults={'blocked_phone': blocked_phone},
                )
                return None, False

        profile = pilot_profile
        if not pilot:
            eligible = CrmUserProfile.objects.filter(
                ehkina_pilot=False,
                receives_lead_assignments=True, user__is_active=True, department__is_active=True,
            )
            if whatsapp:
                profile = eligible.filter(user__ehkina_whatsapp_lines__number=line).first()
                if profile is None:
                    raise ValueError('Map this WhatsApp line to an active CRM user and department first.')
            else:
                if data['assigned_agent_id']:
                    profile = eligible.filter(ahkina_agent_id=data['assigned_agent_id']).first()
                if profile is None:
                    raise ValueError('Map the assigned agent to an active CRM user and department first.')
        if whatsapp and not data['customer_phone']:
            raise ValueError('A WhatsApp customer phone is required to create the lead.')
        country_code = data['country_code'] or ('+961' if phone.startswith('+961') else '')
        lead = Lead.objects.create(
            ahkina_conversation_id=conversation_id,
            is_ehkina_pilot=pilot,
            takeover=False,
            name=data['customer_name'] or data['customer_phone'] or 'Social inquiry',
            country_code=country_code, phone=phone, channel=CHANNELS[data['channel']],
            whatsapp_received_on=line, destination=data['destination'],
            assigned_to_id=profile.user_id, department_id=profile.department_id,
        )
    if lead.previous_ehkina_request_id and data['occurred_at'] < lead.created_at:
        return lead, created
    if data['event'] == 'message.created' and data['actor'] != 'automation':
        field = ACTIVITY_FIELDS[data['direction']]
        previous = getattr(lead, field)
        if previous is None or previous < data['occurred_at']:
            Lead.objects.filter(pk=lead.pk).update(**{field: data['occurred_at']})
    return lead, created


@csrf_exempt
@require_POST
def ahkina_webhook(request):
    secret = config('WEBHOOK_TOKEN')
    pilot_secret = config('PILOT_WEBHOOK_TOKEN')
    if not secret and not pilot_secret:
        return JsonResponse({'error': 'Integration unavailable.'}, status=503)
    authorization = request.headers.get('Authorization', '').encode()
    pilot = bool(pilot_secret and compare_digest(authorization, f'Bearer {pilot_secret}'.encode()))
    if not pilot and not (secret and compare_digest(authorization, f'Bearer {secret}'.encode())):
        return JsonResponse({'error': 'Unauthorized.'}, status=401)
    body = request.body
    if len(body) > 65_536:
        return JsonResponse({'error': 'Payload too large.'}, status=413)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return JsonResponse({'error': 'Invalid JSON.'}, status=400)
    if not isinstance(payload, dict) or any(not isinstance(value, str) for value in payload.values()):
        return JsonResponse({'error': 'Expected a JSON object with string values.'}, status=400)
    event = ConversationEvent(payload)
    if not event.is_valid():
        return JsonResponse({'errors': event.errors.get_json_data()}, status=422)
    pilot_profile = None
    if pilot:
        line = config('PILOT_WHATSAPP_LINE')
        if not line:
            return JsonResponse({'error': 'Pilot WhatsApp line not configured.'}, status=503)
        if event.cleaned_data['channel'] != 'whatsapp' or event.cleaned_data['whatsapp_line'] != line:
            return JsonResponse({'error': 'Use the configured pilot WhatsApp line.'}, status=422)
        username = config('PILOT_CRM_USERNAME')
        pilot_profile = CrmUserProfile.objects.select_related('department').filter(
            user__username=username, user__is_active=True, user__is_staff=False, user__is_superuser=False,
            ehkina_pilot=True, receives_lead_assignments=True, department__is_active=True,
        ).first() if username else None
        if pilot_profile is None:
            return JsonResponse({'error': 'Pilot CRM account not configured.'}, status=503)
    try:
        try:
            with transaction.atomic():
                lead, created = apply_conversation_event(event.cleaned_data, pilot_profile=pilot_profile)
        except IntegrityError:
            # A concurrent first delivery may already have created this conversation.
            if not Lead.objects.filter(ahkina_conversation_id=event.cleaned_data['conversation_id']).exists():
                raise
            with transaction.atomic():
                lead, created = apply_conversation_event(event.cleaned_data, pilot_profile=pilot_profile)
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=422)
    if lead is None:
        return JsonResponse({'lead_id': None, 'created': False, 'ignored': 'blacklisted_phone'})
    return JsonResponse({'lead_id': lead.pk, 'created': created}, status=201 if created else 200)


class InlineStatusForm(forms.Form):
    stage = forms.ChoiceField(choices=REQUEST_STAGES)
    selling_price = forms.DecimalField(max_digits=14, decimal_places=2, min_value=0, required=False)
    net = forms.DecimalField(max_digits=14, decimal_places=2, min_value=0, required=False)
    reasons = outcome_reason_field(REQUEST_OUTCOME_REASONS, 'Reasons')
    follow_up_date = forms.DateField(required=False, input_formats=['%Y-%m-%d'])


def requests_for_user(request):
    leads = Lead.objects.filter(assigned_to=request.user, is_archived=False)
    return leads.filter(is_ehkina_pilot=request.ehkina_pilot)


@login_required
@require_POST
def start_new_ehkina_request(request, pk):
    with transaction.atomic():
        source = get_object_or_404(
            Lead.objects.select_for_update(), pk=pk, assigned_to=request.user,
            is_ehkina_pilot=request.ehkina_pilot,
        )
        if not source.ahkina_conversation_id:
            if Lead.objects.filter(previous_ehkina_request=source).exists():
                messages.info(request, 'A new request was already created from this one.')
                return redirect('display_data')
            return JsonResponse({'error': 'This request has no linked Ehkina conversation.'}, status=422)

        Lead.objects.filter(pk=pk).update(ahkina_conversation_id=None, takeover=False)
        new_request = Lead.objects.create(
            previous_ehkina_request=source,
            ahkina_conversation_id=source.ahkina_conversation_id,
            name=source.name, phone=source.phone, country_code=source.country_code, email=source.email,
            channel=source.channel, whatsapp_received_on=source.whatsapp_received_on,
            assigned_to_id=source.assigned_to_id, department_id=source.department_id,
            is_ehkina_pilot=source.is_ehkina_pilot, returning_request_reviewed=True, takeover=False,
            status='onhold',
        )
    messages.success(request, f'Request #{new_request.pk} is now linked to this WhatsApp chat.')
    return redirect('display_data')


@login_required
@require_GET
def earlier_requests(request, pk):
    pending = requests_with_review_state(requests_for_user(request)).filter(needs_returning_review=True)
    lead = get_object_or_404(pending, pk=pk)
    matches = Lead.objects.filter(
        pk__lt=lead.pk, contact_phone_key=lead.contact_phone_key, is_ehkina_pilot=lead.is_ehkina_pilot,
    )
    if not request.user.is_staff or request.ehkina_pilot:
        matches = matches.filter(assigned_to=request.user)
    return render(request, 'request_history_rows.html', {'matches': matches.order_by('-pk')})


@login_required
@require_POST
def resolve_returning_request(request, pk):
    action = request.POST.get('decision')
    if action not in {'keep', 'duplicate'}:
        return JsonResponse({'error': 'Choose whether to keep or archive the request.'}, status=422)
    own_requests = requests_for_user(request)
    get_object_or_404(own_requests, pk=pk)
    pending = requests_with_review_state(own_requests).filter(pk=pk, needs_returning_review=True)
    pending.update(returning_request_reviewed=True, is_archived=action == 'duplicate')
    return redirect(reverse('display_data') + '?review=pending')


@login_required(login_url='/login/')
@require_POST
def request_status(request, pk):
    form = InlineStatusForm(request.POST)
    if not form.is_valid():
        return JsonResponse({
            'error': ' '.join(message for errors in form.errors.values() for message in errors),
        }, status=422)
    data = form.cleaned_data
    stage = data['stage']
    try:
        with transaction.atomic():
            lead = get_object_or_404(
                requests_for_user(request).select_for_update(), pk=pk,
            )
            if requests_with_review_state(requests_for_user(request)).filter(
                pk=pk, needs_returning_review=True,
            ).exists():
                return JsonResponse({'error': 'Review this returning request before changing its status.'}, status=422)
            if lead.request_stage != stage:
                if stage in REQUEST_OUTCOME_REASONS:
                    try:
                        data['why'] = outcome_notes(stage, data['reasons'])
                    except forms.ValidationError as exc:
                        return JsonResponse({'error': exc.messages[0]}, status=422)
                if stage in {'sold', 'lost', 'followup'}:
                    data['outcome'] = 'postponed' if stage == 'followup' else stage
                    apply_close_deal(lead, data)
                else:
                    lead.status = stage
                    lead.sold = lead.lost = False
                    if stage == 'done':
                        lead.finalization_notes = data['why']
                    lead.status_changed_at = timezone.now()
                    lead.save()
    except LeadSyncError as exc:
        return JsonResponse({'error': exc.message}, status=422)
    return JsonResponse({
        'stage': lead.request_stage,
        'warning': 'Status saved. The Ehkina summary could not be refreshed.' if (
            getattr(lead, '_ahkina_summary_ok', None) is False
        ) else '',
    })


@login_required(login_url='/login/')
@require_POST
def request_summary(request, pk):
    lead = get_object_or_404(requests_for_user(request), pk=pk)
    try:
        summary_status = request_summary_refresh(lead)
    except SummaryPending as pending:
        return JsonResponse({
            'status': 'pending', 'retry_after_seconds': pending.retry_after, 'message': str(pending),
        }, status=202, headers={'Retry-After': str(pending.retry_after)})
    except AhkinaError as exc:
        return JsonResponse({'error': str(exc)}, status=502)
    lead.refresh_from_db(fields=['chat_summary', 'chat_summary_generated_at'])
    generated_at = lead.chat_summary_generated_at
    return JsonResponse({
        'status': summary_status,
        'summary': lead.chat_summary,
        'generated_at': timezone.localtime(generated_at).strftime('%d %b %Y, %H:%M') if generated_at else None,
    })
