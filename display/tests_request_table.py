from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from catalog.models import Destination
from display.models import Department, Lead


class RequestTableTests(TestCase):
    def setUp(self):
        self.agent = User.objects.create_user('agent')
        self.next_agent = User.objects.create_user('next-agent')
        self.next_agent.crm_profile.department = Department.objects.get(code='reservation')
        self.next_agent.crm_profile.save()
        Destination.objects.create(name='Paris')
        Destination.objects.create(name='Rome')
        self.lead = Lead.objects.create(name='Customer', phone='70123456', assigned_to=self.agent)
        self.url = reverse('request_quick_edit', args=[self.lead.pk])

    def test_quick_edit_transfers_request_with_status_and_notes(self):
        self.client.force_login(self.next_agent)
        self.assertEqual(self.client.get(self.url).status_code, 404)

        self.client.force_login(self.agent)
        self.assertContains(self.client.get(self.url), 'Paris')
        fields = {
            'name': 'Updated customer', 'country_code': '+961', 'phone': '70123456',
            'assigned_to': self.next_agent.pk, 'destination': 'Paris',
            'additional_destinations_present': '1', 'additional_destinations': ['Rome'],
            'request_notes': 'Ask about hotels & transfers.', 'stage': 'done',
        }
        self.assertEqual(self.client.post(self.url, fields).status_code, 422)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.assigned_to, self.agent)
        self.assertEqual(self.client.post(self.url, {**fields, 'reasons': ['No response']}).status_code, 200)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.assigned_to, self.next_agent)
        self.assertEqual(self.lead.department, self.next_agent.crm_profile.department)
        self.assertEqual(self.lead.requested_destinations, ['Paris', 'Rome'])
        self.assertEqual(self.lead.finalization_notes, 'No response')
        self.assertEqual(self.lead.request_notes, fields['request_notes'])
        self.assertFalse(self.lead.chat_summary)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_performance_returning_review_and_exports_use_same_filters(self):
        Lead.objects.create(
            name='Returning customer', phone='70123456', assigned_to=self.next_agent,
            ahkina_conversation_id='returning-chat', request_notes='=1+1',
        )
        self.client.force_login(User.objects.create_user('sara'))
        url = reverse('ghaith_performance')
        params = {'status': 'returning', 'search': 'Returning'}
        response = self.client.get(url, params)
        self.assertContains(response, 'Returning customer')
        self.assertNotContains(response, '>Create New</button>')
        for kind in ('pdf', 'xlsx'):
            response = self.client.get(url, {**params, 'export': kind})
            self.assertEqual(response.status_code, 200)
            if kind == 'pdf':
                self.assertTrue(response.content.startswith(b'%PDF'))
            else:
                sheet = load_workbook(BytesIO(response.content)).active
                self.assertEqual(sheet.max_row, 2)
                self.assertEqual(sheet['B2'].value, 'Returning customer')
                self.assertEqual(sheet['I2'].data_type, 's')

    def test_replied_offer_has_no_legacy_overdue_row(self):
        Lead.objects.filter(pk=self.lead.pk).update(
            status='negotiation',
            last_customer_message_at='2026-12-21T12:00:00Z',
            last_agent_action_at='2026-12-21T12:01:00Z',
        )
        self.client.force_login(self.agent)
        with patch('display.models.Lead.is_overdue', True):
            response = self.client.get(reverse('display_data'), follow=True)
        self.assertContains(response, 'class="negotiation"')
        self.assertContains(response, 'You Replied')
        self.assertNotContains(response, 'Last Customer Msg')
        self.assertContains(response, 'target="ghaith-whatsapp"')
        self.assertContains(response, 'data-copy-phone="70123456"')
        self.assertNotContains(response, 'class="overdue-lead"')

    def test_unqualified_other_saves_internal_notes(self):
        self.client.force_login(self.agent)
        response = self.client.post(reverse('request_status', args=[self.lead.pk]), {
            'stage': 'done', 'reasons': ['Other'], 'request_notes': 'Customer asked to close the inquiry.',
        })
        self.assertEqual(response.status_code, 200)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.finalization_notes, 'Other')
        self.assertEqual(self.lead.request_notes, 'Customer asked to close the inquiry.')

    def test_admin_exports_selected_requests(self):
        self.client.force_login(User.objects.create_superuser('admin'))
        url = reverse('admin:display_lead_changelist')
        for action in ('export_requests_pdf', 'export_requests_excel'):
            response = self.client.post(url, {'action': action, '_selected_action': [self.lead.pk]})
            self.assertEqual(response.status_code, 200)
            self.assertIn('attachment', response.headers['Content-Disposition'])
