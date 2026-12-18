"""Transport for Ehkina's conversation summaries and daily reports."""

import logging
import os
from datetime import datetime, timezone as utc
from math import ceil
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from display.models import AhkinaDailyReport, AhkinaSummaryRetry, Lead

logger = logging.getLogger(__name__)


class AhkinaError(Exception):
    pass


class SummaryPending(AhkinaError):
    def __init__(self, retry_after):
        super().__init__('Ehkina is preparing the summary. The CRM will retry automatically.')
        self.retry_after = retry_after


REPORT_METRICS = (
    ('Chats', 'New conversations', 'new_conversations', ''),
    ('Chats', 'Active conversations', 'active_conversations', ''),
    ('Chats', 'Customers who wrote', 'customers_who_wrote', ''),
    ('Messages', 'Incoming messages', 'messages_in', ''),
    ('Messages', 'Agent messages sent', 'messages_out_agent', ''),
    ('Messages', 'Automated messages sent', 'messages_out_automation', ''),
    ('First agent reply', 'Median reply time', 'median', 'seconds'),
    ('First agent reply', 'Average reply time', 'average', 'seconds'),
    ('First agent reply', 'Conversations with a reply', 'replied', ''),
    ('First agent reply', 'Conversations without a reply', 'conversations_without_agent_reply', ''),
)


def config(name):
    key = 'AHKINA_' + name
    return getattr(settings, key, os.environ.get(key, ''))


def configured(resource):
    return bool(config(resource + '_URL') and config('API_TOKEN'))


def timestamp(value):
    try:
        parsed = parse_datetime(value) if isinstance(value, str) else None
    except (ValueError, OverflowError):
        parsed = None
    if not isinstance(parsed, datetime) or timezone.is_naive(parsed):
        raise ValueError('Use an ISO 8601 timestamp with a timezone.')
    return parsed


def retry_after(value, default):
    try:
        return min(86_400, max(1, int(value)))
    except (TypeError, ValueError):
        return default


def get_json(resource, *, conversation_id=None, params=None):
    if not configured(resource):
        raise AhkinaError('Ehkina access is not configured.')
    url = config(resource + '_URL')
    if conversation_id is not None:
        if '{conversation_id}' not in urlsplit(url).path or conversation_id in {'.', '..'}:
            raise AhkinaError('Configure the Ehkina summary URL with {conversation_id} in its path.')
        url = url.replace('{conversation_id}', quote(conversation_id, safe=''))
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise AhkinaError('Configure an HTTPS Ehkina endpoint.')
    try:
        with requests.get(
            url,
            params=params,
            headers={'Authorization': f'Bearer {config("API_TOKEN")}', 'Accept': 'application/json'},
            timeout=(3, 8),
            allow_redirects=False,
        ) as response:
            if response.status_code == 429:
                delay = retry_after(response.headers.get('Retry-After'), 60)
                if resource == 'SUMMARY':
                    raise SummaryPending(delay)
                raise AhkinaError(f'Ehkina rate limit reached. Retry in {delay} seconds.')
            if response.status_code == 401:
                raise AhkinaError('Ehkina rejected the configured API token.')
            if response.status_code == 404 and resource == 'SUMMARY':
                raise AhkinaError('This conversation is not available through the Ehkina integration.')
            if response.status_code == 202 and resource == 'SUMMARY':
                data = response.json()
                if (not isinstance(data, dict) or data.get('status') != 'pending'
                        or data.get('conversation_id') != conversation_id):
                    raise AhkinaError('Ehkina returned an invalid pending summary response.')
                fallback = retry_after(data.get('retry_after_seconds'), 10)
                raise SummaryPending(retry_after(response.headers.get('Retry-After'), fallback))
            if response.status_code != 200:
                raise AhkinaError(f'Ehkina returned HTTP {response.status_code}.')
            result = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise AhkinaError('Could not read the response from Ehkina.') from exc
    if not isinstance(result, dict):
        raise AhkinaError('Ehkina returned an unexpected response.')
    return result


def refresh_summary(lead):
    active_chat = lead.active_ehkina_chats.filter(expires_at__gt=timezone.now()).order_by('-pk').first()
    conversation_id = active_chat.conversation_id if active_chat else lead.ahkina_conversation_id
    if not conversation_id:
        raise AhkinaError('This lead is not linked to Ehkina.')
    start = lead.created_at.astimezone(utc.utc)
    data = get_json('SUMMARY', conversation_id=conversation_id, params={'from': start.isoformat()})
    if data.get('status') == 'empty' and data.get('conversation_id', conversation_id) == conversation_id:
        return 'empty'
    if data.get('conversation_id') != conversation_id:
        raise AhkinaError('Ehkina returned a summary for a different conversation.')
    summary = data.get('summary')
    if (data.get('status') != 'ready' or not isinstance(summary, str)
            or not summary.strip() or len(summary) > 50_000):
        raise AhkinaError('Ehkina did not return a usable summary for this conversation.')
    try:
        applied_start = timestamp(data.get('from'))
    except ValueError:
        applied_start = None
    if applied_start != start:
        raise AhkinaError('Ehkina did not confirm the date range for this request. The summary was not saved.')
    try:
        generated_at = timestamp(data.get('generated_at'))
    except ValueError as exc:
        raise AhkinaError('Ehkina did not include a valid summary timestamp.') from exc
    if generated_at > timezone.now() + timezone.timedelta(minutes=5):
        raise AhkinaError('Ehkina returned a summary timestamp in the future.')
    linked = Lead.objects.filter(pk=lead.pk)
    if active_chat:
        linked = linked.filter(
            active_ehkina_chats__pk=active_chat.pk, active_ehkina_chats__expires_at__gt=timezone.now(),
        )
    else:
        linked = linked.filter(ahkina_conversation_id=conversation_id)
    linked.filter(
        Q(chat_summary_generated_at__isnull=True) | Q(chat_summary_generated_at__lt=generated_at),
    ).update(chat_summary=summary.strip(), chat_summary_generated_at=generated_at)
    return 'ready'


