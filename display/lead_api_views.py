"""JSON API views for WhatsApp AI dashboard → CRM lead synchronization."""

from __future__ import annotations

import html
from datetime import datetime

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from display.api_utils import (
    auth_or_401,
    json_error,
    parse_json_body,
    sync_paused_response,
    webhook_secret_or_401,
)
from display.constants import DEPARTMENT_DEFINITIONS, LEAD_STATUS_API_LABELS
from display.models import CrmNotification, Department, Lead
from display.lead_errors import LeadSyncError
from display.services.lead_sync import (
    create_or_update_lead_from_dashboard,
    serialize_lead,
    update_lead_from_dashboard,
)


@csrf_exempt
@require_http_methods(["GET"])
def api_list_departments(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    departments = Department.objects.filter(is_active=True).order_by("sort_order", "name")
    data = [
        {
            "code": dept.code,
            "name": dept.name,
            "users": [
                {
                    "id": profile.user_id,
                    "username": profile.user.username,
                    "full_name": profile.user.get_full_name().strip() or profile.user.username,
                    "receives_lead_assignments": profile.receives_lead_assignments,
                }
                for profile in dept.users.select_related("user").filter(user__is_active=True)
            ],
        }
        for dept in departments
    ]
    return JsonResponse(
        {
            "departments": data,
            "status_values": [
                {"value": value, "label": LEAD_STATUS_API_LABELS[value]}
                for value in sorted(LEAD_STATUS_API_LABELS)
            ],
        },
        status=200,
    )


@csrf_exempt
@require_http_methods(["GET"])
def api_list_lead_stages(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized
    return JsonResponse(
        {
            "stages": [
                {"value": value, "label": label}
                for value, label in LEAD_STATUS_API_LABELS.items()
            ]
        },
        status=200,
    )


@csrf_exempt
@require_http_methods(["POST"])
def api_sync_lead(request):
    """
    Create or update a CRM lead from the WhatsApp AI dashboard.

  Scope: Lead model only. Does not create tasks, orders, or other entities.
    """
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    paused = sync_paused_response()
    if paused is not None:
        return paused

    data, err = parse_json_body(request)
    if err:
        return err

    try:
        lead, created = create_or_update_lead_from_dashboard(data)
    except LeadSyncError as exc:
        return json_error(exc.message, code=exc.code, extra=exc.details or None)

    return JsonResponse(serialize_lead(lead), status=201 if created else 200)


@csrf_exempt
def api_lead_detail(request, lead_id: int):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    if request.method in ("PATCH", "PUT"):
        paused = sync_paused_response()
        if paused is not None:
            return paused

    lead = get_object_or_404(Lead, pk=lead_id)
    if request.method == "GET":
        return JsonResponse(serialize_lead(lead), status=200)

    if request.method in ("PATCH", "PUT"):
        data, err = parse_json_body(request)
        if err:
            return err
        try:
            lead = update_lead_from_dashboard(lead, data)
        except LeadSyncError as exc:
            return json_error(exc.message, code=exc.code, extra=exc.details or None)
        return JsonResponse(serialize_lead(lead), status=200)

    return json_error("Method not allowed", status=405, code="METHOD_NOT_ALLOWED")


@csrf_exempt
@require_http_methods(["POST", "PATCH", "PUT"])
def api_qualify_lead(request, lead_id: int):
    """CRM Step 2 — qualification."""
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    paused = sync_paused_response()
    if paused is not None:
        return paused

    lead = get_object_or_404(Lead, pk=lead_id)
    data, err = parse_json_body(request)
    if err:
        return err
    try:
        lead = update_lead_from_dashboard(lead, data)
    except LeadSyncError as exc:
        return json_error(exc.message, code=exc.code, extra=exc.details or None)
    return JsonResponse(serialize_lead(lead), status=200)


@csrf_exempt
@require_http_methods(["POST", "PATCH", "PUT"])
def api_close_deal(request, lead_id: int):
    """CRM Step 4 — close deal (sold / lost / postponed)."""
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    paused = sync_paused_response()
    if paused is not None:
        return paused

    lead = get_object_or_404(Lead, pk=lead_id)
    data, err = parse_json_body(request)
    if err:
        return err
    try:
        lead = update_lead_from_dashboard(lead, data)
    except LeadSyncError as exc:
        return json_error(exc.message, code=exc.code, extra=exc.details or None)
    return JsonResponse(serialize_lead(lead), status=200)


@csrf_exempt
@require_http_methods(["GET"])
def api_get_lead(request, lead_id: int):
    return api_lead_detail(request, lead_id)


@csrf_exempt
@require_http_methods(["PATCH", "PUT"])
def api_update_lead(request, lead_id: int):
    return api_lead_detail(request, lead_id)


@csrf_exempt
@require_http_methods(["GET"])
def api_search_leads(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    phone = (request.GET.get("phone") or "").strip()
    external_id = (request.GET.get("external_id") or "").strip()
    if not phone and not external_id:
        return json_error(
            "phone or external_id query parameter is required",
            code="MISSING_FIELDS",
        )

    qs = Lead.objects.all().order_by("-created_at")
    if external_id:
        qs = qs.filter(external_id=external_id)
    if phone:
        qs = qs.filter(phone__icontains=phone)

    return JsonResponse({"results": [serialize_lead(lead) for lead in qs[:50]]}, status=200)


# --- Backward-compatible contact endpoints (Lead-only) ---


@csrf_exempt
@require_http_methods(["POST"])
def api_create_contact(request):
    """Legacy alias for POST /api/leads/."""
    return api_sync_lead(request)


@csrf_exempt
@require_http_methods(["GET"])
def api_search_contact_by_phone(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized
    return api_search_leads(request)


@csrf_exempt
@require_http_methods(["GET"])
def api_get_contact_by_phone(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    phone = (request.GET.get("phone") or "").strip()
    if not phone:
        return json_error("phone query parameter is required", code="MISSING_FIELDS")

    lead = Lead.objects.filter(phone=phone).order_by("-created_at").first()
    if not lead:
        return json_error(f"No contact found for phone {phone}", status=404, code="CONTACT_NOT_FOUND")
    return JsonResponse(serialize_lead(lead), status=200)


@csrf_exempt
@require_http_methods(["GET"])
def api_list_destinations(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    from display.destinations import sync_catalog_destinations_to_crm
    from display.models import Destination

    sync_catalog_destinations_to_crm()
    from catalog.models import Destination as CatalogDestination

    active_names = CatalogDestination.objects.filter(is_active=True).values('name')
    destinations = Destination.objects.filter(name__in=active_names).order_by("name")
    data = [{"id": d.id, "name": d.name} for d in destinations]
    return JsonResponse({"destinations": data}, status=200)


@csrf_exempt
@require_http_methods(["GET"])
def api_list_departures(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    codes = (
        Lead.objects.exclude(country_code__isnull=True)
        .exclude(country_code__exact="")
        .values_list("country_code", flat=True)
        .distinct()
    )
    return JsonResponse({"departures": [{"code": code} for code in codes]}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
def api_create_followup(request, lead_id: int):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    paused = sync_paused_response()
    if paused is not None:
        return paused

    lead = get_object_or_404(Lead, pk=lead_id)
    data, err = parse_json_body(request)
    if err:
        return err

    follow_up_date_str = data.get("follow_up_date")
    if not follow_up_date_str:
        return json_error("follow_up_date is required", code="MISSING_FIELDS")

    try:
        follow_up_date = datetime.fromisoformat(follow_up_date_str).date()
    except (TypeError, ValueError):
        return json_error("follow_up_date must be an ISO date string", code="INVALID_DATE")

    lead.follow_up = follow_up_date
    if data.get("notes"):
        existing_notes = (lead.date_notes or "").strip()
        new_note = data["notes"]
        lead.date_notes = f"{existing_notes}\n{new_note}" if existing_notes else new_note
    lead.status = "followup"
    lead.save()

    if data.get("create_calendar_event"):
        try:
            from dashboard.models import Event

            Event.objects.create(
                user=lead.assigned_to,
                title=f"Follow-up: {lead.name}",
                description=f"API follow-up for lead: {lead.name} - {lead.destination or 'No destination'}",
                when=lead.follow_up,
                event_type="invoice",
            )
        except Exception:
            pass

    return JsonResponse(
        {
            "id": lead.id,
            "follow_up_date": str(lead.follow_up),
            "status": lead.status,
        },
        status=200,
    )


@csrf_exempt
@require_http_methods(["POST"])
def api_create_crm_notification(request):
    unauthorized = auth_or_401(request)
    if unauthorized:
        return unauthorized

    paused = sync_paused_response()
    if paused is not None:
        return paused

    data, err = parse_json_body(request)
    if err:
        return err

    phone = (data.get("phone") or "").strip()
    if not phone:
        return json_error("phone is required", code="MISSING_FIELDS")

    lead = None
    lead_id = data.get("lead_id")
    if lead_id:
        lead = Lead.objects.filter(pk=lead_id).first()
    if not lead:
        lead = Lead.objects.filter(phone=phone).order_by("-created_at").first()

    notification = CrmNotification.objects.create(
        lead=lead,
        phone=phone,
        summary_section=(data.get("summary_section") or data.get("chat_summary") or ""),
        department=(data.get("department") or ""),
        channel=(data.get("channel") or ""),
        metadata=data.get("metadata"),
    )

    return JsonResponse(
        {
            "id": notification.id,
            "lead_id": lead.id if lead else None,
            "created_at": notification.created_at.isoformat(),
        },
        status=201,
    )


@csrf_exempt
@require_http_methods(["POST"])
def api_sophia_sold_webhook(request):
    """Sophia → CRM real-time Sold notification (docs/WHATSAPP_SOPHIA_SYNC_API.md §7).

    Auth via ``X-Webhook-Secret``. Idempotent: re-sending the same Sold event is a
    no-op. The body is a chat object; ``status`` is forced to ``sold``.
    """
    from display.services.sophia_sync import apply_sophia_chat

    unauthorized = webhook_secret_or_401(request)
    if unauthorized:
        return unauthorized

    paused = sync_paused_response()
    if paused is not None:
        return paused

    data, err = parse_json_body(request)
    if err:
        return err

    payload = dict(data or {})
    payload["status"] = "sold"
    try:
        result = apply_sophia_chat(payload, source="webhook")
    except LeadSyncError as exc:
        return json_error(exc.message, code=exc.code, extra=exc.details or None)

    lead = result["lead"]
    return JsonResponse(
        {"ok": True, "lead_id": lead.id if lead else None, "created": result["created"]},
        status=200,
    )


def _sophia_sync_page_html(result=None):
    from display.services.sophia_control import paused_result, sophia_sync_enabled

    paused = not sophia_sync_enabled()
    if paused:
        result = paused_result()
    error = (result or {}).get("error") or ""
    ok = bool(result and result.get("ok"))
    configured = bool(result and result.get("configured"))
    description = (
        "Scheduled pulls, manual imports, and Sold webhooks are disabled. "
        "Existing CRM records and the last sync timestamp are preserved."
        if paused else
        "Pulls chats whose status changed since the last 07:00 Asia/Beirut (or the last full sync)."
    )
    webhook_note = (
        "Sold webhooks are also paused; incoming events are not applied."
        if paused else
        "Sold chats can also be pushed immediately by Sophia when the label becomes Sold."
    )
    banner = ""
    if result is not None:
        color = "#065f46" if ok else "#991b1b"
        bg = "#ecfdf5" if ok else "#fef2f2"
        title = "Sync paused" if paused else ("Sync finished" if ok else "Sync failed")
        detail = html.escape(str(error or result.get("summary") or ""))
        extra = ""
        if result.get("warnings"):
            extra += "<p>" + "<br>".join(html.escape(str(w)) for w in result["warnings"]) + "</p>"
        if result.get("error_details"):
            extra += "<p>" + "<br>".join(html.escape(str(w)) for w in result["error_details"][:20]) + "</p>"
        banner = (
            f'<div style="background:{bg};color:{color};padding:.9rem 1rem;border-radius:8px;margin:1rem 0">'
            f"<strong>{title}</strong>"
            f"<p style='margin:.4rem 0 0;white-space:pre-wrap'>{detail}</p>{extra}</div>"
        )
        if result.get("debug"):
            banner += (
                "<p class='hint'>Config: configured="
                f"{str(configured).lower()} cms_prefix="
                f"{str(result['debug'].get('base_has_cms_prefix')).lower()}</p>"
            )
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Sophia sync</title>
<style>body{{font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;padding:0 1rem}}
label{{display:block;margin:1rem 0 .35rem;font-size:.9rem;color:#334155}}
input{{width:100%;padding:.45rem .6rem;font-size:1rem;box-sizing:border-box}}
button{{font-size:1rem;padding:.6rem 1.2rem;cursor:pointer;margin-top:1rem}}
.hint{{color:#64748b;font-size:.85rem}}</style></head>
<body>
<h1>Sophia WhatsApp sync</h1>
{banner}
<p>{description}</p>
<form method="post">
<label for="assigned_agent">Only this agent id (optional, for a test import)</label>
<input id="assigned_agent" name="assigned_agent" type="text" placeholder="paste Sophia agent id">
<p class="hint">Leave blank to import every changed chat. An agent-only run does not move the watermark.</p>
<button type="submit"{' disabled aria-disabled="true"' if paused else ''}>{'Sync paused' if paused else 'Sync now'}</button>
</form>
<p class="hint" style="margin-top:1.5rem">{webhook_note}
<code>/api/whatsapp/sync/sold/</code></p>
</body></html>"""


@csrf_exempt
@require_http_methods(["GET", "POST"])
def api_sophia_pull_now(request):
    """Manually run the Sophia daily pull (same job as 07:00).

    Auth: logged-in CRM user, or ``X-Webhook-Secret``. GET while logged in shows a
    one-click form so you can trigger from the browser.
    """
    from django.http import HttpResponse
    from display.api_utils import check_webhook_secret
    from display.services.sophia_pull import run_sophia_pull

    authed = request.user.is_authenticated or check_webhook_secret(request)
    if not authed:
        return json_error("Unauthorized", status=401, code="UNAUTHORIZED")

    accept = request.headers.get("Accept") or ""
    wants_html = request.user.is_authenticated and "application/json" not in accept

    if request.method == "GET" and request.user.is_authenticated and request.GET.get("run") != "1":
        return HttpResponse(_sophia_sync_page_html(), content_type="text/html")

    paused = sync_paused_response()
    if paused is not None:
        if wants_html:
            return HttpResponse(_sophia_sync_page_html(), content_type="text/html", status=503)
        return paused

    result = run_sophia_pull(
        since=request.GET.get("since") or request.POST.get("since") or None,
        dry_run=(request.GET.get("dry_run") or request.POST.get("dry_run")) == "1",
        assigned_agent=request.GET.get("assigned_agent") or request.POST.get("assigned_agent") or None,
    )
    status = 200 if result.get("configured") else 503
    if result.get("code") == "SOPHIA_PULL_FAILED":
        status = 502
    if wants_html:
        return HttpResponse(_sophia_sync_page_html(result), content_type="text/html", status=status)
    return JsonResponse(result, status=status)


def seed_departments():
    for sort_order, (code, name) in enumerate(DEPARTMENT_DEFINITIONS):
        Department.objects.update_or_create(
            code=code,
            defaults={"name": name, "is_active": True, "sort_order": sort_order},
        )
