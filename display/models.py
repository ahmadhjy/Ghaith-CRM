from django.db import models
from django.contrib.auth.models import User
from django.core.validators import RegexValidator
from tasks.models import LeadTask
from django.utils import timezone
from display.constants import EHKINA_PHONE_PATTERN, LEAD_STATUS_API_LABELS
import re

class Attachment(models.Model):
    attachment_name = models.CharField(max_length=100, blank=True)
    file = models.FileField(upload_to='static/attachments/%Y/%m/%d/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.attachment_name or f"Attachment {self.pk}"

class Destination(models.Model):
    name = models.CharField(max_length=200, unique=True)

    def __str__(self):
        return self.name


class Department(models.Model):
    """Sales department used for routing leads from the WhatsApp AI dashboard."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=120, unique=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class CrmUserProfile(models.Model):
    """CRM-specific user settings (department membership for lead assignment)."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="crm_profile")
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
    )
    receives_lead_assignments = models.BooleanField(
        default=True,
        help_text="When enabled, this user can receive auto-assigned leads from the dashboard API.",
    )
    sophia_agent_id = models.CharField(
        max_length=64,
        blank=True,
        null=True,
        unique=True,
        db_index=True,
        help_text=(
            "Stable Sophia agent id (same id returned by Sophia's /departments and "
            "sent as 'assigned_agent' on a chat). Used to map a Sophia agent to this "
            "CRM user; the lead's department is then taken from this user's profile."
        ),
    )

    ahkina_agent_id = models.CharField('Ehkina agent ID', max_length=128, null=True, blank=True, unique=True)
    ehkina_pilot = models.BooleanField(
        'Ehkina pilot (Requests only)', default=False, help_text="Limit this account to its own Ehkina pilot requests.",
    )

    def __str__(self):
        dept = self.department.name if self.department_id else "No department"
        return f"{self.user.username} — {dept}"


class EhkinaWhatsAppLine(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='ehkina_whatsapp_lines')
    number = models.CharField(
        'WhatsApp Business number', max_length=16, unique=True,
        validators=[RegexValidator(EHKINA_PHONE_PATTERN, 'Enter the international number as + followed by digits.')],
        help_text='The connected number that receives messages, e.g. +96170123456.',
    )

    def __str__(self):
        return self.number


class BlacklistedPhone(models.Model):
    phone_key = models.CharField(max_length=15, unique=True)
    added_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'+{self.phone_key}'


class EhkinaIgnoredConversation(models.Model):
    conversation_id = models.CharField(max_length=128, unique=True)
    blocked_phone = models.ForeignKey(BlacklistedPhone, on_delete=models.CASCADE)


class SophiaSyncState(models.Model):
    """Singleton row holding the global watermark for the Sophia daily chat pull."""

    singleton_key = models.CharField(max_length=20, default="default", unique=True, editable=False)
    last_pull_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Watermark: only chats whose status_changed_at is newer are pulled next run.",
    )
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=20, blank=True, default="")
    last_message = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = "Sophia sync state"
        verbose_name_plural = "Sophia sync state"

    def __str__(self):
        return f"Sophia sync (last pull: {self.last_pull_at or 'never'})"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(singleton_key="default")
        return obj


def get_destination_choices():
    """Destinations from CRM catalog and accounting catalog (merged by name)."""
    choices = [("", "Select Destination")]
    names: set[str] = set()
    try:
        from catalog.models import Destination as CatalogDestination

        for dest in CatalogDestination.objects.filter(is_active=True).order_by("sort_order", "name"):
            if dest.name not in names:
                names.add(dest.name)
                choices.append((dest.name, dest.name))
    except Exception:
        pass
    try:
        for dest in Destination.objects.all().order_by("name"):
            if dest.name not in names:
                names.add(dest.name)
                choices.append((dest.name, dest.name))
    except Exception:
        pass
    return choices


