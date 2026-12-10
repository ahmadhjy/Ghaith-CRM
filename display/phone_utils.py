import re

from .models import Lead


def digits_only(value):
    return re.sub(r'\D', '', value or '')


def contact_phone_key(country_code, phone):
    """Full international digits for identity matching across CRM records."""
    raw = (phone or '').strip()
    number = digits_only(raw)
    if not number:
        return ''
    if raw.startswith('00'):
        number = number[2:]
    elif not raw.startswith('+'):
        country = digits_only(country_code).removeprefix('00')
        if not country:
            return ''
        if not number.startswith(country) or len(number) - len(country) < 7:
            number = country + number.lstrip('0')
    # Older CRM entries sometimes retained Lebanon's domestic trunk prefix.
    if number.startswith('9610'):
        number = '961' + number[4:]
    return number if 7 <= len(number) <= 15 and not number.startswith('0') else ''


def build_full_phone(country_code, phone):
    phone = (phone or '').strip()
    country_code = (country_code or '').strip()
    if not phone:
        return ''
    if phone.startswith('+'):
        return phone
    if country_code:
        return f"{country_code}{phone}"
    return phone


def local_phone_part(country_code, stored_phone):
    """Return the local part of a stored full phone for form display."""
    full = (stored_phone or '').strip()
    cc = (country_code or '').strip()
    if cc and full.startswith(cc):
        return full[len(cc):]
    cc_digits = digits_only(cc)
    full_digits = digits_only(full)
    if cc_digits and full_digits.startswith(cc_digits):
        return full_digits[len(cc_digits):]
    return full


def find_duplicate_leads(country_code, phone, exclude_pk=None):
    """
    Find leads that share the same phone number, tolerating format differences
    (+961…, 961…, local-only, etc.).
    """
    raw = (phone or '').strip()
    if raw.startswith('+'):
        local_digits = digits_only(local_phone_part(country_code, raw))
    else:
        local_digits = digits_only(raw)
    full_digits = digits_only(build_full_phone(country_code, phone))

    if not local_digits:
        return []

    qs = Lead.objects.all()
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)

    duplicates = []
    seen = set()
    for lead in qs:
        lead_digits = digits_only(lead.phone)
        if not lead_digits:
            continue
        matched = False
        if full_digits and lead_digits == full_digits:
            matched = True
        elif len(local_digits) >= 7 and (
            lead_digits == local_digits or lead_digits.endswith(local_digits)
        ):
            matched = True
        if matched and lead.pk not in seen:
            duplicates.append(lead)
            seen.add(lead.pk)
    return duplicates
