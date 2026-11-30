from django.db.models.signals import post_save
from django.dispatch import receiver
from django.db import transaction

from display.models import Lead


@receiver(post_save, sender=Lead)
def sync_terminal_ahkina_summary(sender, instance, raw=False, **kwargs):
    if raw or not getattr(instance, '_refresh_ahkina_summary', False):
        return
    instance._refresh_ahkina_summary = False
    from display.services.ahkina import refresh_terminal_summary

    def refresh():
        instance._ahkina_summary_ok = refresh_terminal_summary(instance)

    transaction.on_commit(refresh, robust=True)


@receiver(post_save, sender=Lead)
def sync_lead_followup_calendar(sender, instance, **kwargs):
    if instance.is_ehkina_pilot:
        return
    if instance.status == 'followup' and instance.follow_up:
        from tasks.calendar_sync import sync_followup_event
        sync_followup_event(instance)
    elif instance.pk:
        from dashboard.models import Event
        if instance.status != 'followup':
            Event.objects.filter(lead=instance, event_type='invoice').delete()
