from django.db.models import Exists, OuterRef, Q

from display.models import Lead


def requests_with_review_state(leads):
    older = Lead.objects.filter(
        pk__lt=OuterRef('pk'), contact_phone_key=OuterRef('contact_phone_key'),
        is_ehkina_pilot=OuterRef('is_ehkina_pilot'),
    ).filter(Q(is_ehkina_pilot=False) | Q(assigned_to_id=OuterRef('assigned_to_id')))
    return leads.annotate(needs_returning_review=(
        Q(returning_request_reviewed=False, ahkina_conversation_id__isnull=False)
        & ~Q(contact_phone_key='')
        & ~Q(ahkina_conversation_id='')
        & ~Q(status__in=['done', 'finalized'])
        & Exists(older)
    ))
