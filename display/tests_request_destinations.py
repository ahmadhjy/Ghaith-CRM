from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from display.forms import CloseDealForm
from catalog.models import Destination
from display.models import Lead


class RequestDestinationTests(TestCase):
    def setUp(self):
        self.agent = User.objects.create_user(username='sales')
        self.client.force_login(self.agent)
        for name in ('Bali', 'Istanbul', 'Paris'):
            Destination.objects.create(name=name)

    def test_create_and_find_request_by_any_selected_destination(self):
        response = self.client.post(reverse('create_lead'), {
            'name': 'Multiple destinations', 'phone': '70111222', 'country_code': '+961',
            'assigned_to': self.agent.pk, 'destination': 'Bali', 'additional_destinations_present': '1',
            'additional_destinations': ['Istanbul', 'Bali', 'Paris'], 'submit_exit': '1',
        })
        self.assertRedirects(response, reverse('display_data'), fetch_redirect_response=False)
        lead = Lead.objects.get()
        self.assertEqual(lead.destination, 'Bali')
        self.assertEqual(lead.additional_destinations, ['Istanbul', 'Paris'])
        page = self.client.get(reverse('display_data'), {'search': 'Paris'}, follow=True)
        self.assertContains(page, 'Bali, Istanbul, Paris')

    def test_edit_workflow_requires_and_saves_outcome_reasons(self):
        for view, action, stage, reasons in (
            ('deal_lead', 'lost', 'lost', ['Booked elsewhere', 'Other']),
            ('qualify_lead', 'submit_unqualified', 'done', ['Duplicate inquiry', 'Other']),
        ):
            with self.subTest(stage=stage):
                lead = Lead.objects.create(name='Lead to close', assigned_to=self.agent)
                url = reverse(view, args=[lead.pk])
                fields = {'name': lead.name, 'assigned_to': self.agent.pk, action: 'on'}
                response = self.client.post(url, fields)
                self.assertFormError(response.context['form'], 'reasons', 'Select one or more reasons.')
                lead.refresh_from_db()
                self.assertEqual(lead.request_stage, 'onhold')
                response = self.client.post(url, fields | {'reasons': reasons})
                self.assertRedirects(response, reverse('display_data'), fetch_redirect_response=False)
                lead.refresh_from_db()
                self.assertEqual(lead.request_stage, stage)
                self.assertEqual(lead.finalization_notes.splitlines(), reasons)

    def test_edit_keeps_saved_legacy_destinations_and_can_clear_extras(self):
        lead = Lead.objects.create(
            name='Already linked', phone='+96170111222', assigned_to=self.agent,
            destination='Legacy destination', additional_destinations=['Paris'], status='followup_first',
        )
        qualification = reverse('qualify_lead', args=[lead.pk])
        self.assertRedirects(self.client.get(reverse('edit-model', args=[lead.pk])), qualification)
        page = self.client.get(qualification)
        self.assertContains(page, 'Legacy destination')
        self.assertContains(page, 'Additional destinations')

        legacy_post = CloseDealForm({'name': lead.name}, instance=lead)
        self.assertTrue(legacy_post.is_valid(), legacy_post.errors)
        self.assertEqual(legacy_post.save(commit=False).requested_destinations, ['Legacy destination', 'Paris'])

        response = self.client.post(qualification, {
            'name': lead.name, 'assigned_to': self.agent.pk, 'destination': 'Legacy destination',
            'additional_destinations_present': '1', 'submit_exit': '1',
        })
        self.assertRedirects(response, reverse('display_data'), fetch_redirect_response=False)
        lead.refresh_from_db()
        self.assertEqual(lead.requested_destinations, ['Legacy destination'])
