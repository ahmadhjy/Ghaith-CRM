from django import forms
from django.contrib.auth.models import User
from .constants import REQUEST_OUTCOME_REASONS
from .models import Lead, Attachment, DailyReport, Offer, Department, get_destination_choices
from .phone_utils import contact_phone_key


class BlacklistedPhoneForm(forms.Form):
    phone = forms.RegexField(
        r'\A(?:\+|00)[0-9 ()-]+\Z', label='Phone number', max_length=40,
        widget=forms.TextInput(attrs={'type': 'tel', 'placeholder': '+96170123456'}),
        error_messages={'invalid': 'Enter a phone number with its international country code.'},
    )

    def clean_phone(self):
        phone_key = contact_phone_key('', self.cleaned_data['phone'])
        if not phone_key:
            raise forms.ValidationError('Enter a valid international phone number.')
        return phone_key


class PerformanceDateForm(forms.Form):
    year = forms.IntegerField(required=False, min_value=1, max_value=9999)
    date_from = forms.DateField(required=False, label='From', widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(required=False, label='To', widget=forms.DateInput(attrs={'type': 'date'}))
    department = forms.ModelChoiceField(
        queryset=Department.objects.all(), required=False, empty_label='All departments',
    )
    agent = forms.ModelChoiceField(
        queryset=(
            User.objects.filter(current__isnull=False).exclude(crm_profile__ehkina_pilot=True)
            .distinct().order_by('username')
        ),
        required=False, empty_label='All agents',
    )

    def clean(self):
        data = super().clean()
        start, end = data.get('date_from'), data.get('date_to')
        if start and end and start > end:
            self.add_error('date_to', 'The end date must be on or after the start date.')
        return data


def outcome_reason_field(stages, label):
    reasons = dict.fromkeys(
        reason for stage in stages for reason in REQUEST_OUTCOME_REASONS[stage]
    )
    return forms.MultipleChoiceField(
        choices=[(reason, reason) for reason in reasons],
        label=label,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )


def outcome_notes(stage, reasons):
    choices = REQUEST_OUTCOME_REASONS[stage]
    if not reasons:
        raise forms.ValidationError('Select one or more reasons.')
    if any(reason not in choices for reason in reasons):
        raise forms.ValidationError('Select reasons from the list for this status.')
    return '\n'.join(reason for reason in choices if reason in reasons)


class LeadDestinationForm(forms.ModelForm):
    additional_destinations = forms.MultipleChoiceField(
        label='Additional destinations', required=False, widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = dict(get_destination_choices())
        for name in self.instance.requested_destinations:
            choices.setdefault(name, name)
        self.fields['destination'].label = 'Primary destination'
        self.fields['destination'].widget = forms.Select(attrs={'class': 'form-control'}, choices=choices.items())
        self.fields['additional_destinations'].choices = [(name, label) for name, label in choices.items() if name]

    def clean(self):
        data = super().clean()
        if 'destination' in data and 'additional_destinations' in data:
            primary = data['destination'] if self.add_prefix('destination') in self.data else self.instance.destination
            extras = data['additional_destinations']
            if (self.add_prefix('additional_destinations') not in self.data
                    and self.add_prefix('additional_destinations_present') not in self.data):
                extras = self.instance.additional_destinations
            if not primary and extras:
                primary, *extras = extras
            data['destination'] = primary
            data['additional_destinations'] = list(dict.fromkeys(name for name in extras if name != primary))
        return data


class RequestQuickEditForm(LeadDestinationForm):
    class Meta:
        model = Lead
        fields = (
            'name', 'country_code', 'phone', 'destination', 'additional_destinations',
            'assigned_to', 'request_notes',
        )
        widgets = {'request_notes': forms.Textarea(attrs={'rows': 3})}

    def clean_destination(self):
        destination = self.cleaned_data['destination']
        if destination and destination not in dict(self.fields['destination'].widget.choices):
            raise forms.ValidationError('Choose a destination from the list.')
        return destination

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        agents = self.fields['assigned_to'].queryset.filter(is_active=True)
        if self.instance.is_ehkina_pilot:
            agents = agents.filter(pk=self.instance.assigned_to_id)
        else:
            agents = agents.exclude(crm_profile__ehkina_pilot=True)
        self.fields['assigned_to'].queryset = agents.order_by('first_name', 'last_name', 'username')
        self.fields['assigned_to'].required = True
        self.fields['request_notes'].label = 'Notes'


class CreateLeadForm(LeadDestinationForm):
    class Meta:
        model = Lead
        fields = [
            'name', 'country_code', 'phone', 'email', 'channel',
            'whatsapp_received_on', 'department', 'chat_summary',
            'assigned_to', 'takeover', 'destination', 'additional_destinations', 'type_of_service',
        ]
        widgets = {
            'reason_of_travel': forms.Textarea(attrs={'class': 'form-control'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'country_code': forms.TextInput(attrs={'class': 'form-control'}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'channel': forms.Select(attrs={'class': 'form-control'}),
            'whatsapp_received_on': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '+96171111000'}),
            'department': forms.Select(attrs={'class': 'form-control'}),
            'chat_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'AI chat summary or initial notes'}),
            'assigned_to': forms.Select(attrs={'class': 'form-control'}),
            'takeover': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'type_of_service': forms.Select(attrs={'class': 'form-control'}),
            'offer_prepared': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'offer_details': forms.Textarea(attrs={'class': 'form-control', 'style': 'display:none;'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('sort_order', 'name')
        self.fields['department'].required = False


class QualificationForm(LeadDestinationForm):
    request_notes = forms.CharField(required=False, label='Notes', max_length=10000, widget=forms.Textarea(attrs={'rows': 3}))
    reasons = outcome_reason_field(('done',), 'Reasons for unqualifying')

    def clean(self):
        data = super().clean()
        if 'submit_unqualified' in self.data and 'reasons' in data:
            try:
                data['outcome_notes'] = outcome_notes('done', data['reasons'])
            except forms.ValidationError as exc:
                self.add_error('reasons', exc)
        return data

    class Meta:
        model = Lead
        fields = [
            'name', 'destination', 'additional_destinations', 'date_notes',
            'special_request', 'urgent', 'assignment_notes',
            'assigned_to', 'follow_up',
            'why_this_destination',
            'budget_range_from', 'budget_range_to', 'finalization_notes',
            'whatsapp_received_on', 'email', 'department', 'chat_summary',
        ]
        widgets = {
            'follow_up': forms.DateInput(attrs={'type': 'date'}),
            'offer_prepared': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'whatsapp_received_on': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'department': forms.Select(attrs={'class': 'form-control'}),
            'chat_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['assigned_to'].queryset = self.fields['assigned_to'].queryset.filter(
            is_active=True,
        ).exclude(crm_profile__ehkina_pilot=True)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('sort_order', 'name')
        self.fields['department'].required = False

    def save(self, commit=True):
        lead = super().save(commit=False)
        summary = (lead.chat_summary or "").strip()
        if summary:
            lead.reason_of_travel = summary
            lead.finalization_notes = summary
        elif (lead.finalization_notes or "").strip():
            lead.chat_summary = lead.finalization_notes.strip()
            lead.reason_of_travel = lead.chat_summary
        if commit:
            lead.save()
            self.save_m2m()
        return lead

class SendOfferForm(forms.ModelForm):
    class Meta:
        model = Lead
        fields = ['name', 'finalization_notes', 'assigned_to', 'offer_details']

class CloseDealForm(LeadDestinationForm):
    reasons = outcome_reason_field(('lost',), 'Reasons for losing the lead')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.request_stage == 'lost':
            saved_reasons = (self.instance.finalization_notes or '').splitlines()
            self.initial['reasons'] = [
                reason for reason in REQUEST_OUTCOME_REASONS['lost'] if reason in saved_reasons
            ]

    def clean(self):
        data = super().clean()
        if data.get('lost') and 'reasons' in data:
            if data['reasons'] or self.instance.request_stage != 'lost':
                try:
                    data['outcome_notes'] = outcome_notes('lost', data['reasons'])
                except forms.ValidationError as exc:
                    self.add_error('reasons', exc)
        return data

    class Meta:
        model = Lead
        fields = ['name', 'destination', 'additional_destinations', 'selling_price', 'net', 'profit', 'sold', 'lost',
                  'follow_up']
        widgets = {
            'follow_up': forms.DateInput(attrs={'type': 'date'}),
            'selling_price': forms.TextInput(attrs={'class': 'form-control'}),
            'net': forms.TextInput(attrs={'class': 'form-control'}),
            'profit': forms.TextInput(attrs={'class': 'form-control', 'readonly': 'readonly'}),
        }

class CreateLeadDetailsForm(LeadDestinationForm):
    class Meta:
        model = Lead
        fields = ['type_of_service', 'destination', 'additional_destinations', 'pax', 'duration',
                  'travel_date_from', 'travel_date_to',
                  'date_notes', 'special_request', 'urgent',
                  'assignment_notes', 'assigned_to']


class LeadForm(LeadDestinationForm):
    class Meta:
        model = Lead
        fields = '__all__'
        widgets = {
            'travel_date_from': forms.DateInput(attrs={'type': 'date'}),
            'travel_date_to': forms.DateInput(attrs={'type': 'date'}),
            'follow_up': forms.DateInput(attrs={'type': 'date'}),
            'whatsapp_received_on': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'department': forms.Select(attrs={'class': 'form-control'}),
            'chat_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'external_id': forms.TextInput(attrs={'class': 'form-control', 'readonly': 'readonly'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('sort_order', 'name')

    def save(self, commit=True):
        lead = super().save(commit=False)
        summary = (lead.chat_summary or "").strip()
        if summary:
            lead.reason_of_travel = summary
            lead.finalization_notes = summary
        elif (lead.finalization_notes or "").strip():
            lead.chat_summary = lead.finalization_notes.strip()
            lead.reason_of_travel = lead.chat_summary
        if commit:
            lead.save()
            self.save_m2m()
        return lead

class AttachmentForm(forms.ModelForm):
    class Meta:
        model = Attachment
        fields = ['attachment_name', 'file']

class SearchLeadsForm(forms.Form):
    query = forms.CharField(label="Search Leads")

class DailyReportForm(forms.ModelForm):
    class Meta:
        model = DailyReport
        fields = ['notes']

class OfferForm(forms.ModelForm):
    class Meta:
        model = Offer
        fields = ['title', 'description', 'inclusions', 'exclusions', 'itinerary', 'accommodation_options', 'flight_details', 'pricing_usd', 'sent', 'sold']
        widgets = {
            'inclusions': forms.Textarea(attrs={'rows': 4}),
            'exclusions': forms.Textarea(attrs={'rows': 4}),
            'itinerary': forms.Textarea(attrs={'rows': 8}),
            'accommodation_options': forms.Textarea(attrs={'rows': 4}),
            'flight_details': forms.Textarea(attrs={'rows': 4}),
            'pricing_usd': forms.Textarea(attrs={'rows': 4}),
        }
