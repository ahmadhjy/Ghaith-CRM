"""Transport for Ghaith's proposed Ahkina summary and daily reports contract."""

import logging
import os
from datetime import datetime
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from display.models import AhkinaDailyReport, Lead

logger = logging.getLogger(__name__)


class AhkinaError(Exception):
    pass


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


def get_json(resource, params):
    if not configured(resource):
        raise AhkinaError('Ahkina access is not configured.')
    url = config(resource + '_URL')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise AhkinaError('Configure an HTTPS Ahkina endpoint.')
    try:
        with requests.get(
            url,
            params=params,
            headers={'Authorization': f'Bearer {config("API_TOKEN")}', 'Accept': 'application/json'},
            timeout=(3, 8),
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise AhkinaError('Ahkina could not complete the request.')
            result = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise AhkinaError('Could not read the response from Ahkina.') from exc
    if not isinstance(result, dict):
        raise AhkinaError('Ahkina returned an unexpected response.')
    return result


def refresh_summary(lead):
    conversation_id = lead.ahkina_conversation_id
    if not conversation_id:
        raise AhkinaError('This lead is not linked to Ahkina.')
    data = get_json('SUMMARY', {'conversation_id': conversation_id})
    summary = data.get('summary')
    if (data.get('conversation_id') != conversation_id or not isinstance(summary, str)
            or not summary.strip() or len(summary) > 50_000):
        raise AhkinaError('Ahkina did not return a usable summary for this conversation.')
    try:
        generated_at = timestamp(data.get('generated_at'))
    except ValueError as exc:
        raise AhkinaError('Ahkina did not include a valid summary timestamp.') from exc
    if generated_at > timezone.now() + timezone.timedelta(minutes=5):
        raise AhkinaError('Ahkina returned a summary timestamp in the future.')
    Lead.objects.filter(pk=lead.pk, ahkina_conversation_id=conversation_id).filter(
        Q(chat_summary_generated_at__isnull=True) | Q(chat_summary_generated_at__lt=generated_at),
    ).update(chat_summary=summary.strip(), chat_summary_generated_at=generated_at)

def refresh_terminal_summary(lead):
    if configured('SUMMARY'):
        try:
            refresh_summary(lead)
        except AhkinaError:
            logger.warning('Ahkina summary refresh failed for lead %s', lead.pk)
            return False
    elif lead.ahkina_conversation_id:
        return False
    return True


def sync_report(day):
    data = get_json('REPORTS', {'date': day.isoformat(), 'timezone': 'Asia/Beirut'})
    metrics = data.get('metrics')
    if data.get('date') != day.isoformat() or not isinstance(metrics, list) or len(metrics) > 5000:
        raise AhkinaError('Ahkina returned an invalid daily report.')
    rows = []
    for metric in metrics:
        if not isinstance(metric, dict):
            raise AhkinaError('Ahkina returned an invalid report metric.')
        row = {}
        for field in ('report', 'label', 'value', 'unit', 'channel', 'line'):
            value = metric.get(field, '')
            if not isinstance(value, str) or len(value) > 250 or (field in ('report', 'label', 'value') and not value.strip()):
                raise AhkinaError('Ahkina returned an invalid report metric.')
            row[field] = value
        rows.append(row)
    return AhkinaDailyReport.objects.update_or_create(date=day, defaults={'metrics': rows})[0]
