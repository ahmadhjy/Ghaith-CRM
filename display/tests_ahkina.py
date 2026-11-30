import json
from datetime import date, datetime, timezone as utc
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from display.models import AhkinaDailyReport, Department, Lead
from display.services.ahkina import refresh_summary, sync_report
from tasks.models import LeadTask


@override_settings(AHKINA_WEBHOOK_TOKEN='test-token')
class AhkinaIntegrationTests(TestCase):
    def setUp(self):
        self.agent = User.objects.create_user(username='agent')
        profile = self.agent.crm_profile
        profile.department = Department.objects.get(code='reservation')
        profile.ahkina_agent_id = 'agent-7'
        profile.save()
        self.payload = {
            'event_id': 'event-1',
            'conversation_id': 'chat-9',
            'event': 'conversation.started',
            'occurred_at': '2025-11-20T09:00:00+02:00',
            'channel': 'whatsapp',
            'whatsapp_line': '+96176123456',
            'customer_phone': '+96170123456',
            'customer_name': 'Customer',
            'assigned_agent_id': 'agent-7',
            'destination': 'Bali',
        }

    def send(self, token='test-token', **overrides):
        return self.client.post(
            reverse('ahkina_webhook'), json.dumps(self.payload | overrides),
            content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {token}',
        )

    def test_live_activity_is_idempotent_and_preserves_crm_edits(self):
        self.assertEqual(self.send(token='invalid').status_code, 401)
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send().status_code, 200)
        lead = Lead.objects.get()
        self.assertEqual(lead.department, self.agent.crm_profile.department)
        self.assertEqual(lead.whatsapp_chat_url, 'https://wa.me/96170123456')
        Lead.objects.filter(pk=lead.pk).update(destination='Edited in CRM', status='followup_first')
        for direction, actor, time in [
            ('incoming', '', '09:10'), ('incoming', '', '09:05'),
            ('outgoing', 'agent', '09:20'), ('outgoing', 'automation', '09:30'),
        ]:
            response = self.send(event_id=f'event-{time}', event='message.created', direction=direction,
                                 actor=actor, occurred_at=f'2025-11-20T{time}:00+02:00')
            self.assertEqual(response.status_code, 200)
        lead.refresh_from_db()
        self.assertEqual(lead.last_customer_message_at, datetime(2025, 11, 20, 7, 10, tzinfo=utc.utc))
        self.assertEqual(lead.last_agent_action_at, datetime(2025, 11, 20, 7, 20, tzinfo=utc.utc))
        self.assertEqual(lead.destination, 'Edited in CRM')
        self.assertEqual(lead.status, 'followup_first')

    def test_unknown_agent_has_no_side_effects(self):
        self.assertEqual(self.send(assigned_agent_id='unknown').status_code, 422)
        self.assertFalse(Lead.objects.exists())

    @override_settings(
        AHKINA_PILOT_WEBHOOK_TOKEN='pilot-test-token', AHKINA_PILOT_WHATSAPP_LINE='+96176123456',
        AHKINA_PILOT_CRM_USERNAME='agent',
    )
    def test_pilot_login_and_webhook_are_scoped_to_pilot_requests(self):
        internal = self.send(conversation_id='private-chat', customer_name='Internal private lead').json()
        profile = self.agent.crm_profile
        profile.ehkina_pilot = True
        profile.ahkina_agent_id = None
        profile.save()
        self.assertEqual(self.send(token='pilot-test-token', conversation_id='private-chat').status_code, 422)
        self.assertEqual(self.send(token='pilot-test-token', whatsapp_line='+96176111111').status_code, 422)
        del self.payload['assigned_agent_id']
        result = self.send(token='pilot-test-token', customer_name='Pilot inquiry')
        self.assertEqual(result.status_code, 201)
        self.assertEqual(self.send(
            token='pilot-test-token', event='message.created', direction='incoming'
        ).status_code, 200)
        with override_settings(AHKINA_PILOT_CRM_USERNAME=''):
            self.assertEqual(self.send(token='pilot-test-token').status_code, 503)
        self.assertEqual(self.send().status_code, 422)

        self.client.force_login(self.agent)
        page = self.client.get(reverse('display_data'), follow=True)
        self.assertContains(page, 'Pilot inquiry')
        self.assertNotContains(page, 'Internal private lead')
        self.assertNotContains(page, 'All Orders')
        for view, args in (
            ('admin:index', []), ('stats_dashboard', []), ('current_lead_tasks', []),
            ('list_daily_reports', []), ('takeover_list', []), ('edit-model', [internal['lead_id']]),
        ):
            self.assertEqual(self.client.get(reverse(view, args=args)).status_code, 403, view)
        hidden = reverse('request_status', args=[internal['lead_id']])
        self.assertEqual(self.client.post(hidden, {'stage': 'done'}).status_code, 404)
        self.assertEqual(self.client.post(reverse('request_summary', args=[internal['lead_id']])).status_code, 404)
        lead_id = result.json()['lead_id']
        response = self.client.post(reverse('request_status', args=[lead_id]), {
            'stage': 'sold', 'selling_price': '100', 'net': '60',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Lead.objects.get(pk=lead_id).sold)
        self.assertFalse(LeadTask.objects.filter(lead_id=lead_id).exists())

    def test_inline_sold_uses_existing_workflow_and_refreshes_after_commit(self):
        self.send()
        lead = Lead.objects.get()
        path = reverse('request_status', args=[lead.pk])
        self.client.force_login(User.objects.create_user(username='another'))
        self.assertEqual(self.client.post(path, {'stage': 'sold'}).status_code, 404)
        self.client.force_login(self.agent)
        self.assertEqual(self.client.post(path, {'stage': 'sold'}).status_code, 422)
        with patch('display.services.ahkina.refresh_terminal_summary') as refresh:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(path, {'stage': 'sold', 'selling_price': '100', 'net': '65'})
        self.assertEqual(response.status_code, 200)
        refresh.assert_called_once()
        lead.refresh_from_db()
        self.assertEqual(lead.request_stage, 'sold')
        self.assertEqual(lead.profit, '35')
        self.assertEqual(LeadTask.objects.filter(lead=lead).count(), 1)

    def test_requests_page_and_summary_refresh(self):
        self.send()
        lead = Lead.objects.get()
        self.client.force_login(self.agent)
        page = self.client.get(reverse('display_data'), follow=True)
        for text in ('Offer Sent', 'Postponed', 'Third Follow-up', 'https://wa.me/96170123456'):
            self.assertContains(page, text)
        old = {'conversation_id': 'chat-9', 'summary': 'Old', 'generated_at': '2025-11-20T09:00:00Z'}
        new = old | {'summary': 'Current', 'generated_at': '2025-11-20T10:00:00Z'}
        with patch('display.services.ahkina.get_json', side_effect=[new, old]):
            response = self.client.post(reverse('request_summary', args=[lead.pk]))
            self.assertEqual(response.json()['summary'], 'Current')
            refresh_summary(lead)
        lead.refresh_from_db()
        self.assertEqual(lead.chat_summary, 'Current')

    def test_reports_replace_same_day_and_hide_from_agents(self):
        day = date(2025, 11, 20)
        row = {'report': 'Activity', 'label': 'Test metric', 'value': '12'}
        with patch('display.services.ahkina.get_json', return_value={'date': day.isoformat(), 'metrics': [row]}):
            sync_report(day)
            sync_report(day)
        self.assertEqual(AhkinaDailyReport.objects.count(), 1)
        params = {'date_from': day.isoformat(), 'date_to': day.isoformat()}
        self.client.force_login(self.agent)
        self.assertNotContains(self.client.get(reverse('stats_dashboard'), params), 'Test metric')
        self.client.force_login(User.objects.create_user(username='sara'))
        self.assertContains(self.client.get(reverse('stats_dashboard'), params), 'Test metric')