class Lead(models.Model):
    is_ehkina_pilot = models.BooleanField(default=False, editable=False)
    ahkina_conversation_id = models.CharField(max_length=128, null=True, blank=True, unique=True)
    previous_ehkina_request = models.OneToOneField(
        'self', on_delete=models.SET_NULL, null=True, blank=True, editable=False,
        related_name='next_ehkina_request',
    )
    chat_summary_generated_at = models.DateTimeField(null=True, blank=True)
    reason_of_travel = models.TextField(blank=True, null=True)
    why_this_destination = models.TextField(blank=True, null=True)
    travel_dates_flexible = models.BooleanField(blank=True, default=False)
    budget_range_from = models.PositiveIntegerField(blank=True, null=True)
    budget_range_to = models.PositiveIntegerField(blank=True, null=True)

    name = models.CharField(max_length=100)
    # Optional email to store contact address coming from external systems/APIs
    email = models.EmailField(blank=True, null=True)
    country_code = models.CharField(max_length=5, default='+961')
    phone = models.CharField(max_length=16)
    contact_phone_key = models.CharField(max_length=15, blank=True, db_index=True, editable=False)
    returning_request_reviewed = models.BooleanField(default=False, editable=False)
    whatsapp_received_on = models.CharField(
        max_length=30,
        blank=True,
        help_text="Business WhatsApp line that received the inbound message.",
    )
    external_id = models.CharField(
        max_length=64,
        blank=True,
        null=True,
        unique=True,
        help_text="Stable ID from the WhatsApp AI dashboard for idempotent sync.",
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="leads",
    )
    chat_summary = models.TextField(
        blank=True,
        help_text="AI-generated chat summary synced from the WhatsApp dashboard.",
    )
    CHANNEL_CHOICES = [
        ('', 'Select Channel'),
        ('Facebook', 'Facebook'),
        ('Whatsapp', 'Whatsapp'),
        ('Referral', 'Referral'),
        ('Direct', 'Direct'),
        ('Website', 'Website'),
        ('Instagram', 'Instagram'),
    ]
    channel = models.CharField(max_length=100, choices=CHANNEL_CHOICES, blank=True)

    SERVICE_CHOICES = [
        ('hotel', 'Hotel'),
        ('ticket', 'Ticket'),
        ('visa', 'Visa'),
        ('package', 'Package'),
        ('travel insurance', 'Travel Insurance'),
    ]

    STATUS_CHOICES = list(LEAD_STATUS_API_LABELS.items())

    type_of_service = models.CharField(max_length=50, choices=SERVICE_CHOICES, blank=True, default='')
    status = models.CharField(max_length=50, choices=STATUS_CHOICES, blank=True, default='onhold')
    status_changed_at = models.DateTimeField(null=True, blank=True)
    last_sync_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Last Sophia status_changed_at applied to this lead. The daily pull only "
            "applies a chat when its status_changed_at is newer than this (idempotent)."
        ),
    )
    destination = models.CharField(max_length=200, blank=True)
    additional_destinations = models.JSONField(default=list, blank=True)
    last_customer_message_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last inbound customer message time from the WhatsApp dashboard.",
    )
    last_agent_action_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last CRM agent action time from the WhatsApp dashboard.",
    )
    pax = models.CharField(max_length=100, blank=True, default='')
    duration = models.CharField(max_length=200, blank=True, default='')
    travel_date_from = models.DateField(blank=True, null=True)
    travel_date_to = models.DateField(blank=True, null=True)
    selling_price = models.CharField(max_length=200, blank=True)
    net = models.CharField(max_length=200, blank=True, default='')
    profit = models.CharField(max_length=200, blank=True)
    date_notes = models.TextField(blank=True, null=True)
    special_request = models.TextField(blank=True)
    urgent = models.BooleanField(default=False)
    assignment_notes = models.TextField(blank=True)
    request_notes = models.TextField(blank=True)
    supplier = models.CharField(max_length=200, blank=True)
    sold = models.BooleanField(blank=True, default=False)
    lost = models.BooleanField(blank=True, default=False)
    finalization_notes = models.TextField(blank=True, null=True)
    assigned_to = models.ForeignKey(User, on_delete=models.CASCADE, related_name="current")
    assigned_at = models.DateTimeField(null=True, blank=True)
    attachments = models.ManyToManyField(Attachment, blank=True)
    follow_up = models.DateField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True, editable=False)
    last_modified = models.DateTimeField(auto_now=True, editable=True)
    takeover = models.BooleanField(default=True)
    special_takeover = models.BooleanField(default=False)  # New field
    takeover_added_at = models.DateTimeField(null=True, blank=True)
    period = models.PositiveIntegerField(default=20)
    is_archived = models.BooleanField(default=False)
    offer_prepared = models.BooleanField(default=False)
    offer_details = models.TextField(blank=True, null=True)
    moved_to_negotiation = models.BooleanField(default=False)  # New field

    def save(self, *args, **kwargs):
        from display.phone_utils import contact_phone_key

        saved_fields = kwargs.get('update_fields')
        original = Lead.objects.get(pk=self.pk) if self.pk is not None else None
        if saved_fields is None or {'phone', 'country_code'}.intersection(saved_fields):
            phone, country = self.phone, self.country_code
            if original is not None and saved_fields is not None:
                if 'phone' not in saved_fields:
                    phone = original.phone
                if 'country_code' not in saved_fields:
                    country = original.country_code
            self.contact_phone_key = contact_phone_key(country, phone)
            if saved_fields is not None:
                kwargs['update_fields'] = {*saved_fields, 'contact_phone_key'}
        if original is not None:
            self._refresh_ahkina_summary = (
                self.request_stage in {'sold', 'lost', 'done'}
                and self.request_stage != original.request_stage
                and (saved_fields is None or {'status', 'sold', 'lost'}.intersection(saved_fields))
                and (self.ahkina_conversation_id or self.active_ehkina_chats.filter(expires_at__gt=timezone.now()).exists())
            )
            if original.status == 'onhold' and self.status != 'onhold':
                self.status_changed_at = timezone.now()
            elif self.status in ['processing', 'negotiation'] and self.status != original.status:
                self.status_changed_at = timezone.now()
                self.period = 4320
            elif self.offer_prepared and not original.offer_prepared:
                self.status_changed_at = timezone.now()
                self.period = 4320

            if original.status != 'negotiation' and self.status == 'negotiation':
                self.moved_to_negotiation = True  # Mark as moved to negotiation

            if original.assigned_to != self.assigned_to:
                self.assigned_at = timezone.now()

            if original.takeover is False and self.takeover is True:
                self.takeover_added_at = timezone.now()
        else:
            self.assigned_at = timezone.now()
            if self.takeover:
                self.takeover_added_at = timezone.now()

        if self.sold and not self.is_ehkina_pilot:
            selfleads = LeadTask.objects.filter(lead=self)
            if not selfleads:
                LeadTask.objects.create(
                    lead=self,
                    assigned_to=self.assigned_to,
                    status="onhold"
                )
        super(Lead, self).save(*args, **kwargs)

    @property
    def last_message_direction(self):
        if not self.last_customer_message_at and not self.last_agent_action_at:
            return ''
        if self.last_customer_message_at and (
            not self.last_agent_action_at or self.last_customer_message_at > self.last_agent_action_at
        ):
            return 'inbound'
        return 'outbound'

    @property
    def chat_activity_label(self):
        if self.last_message_direction == 'outbound':
            return 'You Replied'
        if self.last_message_direction == 'inbound':
            return 'Client Replied' if self.last_agent_action_at else 'New Request'
        return ''

    @property
    def chat_activity_at(self):
        if self.last_message_direction == 'inbound':
            return self.last_customer_message_at
        return self.last_agent_action_at

    @property
    def next_action_due_at(self):
        if self.last_message_direction == 'inbound':
            return self.last_customer_message_at + timezone.timedelta(hours=1)
        return None

    @property
    def requested_destinations(self):
        return list(dict.fromkeys(filter(None, (self.destination, *self.additional_destinations))))

    @property
    def request_stage(self):
        if self.status == 'finalized':
            if self.sold:
                return 'sold'
            if self.lost:
                return 'lost'
        return self.status

    @property
    def whatsapp_chat_url(self):
        from display.phone_utils import digits_only

        phone = (self.phone or '').strip()
        if not phone:
            return ''
        digits = digits_only(phone)
        if phone.startswith('00'):
            digits = digits[2:]
        elif not phone.startswith('+'):
            country = digits_only(self.country_code or '')
            if not country:
                return ''
            if not digits.startswith(country):
                digits = country + digits.lstrip('0')
        if 7 <= len(digits) <= 15 and not digits.startswith('0'):
            return f'https://wa.me/{digits}'
        return ''

    @property
    def is_overdue(self):
        if self.status_changed_at and self.status not in ['done', 'finalized', 'onhold']:
            end_time = self.status_changed_at + timezone.timedelta(minutes=self.period)
            return timezone.now() > end_time
        return False

    def __str__(self):
        return self.name or f"Lead #{self.pk}"

    def get_numeric_profit(self):
        return int(re.sub(r'\D', '', self.profit)) if self.profit else 0