def request_summary_refresh(lead):
    now = timezone.now()
    retry = AhkinaSummaryRetry.objects.filter(lead=lead, expires_at__gt=now).first()
    if retry and retry.retry_at > now:
        raise SummaryPending(ceil((retry.retry_at - now).total_seconds()))
    try:
        outcome = refresh_summary(lead)
    except SummaryPending as pending:
        retry_at = timezone.now() + timezone.timedelta(seconds=pending.retry_after)
        expires_at = max(now + timezone.timedelta(minutes=15), retry_at + timezone.timedelta(minutes=2))
        AhkinaSummaryRetry.objects.get_or_create(
            lead=lead, defaults={'retry_at': retry_at, 'expires_at': expires_at},
        )
        jobs = AhkinaSummaryRetry.objects.filter(lead=lead)
        jobs.filter(expires_at__lte=now).update(retry_at=retry_at, expires_at=expires_at)
        jobs.filter(retry_at__lt=retry_at).update(retry_at=retry_at)
        raise
    AhkinaSummaryRetry.objects.filter(lead=lead).delete()
    return outcome


def retry_pending_summaries(limit):
    now = timezone.now()
    AhkinaSummaryRetry.objects.filter(expires_at__lte=now).delete()
    due = AhkinaSummaryRetry.objects.filter(retry_at__lte=now).order_by('retry_at')
    lead_ids = list(due.values_list('lead_id', flat=True)[:limit])
    for lead_id in lead_ids:
        with transaction.atomic():
            retry = due.select_for_update().filter(lead_id=lead_id).first()
            if retry is None:
                continue
            try:
                refresh_summary(retry.lead)
            except SummaryPending as pending:
                retry.retry_at = timezone.now() + timezone.timedelta(seconds=pending.retry_after)
                retry.save(update_fields=['retry_at'])
                continue
            except AhkinaError:
                logger.warning('Ehkina summary retry failed for lead %s', lead_id)
            retry.delete()
    return len(lead_ids)

def refresh_terminal_summary(lead):
    if configured('SUMMARY'):
        try:
            request_summary_refresh(lead)
        except SummaryPending:
            return True
        except AhkinaError:
            logger.warning('Ehkina summary refresh failed for lead %s', lead.pk)
            return False
    elif lead.ahkina_conversation_id:
        return False
    return True


def sync_report(day):
    data = get_json('REPORTS', params={'date': day.isoformat()})
    lines = data.get('lines')
    if (data.get('date') != day.isoformat() or data.get('timezone') != 'Asia/Beirut'
            or not isinstance(lines, list) or len(lines) > 500):
        raise AhkinaError('Ehkina returned an invalid daily report.')
    if data.get('complete') is not True:
        raise AhkinaError('Ehkina has not finalized this Beirut report day yet.')
    rows = []
    seen = set()
    for entry in lines:
        if not isinstance(entry, dict):
            raise AhkinaError('Ehkina returned an invalid report line.')
        line = entry.get('whatsapp_line')
        reply_metrics = entry.get('first_agent_reply_seconds')
        if not isinstance(line, str) or not line or len(line) > 250 or line in seen or not isinstance(reply_metrics, dict):
            raise AhkinaError('Ehkina returned an invalid report line.')
        seen.add(line)
        for group, label, key, unit in REPORT_METRICS:
            source = reply_metrics if key in ('median', 'average', 'replied') else entry
            if key not in source:
                raise AhkinaError(f'Ehkina omitted the report metric {key}.')
            value = source[key]
            unavailable = value is None and unit == 'seconds' and reply_metrics.get('replied') == 0
            numeric = type(value) is int or (unit == 'seconds' and type(value) is float)
            if not unavailable and (not numeric or not 0 <= value < float('inf')):
                raise AhkinaError(f'Ehkina returned an invalid value for the report metric {key}.')
            rows.append({
                'report': group, 'label': label, 'value': '—' if unavailable else str(value),
                'unit': '' if unavailable else unit, 'channel': 'WhatsApp', 'line': line,
            })
    return AhkinaDailyReport.objects.update_or_create(date=day, defaults={'metrics': rows})[0]
