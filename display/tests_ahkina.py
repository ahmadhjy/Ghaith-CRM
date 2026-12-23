import json
from datetime import date, datetime, timezone as utc
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from requests import Response

from display.models import ActiveEhkinaChat, AhkinaDailyReport, AhkinaSummaryRetry, BlacklistedPhone, Department, EhkinaWhatsAppLine, Lead, LeadPassenger
from display.services.ahkina import AhkinaError, refresh_summary, sync_report
from tasks.models import LeadTask


def vendor_response(status, data, **headers):
    response = Response()
    response.status_code = status
    response._content = json.dumps(data).encode()
    response.headers.update(headers)
    response.raw = Mock()
    return response


@override_settings(
    AHKINA_WEBHOOK_TOKEN='test-token',
    AHKINA_API_TOKEN='test-egress-token',
    AHKINA_SUMMARY_URL='https://example.com/conversations/{conversation_id}/summary',
    AHKINA_REPORTS_URL='https://example.com/reports/daily',
)
class AhkinaIntegrationTests(TestCase):
    def setUp(self):
        self.agent = User.objects.create_user(username='agent')
        profile = self.agent.crm_profile
        profile.department = Department.objects.get(code='reservation')
        profile.ahkina_agent_id = 'agent-7'
        profile.save()
        EhkinaWhatsAppLine.objects.create(user=self.agent, number='+96176123456')
        self.payload = {
            'event_id': 'event-1',
            'conversation_id': 'chat-9',
            'event': 'conversation.started',
            'occurred_at': '2025-11-20T09:00:00+02:00',
            'channel': 'whatsapp',
            'whatsapp_line': '+96176123456',
            'customer_phone': '+96170123456',
            'customer_name': 'Customer',
            'destination': 'Bali',
        }

    def send(self, token='test-token', **overrides):
        return self.client.post(
            reverse('ahkina_webhook'), json.dumps(self.payload | overrides),
            content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {token}',
        )

    def test_ehkina_requests_stay_out_of_takeover(self):
        result = self.send(customer_name='New Ehkina request')
        self.assertEqual(result.status_code, 201)
        lead = Lead.objects.get(pk=result.json()['lead_id'])
        self.assertFalse(lead.takeover)
        self.assertIsNone(lead.takeover_added_at)
        Lead.objects.filter(pk=lead.pk).update(takeover=True)  # Simulate an existing request.
        manual = Lead.objects.create(name='Manual takeover request', assigned_to=self.agent)
        self.client.force_login(self.agent)
        self.assertContains(self.client.get(reverse('display_data'), follow=True), lead.name)
        page = self.client.get(reverse('takeover_list'))
        self.assertNotContains(page, lead.name)
        self.assertContains(page, manual.name)
        self.assertEqual(self.client.get(reverse('takeover_lead', args=[lead.pk])).status_code, 404)
        self.assertRedirects(
            self.client.get(reverse('takeover_lead', args=[manual.pk])), reverse('takeover_list'),
        )

    def test_transfer_active_chat_uses_the_original_request_until_expiry(self):
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        old_order = LeadTask.objects.create(lead=source, assigned_to=self.agent, status='progress')
        other = User.objects.create_user(username='new-agent')
        profile = other.crm_profile
        profile.department = self.agent.crm_profile.department
        profile.save()
        line = EhkinaWhatsAppLine.objects.create(user=other, number='+96181111111').number
        self.client.force_login(self.agent)
        self.assertEqual(self.client.post(reverse('qualify_lead', args=[source.pk]), {
            'name': source.name, 'assigned_to': other.pk, 'submit_assign': '1',
        }).status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.assigned_to, other)
        self.assertEqual(source.ahkina_conversation_id, 'chat-9')
        self.assertEqual(source.status, 'onhold')

        returning = self.send(conversation_id='transfer', whatsapp_line=line, occurred_at=timezone.now().isoformat())
        pending_id = returning.json()['lead_id']
        self.client.force_login(other)
        path = reverse('activate_returning_chat', args=[pending_id, source.pk])
        self.assertRedirects(self.client.post(path), reverse('active_chats'))
        self.assertFalse(Lead.objects.filter(pk=pending_id).exists())
        self.assertContains(self.client.get(reverse('active_chats')), line)
        inbound = timezone.now()
        payload = dict(conversation_id='transfer', whatsapp_line=line, event='message.created')
        self.assertEqual(self.send(
            **payload, direction='incoming', occurred_at=inbound.isoformat(), customer_phone='',
        ).json()['lead_id'], source.pk)
        source.refresh_from_db()
        self.assertEqual(source.last_message_direction, 'inbound')
        self.assertEqual(source.next_action_due_at, inbound + timezone.timedelta(hours=1))
        old_order.refresh_from_db()
        self.assertEqual(old_order.lead_id, source.pk)

        self.assertEqual(self.send(
            **payload, direction='outgoing', actor='agent', occurred_at=timezone.now().isoformat(),
        ).json()['lead_id'], source.pk)
        source.refresh_from_db()
        self.assertEqual(source.last_message_direction, 'outbound')
        self.assertIsNone(source.next_action_due_at)
        activity = reverse('request_chat_activity')
        self.assertEqual(self.client.get(activity, {'id': source.pk}).json()[str(source.pk)], {
            'direction': 'outbound', 'label': 'You Replied', 'activity_at': source.last_agent_action_at.isoformat(),
        })
        self.client.force_login(self.agent)
        self.assertEqual(self.client.get(activity, {'id': source.pk, 'performance': '1'}).json(), {})
        self.client.force_login(other)
        self.assertEqual(self.send(
            conversation_id='another-line-chat', whatsapp_line=line, occurred_at=timezone.now().isoformat(),
        ).json()['lead_id'], source.pk)
        self.assertEqual(Lead.objects.count(), 1)

        with patch('display.ahkina_views.timezone.now', return_value=timezone.now() + timezone.timedelta(days=3, minutes=1)):
            self.assertContains(self.client.get(reverse('active_chats')), 'No active chats.')
            self.assertEqual(self.send(
                **payload, direction='incoming', occurred_at=timezone.now().isoformat(), customer_phone='',
            ).status_code, 201)

    def test_manual_termination_stops_routing_messages_to_the_original_request(self):
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        line = self.payload['whatsapp_line']
        now = timezone.now()
        alias = ActiveEhkinaChat.objects.create(
            conversation_id='active', request=source, whatsapp_line=line,
            expires_at=now + timezone.timedelta(days=3),
        )
        self.client.force_login(self.agent)
        self.assertRedirects(
            self.client.post(reverse('terminate_active_chat', args=[source.pk])), reverse('active_chats'),
        )
        alias.refresh_from_db()
        self.assertLessEqual(alias.expires_at, timezone.now())
        self.assertEqual(self.send(
            conversation_id=alias.conversation_id, event='message.created', direction='incoming',
            occurred_at=timezone.now().isoformat(),
        ).status_code, 201)

    def test_blacklist_action_removes_provisional_requests_and_preserves_orders(self):
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        self.client.force_login(self.agent)
        other = Lead.objects.create(name='An inquiry', phone='+96170123457', assigned_to=self.agent)
        self.assertRedirects(self.client.post(reverse('blacklist_request', args=[other.pk])),
                             reverse('display_data'), fetch_redirect_response=False)
        self.assertFalse(Lead.objects.filter(pk=other.pk).exists())
        order = LeadTask.objects.create(lead=source, assigned_to=self.agent, status='progress')
        self.client.post(reverse('blacklist_request', args=[source.pk]))
        source.refresh_from_db()
        self.assertTrue(source.is_archived)
        self.assertTrue(LeadTask.objects.filter(pk=order.pk, lead=source).exists())
        self.assertEqual(BlacklistedPhone.objects.count(), 2)

    def test_link_returning_chat_to_another_agents_request(self):
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        other = User.objects.create_user('other-owner')
        Lead.objects.filter(pk=source.pk).update(assigned_to=other)
        pending_id = self.send(conversation_id='returning', event_id='returning-event').json()['lead_id']
        url = reverse('activate_returning_chat', args=[pending_id, source.pk])

        self.client.force_login(other)
        self.assertEqual(self.client.post(url).status_code, 422)
        self.client.force_login(self.agent)
        history = self.client.get(reverse('earlier_requests', args=[pending_id]))
        self.assertContains(history, url)
        self.assertRedirects(self.client.post(url), reverse('active_chats'))
        self.assertFalse(Lead.objects.filter(pk=pending_id).exists())
        self.assertEqual(ActiveEhkinaChat.objects.get(conversation_id='returning').request_id, source.pk)
        source.refresh_from_db()
        self.assertEqual(source.assigned_to, other)
        self.assertContains(self.client.get(reverse('active_chats')), f'#{source.pk}')

        self.client.force_login(other)
        self.assertContains(self.client.get(reverse('active_chats')), f'#{source.pk}')

    def test_performance_is_restricted_and_filters_across_agents(self):
        path = reverse('ghaith_performance')
        for username in ('agent', 'accounting', 'other-admin'):
            user = User.objects.get_or_create(username=username)[0]
            self.client.force_login(user)
            self.assertEqual(self.client.get(path).status_code, 403)
        allowed = User.objects.create_user(username='sara')
        self.client.force_login(allowed)
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        Lead.objects.filter(pk=source.pk).update(created_at=datetime(2026, 12, 18, 12, tzinfo=utc.utc))
        page = self.client.get(path, {'date_from': '2026-12-18', 'date_to': '2026-12-18'})
        self.assertContains(page, 'Ghaith Performance')
        self.assertContains(page, self.payload['whatsapp_line'])
        self.assertEqual(page.context['performance_totals']['total'], 1)
        self.assertEqual(page.context['agent_stats'][0]['assigned_to__username'], self.agent.username)
        filtered = self.client.get(path, {'date_to': '2026-12-17'})
        self.assertEqual(filtered.context['performance_totals']['total'], 0)
        older = Lead.objects.create(name='Earlier request', assigned_to=self.agent)
        Lead.objects.filter(pk=older.pk).update(created_at=datetime(2026, 11, 18, 12, tzinfo=utc.utc))
        with patch('display.views.timezone.localdate', return_value=date(2026, 12, 19)):
            monthly = self.client.get(path)
            self.assertContains(monthly, 'Agent performance · December 2026')
            self.assertEqual(monthly.context['performance_totals']['total'], 1)
            yearly = self.client.get(path, {'year': 2026})
            self.assertEqual(yearly.context['performance_totals']['total'], 2)
            self.assertContains(yearly, 'status=sold&amp;year=2026')

    def test_branch_moves_live_chat_and_preserves_a_distinct_order_per_request(self):
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        self.client.force_login(self.agent)
        def sell(lead):
            return self.client.post(reverse('request_status', args=[lead.pk]), {
                'stage': 'sold', 'selling_price': '500', 'net': '400',
            })

        self.assertEqual(sell(source).status_code, 200)
        original_order = LeadTask.objects.get(lead=source)
        self.assertContains(
            self.client.get(reverse('display_data'), {'status': 'sold'}, follow=True),
            'aria-label="Start New Request"',
        )
        url = reverse('start_new_ehkina_request', args=[source.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        for _ in range(2):
            self.assertEqual(self.client.post(url).status_code, 302)
        branch = Lead.objects.get(previous_ehkina_request=source)
        source.refresh_from_db()
        self.assertIsNone(source.ahkina_conversation_id)
        self.assertEqual(source.request_stage, 'sold')
        self.assertEqual(branch.request_stage, 'onhold')
        self.assertFalse(LeadTask.objects.filter(lead=branch).exists())
        self.assertFalse(branch.takeover)
        self.assertTrue(branch.returning_request_reviewed)

        self.assertEqual(self.send(event='message.created', direction='incoming').json()['lead_id'], branch.pk)
        branch.refresh_from_db()
        self.assertIsNone(branch.last_customer_message_at)
        occurred_at = branch.created_at.isoformat()
        self.assertEqual(self.send(
            event='message.created', direction='incoming', occurred_at=occurred_at,
        ).json()['lead_id'], branch.pk)
        branch.refresh_from_db()
        self.assertEqual(branch.last_customer_message_at, branch.created_at)
        for _ in range(2):
            self.assertEqual(sell(branch).status_code, 200)
        new_order = LeadTask.objects.get(lead=branch)
        self.assertNotEqual(original_order.pk, new_order.pk)
        original_order.refresh_from_db()
        self.assertEqual(original_order.lead_id, source.pk)

    def test_unlisting_allows_previously_blocked_conversation_to_sync(self):
        entry = BlacklistedPhone.objects.create(phone_key='96170123456')
        self.assertEqual(self.send().json()['ignored'], 'blacklisted_phone')
        url = reverse('unlist_phone', args=[entry.pk])
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertTrue(BlacklistedPhone.objects.filter(pk=entry.pk).exists())

        self.client.force_login(self.agent)
        self.assertContains(self.client.get(reverse('phone_blacklist')), url)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(self.client.post(url), reverse('phone_blacklist'))
        self.assertFalse(BlacklistedPhone.objects.filter(pk=entry.pk).exists())
        self.assertEqual(self.send().status_code, 201)

    def test_blacklist_blocks_new_requests_and_keeps_existing_activity(self):
        existing = self.send().json()['lead_id']
        blacklist = reverse('phone_blacklist')
        self.assertEqual(self.client.get(blacklist).status_code, 302)
        self.client.force_login(self.agent)
        self.assertRedirects(self.client.post(blacklist, {'phone': '00 961 (70) 123-456'}), blacklist)
        self.assertRedirects(self.client.post(blacklist, {'phone': '+96170123456'}), blacklist)
        self.assertEqual(BlacklistedPhone.objects.count(), 1)
        self.assertContains(self.client.get(blacklist), '+96170123456')

        blocked = {'lead_id': None, 'created': False, 'ignored': 'blacklisted_phone'}
        response = self.send(conversation_id='blocked')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), blocked)
        self.assertEqual(self.send(
            conversation_id='blocked', event='message.created', direction='incoming', customer_phone='',
        ).json(), blocked)
        response = self.send(event='message.created', direction='incoming')
        self.assertEqual(response.json(), {'lead_id': existing, 'created': False})
        self.assertIsNotNone(Lead.objects.get(pk=existing).last_customer_message_at)
        self.assertEqual(Lead.objects.count(), 1)
        self.assertEqual(self.send(conversation_id='other', customer_phone='+96170123457').status_code, 201)

    def test_monthly_count_is_personal_and_independent_of_the_status_tab(self):
        other = User.objects.create_user(username='other-sales')
        with patch('display.views.timezone.localdate', return_value=date(2026, 12, 15)):
            fixtures = [
                (self.agent, 'onhold', False, datetime(2026, 11, 30, 22, tzinfo=utc.utc)),
                (self.agent, 'done', True, datetime(2026, 12, 15, 12, tzinfo=utc.utc)),
                (self.agent, 'onhold', False, datetime(2026, 11, 30, 21, 59, tzinfo=utc.utc)),
                (self.agent, 'onhold', False, datetime(2026, 12, 31, 22, tzinfo=utc.utc)),
                (other, 'onhold', False, datetime(2026, 12, 15, 12, tzinfo=utc.utc)),
            ]
            for owner, status, archived, created_at in fixtures:
                lead = Lead.objects.create(name='Monthly', assigned_to=owner, status=status, is_archived=archived)
                Lead.objects.filter(pk=lead.pk).update(created_at=created_at)
            self.client.force_login(self.agent)
            page = self.client.get(reverse('display_data'), {'status': 'lost', 'search': 'missing'}, follow=True)
            self.assertEqual(page.context['monthly_requests'], 2)
            self.assertContains(page, 'requests created this month')

    def test_request_tabs_filter_and_count_search_results(self):
        stages = {
            'onhold': {}, 'processing': {}, 'negotiation': {}, 'followup': {},
            'followup_first': {}, 'followup_second': {}, 'followup_third': {},
            'sold': {'status': 'finalized', 'sold': True},
            'lost': {'status': 'finalized', 'lost': True},
            'done': {'lost': True},
            'finalized': {},
        }
        leads = dict(zip(stages, Lead.objects.bulk_create([
            Lead(name=f'Request {stage}', assigned_to=self.agent, **({'status': stage} | attributes))
            for stage, attributes in stages.items()
        ])))
        self.client.force_login(self.agent)
        url = reverse('display_data')
        combined = {'followup_first', 'followup_second', 'followup_third'}
        expected = {
            'all': set(stages) - {'sold', 'lost', 'done'},
            'followups': combined,
            'followup_first': combined,
            **{stage: {stage} for stage in ('onhold', 'processing', 'negotiation', 'followup', 'sold', 'lost', 'done')},
        }
        for tab, keys in expected.items():
            with self.subTest(tab=tab):
                page = self.client.get(url, {} if tab == 'all' else {'status': tab}, follow=True)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(
                    {lead.pk for lead in page.context['data']}, {leads[key].pk for key in keys},
                )
        for name in ('Matching Passenger One', 'Matching Passenger Two'):
            LeadPassenger.objects.create(lead=leads['followup_first'], name=name)
        page = self.client.get(url, {'status': 'followups', 'search': 'Matching Passenger'}, follow=True)
        self.assertEqual(list(page.context['data']), [leads['followup_first']])
        self.assertEqual({key: count for key, _, count in page.context['request_tabs']}['followups'], 1)
        self.assertContains(page, 'name="status" value="followups"')
        self.assertContains(page, 'aria-current="page"', count=1)

    def test_request_status_validates_and_saves_multiple_outcome_reasons(self):
        self.client.force_login(self.agent)
        for stage, reasons, wrong_reason in (
            ('lost', ['Booked elsewhere', 'Other'], 'Duplicate inquiry'),
            ('done', ['Invalid or wrong number', 'Duplicate inquiry'], 'Booked elsewhere'),
        ):
            with self.subTest(stage=stage):
                lead = Lead.objects.create(name='Request', assigned_to=self.agent)
                url = reverse('request_status', args=[lead.pk])
                for replacement in ([], [wrong_reason], ['Unknown reason']):
                    response = self.client.post(url, {'stage': stage, 'reasons': replacement})
                    self.assertEqual(response.status_code, 422)
                    lead.refresh_from_db()
                    self.assertEqual(lead.request_stage, 'onhold')
                response = self.client.post(url, {'stage': stage, 'reasons': reasons})
                self.assertEqual(response.status_code, 200)
                lead.refresh_from_db()
                self.assertEqual(lead.request_stage, stage)
                self.assertEqual(lead.finalization_notes.splitlines(), reasons)
                page = self.client.get(reverse('display_data'), {'status': stage}, follow=True)
                self.assertContains(page, f'name="reasons" value="{reasons[0]}"')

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

    def test_unmapped_whatsapp_line_has_no_agent_id_fallback(self):
        self.assertEqual(self.send(whatsapp_line='+96176111111', assigned_agent_id='agent-7').status_code, 422)
        self.assertFalse(Lead.objects.exists())

    def test_whatsapp_lines_route_to_their_configured_owners(self):
        other = User.objects.create_user(username='other-agent')
        profile = other.crm_profile
        profile.department = self.agent.crm_profile.department
        profile.save()
        line = EhkinaWhatsAppLine.objects.create(user=other, number='+96176111111').number
        second_line = EhkinaWhatsAppLine.objects.create(user=other, number='+96176122222').number

        self.assertEqual(self.send().status_code, 201)
        result = self.send(
            whatsapp_line=line, assigned_agent_id='agent-7',
            conversation_id='other-chat', event_id='other-start',
        )
        self.assertEqual(result.status_code, 201)
        lead = Lead.objects.get(pk=result.json()['lead_id'])
        self.assertEqual(lead.assigned_to, other)
        self.assertEqual(lead.department, profile.department)
        self.assertEqual(lead.whatsapp_received_on, line)
        self.assertEqual(self.send(conversation_id='other-chat').status_code, 422)
        result = self.send(whatsapp_line=second_line, conversation_id='second-line-chat')
        self.assertEqual(result.status_code, 201)
        self.assertEqual(Lead.objects.get(pk=result.json()['lead_id']).assigned_to, other)

        profile.receives_lead_assignments = False
        profile.save()
        self.assertEqual(self.send(
            whatsapp_line=line, conversation_id='new-other-chat',
        ).status_code, 422)

    def test_non_whatsapp_channel_can_still_route_by_agent_id(self):
        response = self.send(channel='instagram', whatsapp_line='', assigned_agent_id='agent-7')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Lead.objects.get().assigned_to, self.agent)

    def test_salesperson_admin_exposes_the_whatsapp_line_mapping(self):
        self.client.force_login(User.objects.create_superuser(username='admin'))
        page = self.client.get(reverse('admin:auth_user_change', args=[self.agent.pk]))
        self.assertContains(page, 'Ehkina WhatsApp numbers')
        self.assertContains(page, 'ehkina_whatsapp_lines-0-number')
        self.assertContains(page, '+96176123456')

    def test_returning_requests_are_reviewed_separately_from_webhook_retries(self):
        other = User.objects.create_user(username='other-agent')
        Lead.objects.create(
            name='Earlier request from another agent', phone='70123456', country_code='+961', assigned_to=other,
        )
        own = Lead.objects.create(
            name='Earlier trip', phone='0096170123456', assigned_to=self.agent, is_archived=True,
        )
        result = self.send(customer_name='Returning inquiry').json()
        self.assertEqual(self.send().json(), {'lead_id': result['lead_id'], 'created': False})
        self.client.force_login(self.agent)
        home = reverse('display_data')
        Lead.objects.create(name='Regular request', assigned_to=self.agent)
        page = self.client.get(home, follow=True)
        self.assertContains(page, 'Regular request')
        self.assertContains(page, 'Returning inquiry')
        self.assertContains(page, 'Returning · Needs review')
        returning = self.client.get(home, {'status': 'returning'}, follow=True)
        self.assertContains(returning, 'Returning inquiry')
        self.assertNotContains(returning, 'Regular request')
        self.assertNotContains(self.client.get(reverse('takeover_list')), 'Returning inquiry')
        self.assertEqual(self.client.get(reverse('takeover_lead', args=[result['lead_id']])).status_code, 404)
        history = self.client.get(reverse('earlier_requests', args=[result['lead_id']]))
        self.assertContains(history, f'#{own.pk} Earlier trip')
        self.assertContains(history, 'Earlier request from another agent')
        url = reverse('resolve_returning_request', args=[result['lead_id']])
        self.assertRedirects(
            self.client.post(url, {'decision': 'keep'}), home, fetch_redirect_response=False,
        )
        self.assertContains(self.client.get(home, follow=True), 'Returning inquiry')
        self.assertNotContains(self.client.get(home, follow=True), 'Returning · Needs review')

        duplicate = self.send(conversation_id='another-chat', event_id='another-event').json()
        duplicate_url = reverse('resolve_returning_request', args=[duplicate['lead_id']])
        self.assertRedirects(
            self.client.post(duplicate_url, {'decision': 'duplicate'}),
            home, fetch_redirect_response=False,
        )
        self.assertTrue(Lead.objects.get(pk=duplicate['lead_id']).is_archived)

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
        old = {'status': 'ready', 'conversation_id': 'chat-9', 'summary': 'Old', 'generated_at': '2025-11-20T09:00:00Z'}
        old['from'] = lead.created_at.isoformat()
        new = old | {'summary': 'Current', 'generated_at': '2025-11-20T10:00:00Z'}
        with patch('display.services.ahkina.requests.get', side_effect=[
            vendor_response(200, new), vendor_response(200, old),
        ]) as fetch:
            response = self.client.post(reverse('request_summary', args=[lead.pk]))
            self.assertEqual(response.json()['summary'], 'Current')
            refresh_summary(lead)
        self.assertEqual(fetch.call_args.args, ('https://example.com/conversations/chat-9/summary',))
        self.assertEqual(fetch.call_args.kwargs['params'], {'from': lead.created_at.isoformat()})
        self.assertEqual(fetch.call_args.kwargs['headers']['Authorization'], 'Bearer test-egress-token')
        lead.refresh_from_db()
        self.assertEqual(lead.chat_summary, 'Current')

    def test_terminal_pending_summary_is_retried_after_commit(self):
        self.send()
        lead = Lead.objects.get()
        Lead.objects.filter(pk=lead.pk).update(chat_summary='Saved preview')
        self.client.force_login(self.agent)
        pending = {'conversation_id': 'chat-9', 'status': 'pending', 'retry_after_seconds': 99}
        ready = {
            'conversation_id': 'chat-9', 'status': 'ready',
            'from': lead.created_at.isoformat(),
            'summary': 'Latest summary', 'generated_at': '2026-01-01T08:00:00Z',
        }
        with patch('display.services.ahkina.requests.get', side_effect=[
            vendor_response(202, pending, **{'Retry-After': '10'}),
            vendor_response(200, ready),
        ]) as fetch:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse('request_status', args=[lead.pk]), {
                    'stage': 'done', 'reasons': ['Duplicate inquiry'],
                })
            self.assertEqual(response.status_code, 200)
            lead.refresh_from_db()
            self.assertEqual(lead.request_stage, 'done')
            self.assertEqual(lead.chat_summary, 'Saved preview')
            response = self.client.post(reverse('request_summary', args=[lead.pk]))
            self.assertEqual(response.status_code, 202)
            self.assertIn(int(response['Retry-After']), range(1, 11))
            self.assertEqual(fetch.call_count, 1)
            AhkinaSummaryRetry.objects.filter(lead=lead).update(retry_at=timezone.now())
            call_command('retry_ahkina_summaries')
        lead.refresh_from_db()
        self.assertEqual(lead.chat_summary, 'Latest summary')
        self.assertFalse(AhkinaSummaryRetry.objects.exists())

    def test_unscoped_summary_is_rejected_for_a_branched_request(self):
        source = Lead.objects.get(pk=self.send().json()['lead_id'])
        source.created_at -= timezone.timedelta(days=1)
        Lead.objects.filter(pk=source.pk).update(created_at=source.created_at)
        self.client.force_login(self.agent)
        self.client.post(reverse('start_new_ehkina_request', args=[source.pk]))
        branch = Lead.objects.get(previous_ehkina_request=source)
        ready = {
            'conversation_id': 'chat-9', 'status': 'ready', 'summary': 'A summary',
            'generated_at': branch.created_at.isoformat(),
        }
        responses = [
            vendor_response(200, ready),
            vendor_response(200, ready | {'from': source.created_at.isoformat()}),
            vendor_response(200, ready | {'from': branch.created_at.isoformat()}),
        ]
        with patch('display.services.ahkina.requests.get', side_effect=responses) as fetch:
            path = reverse('request_summary', args=[branch.pk])
            for _ in range(2):
                self.assertEqual(self.client.post(path).status_code, 502)
                branch.refresh_from_db()
                self.assertFalse(branch.chat_summary)
            self.assertEqual(self.client.post(path).json()['summary'], 'A summary')
        for call in fetch.call_args_list:
            self.assertEqual(call.kwargs['params'], {'from': branch.created_at.isoformat()})

    def test_empty_summary_keeps_existing_preview(self):
        self.send()
        lead = Lead.objects.get()
        Lead.objects.filter(pk=lead.pk).update(chat_summary='Saved preview')
        self.client.force_login(self.agent)
        with patch('display.services.ahkina.requests.get', return_value=vendor_response(
            200, {'conversation_id': 'chat-9', 'status': 'empty'},
        )):
            response = self.client.post(reverse('request_summary', args=[lead.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'empty', 'summary': 'Saved preview', 'generated_at': None})

    def test_daily_reports_replace_completed_days_and_hide_from_agents(self):
        day = date(2025, 11, 20)
        line = {
            'whatsapp_line': '+96176123456', 'new_conversations': 2, 'active_conversations': 4,
            'customers_who_wrote': 3, 'messages_in': 12, 'messages_out_agent': 9,
            'messages_out_automation': 0, 'conversations_without_agent_reply': 1,
            'first_agent_reply_seconds': {'median': 300, 'average': 413.5, 'replied': 2},
        }
        report = {'date': day.isoformat(), 'timezone': 'Asia/Beirut', 'complete': True, 'lines': [line]}
        updated = report | {'lines': [line | {'new_conversations': 3}]}
        unfinished = report | {'complete': False}
        with patch('display.services.ahkina.requests.get', side_effect=[
            vendor_response(200, report), vendor_response(200, updated), vendor_response(200, unfinished),
        ]) as fetch:
            sync_report(day)
            sync_report(day)
            with self.assertRaisesMessage(AhkinaError, 'has not finalized'):
                sync_report(day)
        self.assertEqual(fetch.call_args.args, ('https://example.com/reports/daily',))
        self.assertEqual(fetch.call_args.kwargs['params'], {'date': '2025-11-20'})
        self.assertEqual(AhkinaDailyReport.objects.count(), 1)
        metrics = AhkinaDailyReport.objects.get(date=day).metrics
        self.assertEqual(len(metrics), 10)
        self.assertEqual(metrics[0]['value'], '3')
        self.assertIn(
            {'report': 'First agent reply', 'label': 'Average reply time', 'value': '413.5',
             'unit': 'seconds', 'channel': 'WhatsApp', 'line': '+96176123456'},
            metrics,
        )
        params = {'date_from': day.isoformat(), 'date_to': day.isoformat()}
        self.client.force_login(self.agent)
        self.assertNotContains(self.client.get(reverse('stats_dashboard'), params), 'Average reply time')
        self.client.force_login(User.objects.create_user(username='sara'))
        self.assertContains(self.client.get(reverse('stats_dashboard'), params), 'Average reply time')