class ActiveEhkinaChat(models.Model):
    conversation_id = models.CharField(max_length=128, unique=True)
    request = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name='active_ehkina_chats')
    whatsapp_line = models.CharField(max_length=30)
    expires_at = models.DateTimeField(db_index=True)


class LeadPassenger(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name='passengers')
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.name or f"Passenger #{self.pk}"


class AhkinaDailyReport(models.Model):
    date = models.DateField(unique=True)
    metrics = models.JSONField(default=list)
    synced_at = models.DateTimeField(auto_now=True)


class AhkinaSummaryRetry(models.Model):
    lead = models.OneToOneField(Lead, on_delete=models.CASCADE, primary_key=True)
    retry_at = models.DateTimeField(db_index=True)
    expires_at = models.DateTimeField()


class CrmNotification(models.Model):
    """
    Lightweight record to track CRM notifications created when a summary is sent
    or when a new qualified prospect is created through the API.
    """
    lead = models.ForeignKey(
        'Lead',
        on_delete=models.CASCADE,
        related_name='crm_notifications',
        null=True,
        blank=True,
    )
    phone = models.CharField(max_length=20, blank=True)
    summary_section = models.TextField(blank=True)
    department = models.CharField(max_length=100, blank=True)
    channel = models.CharField(max_length=50, blank=True)
    # Arbitrary extra data from the caller (e.g. originating system, UUIDs, etc.)
    metadata = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)

    def __str__(self):
        target = self.lead.name if self.lead else self.phone or "Unknown"
        return f"Notification for {target} at {self.created_at:%Y-%m-%d %H:%M}"

class DailyReport(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    date = models.DateField(default=timezone.now)
    took_over_leads_today = models.IntegerField(default=0)
    offers_sent = models.TextField(blank=True, null=True)
    offers_sold = models.TextField(blank=True, null=True)
    offers_prepared = models.TextField(blank=True, null=True)
    unqualified_leads = models.TextField(blank=True, null=True)
    modified_leads_today = models.IntegerField(default=0)  # New field
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.user.username} - {self.date}"

class Offer(models.Model):
    lead = models.ForeignKey('Lead', on_delete=models.CASCADE, related_name='offers')
    title = models.CharField(max_length=200)
    description = models.TextField()
    inclusions = models.TextField()
    exclusions = models.TextField(blank=True)
    itinerary = models.TextField()
    accommodation_options = models.TextField(blank=True)
    flight_details = models.TextField(blank=True)
    pricing_usd = models.TextField(blank=True)
    assigned_to = models.ForeignKey(User, on_delete=models.CASCADE, related_name="offer_assigned_to")
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="offer_created_by")
    created_at = models.DateTimeField(auto_now_add=True)
    sent = models.BooleanField(default=False)
    sold = models.BooleanField(default=False)
    sold_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if self.sold and self.sold_at is None:
            self.sold_at = timezone.now()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title

class MonthlyTarget(models.Model):
    month = models.DateField(unique=True)
    target_profit = models.PositiveIntegerField()

    def __str__(self):
        return f"Target for {self.month.strftime('%B %Y')}: {self.target_profit}"

class UserMonthlyTarget(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    month = models.DateField()
    target_profit = models.PositiveIntegerField()

    class Meta:
        unique_together = ('user', 'month')

    def __str__(self):
        return f"{self.user.username} - {self.month.strftime('%B %Y')} - {self.target_profit}"

# Adding is_sales field to User model
User.add_to_class('is_sales', models.BooleanField(default=False))

# Signal to create user profile with is_sales set to False by default
from django.db.models.signals import post_save
from django.dispatch import receiver

@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        instance.is_sales = False
        instance.save()
    CrmUserProfile.objects.get_or_create(user=instance)
