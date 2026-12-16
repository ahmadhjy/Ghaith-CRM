from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
import os

from .models import (
    Task, LeadTask, Attachment, Service, Payment, TaskAttachment,
    Supplier, ClientMediaUploadLink, ClientMediaFile,
)
from .forms import (
    TaskForm, LeadTaskForm, OrderStatusForm, PaymentForm, AttachmentForm, ServiceForm,
    TaskAttachmentForm, SupplierForm,
)
from django.utils import timezone
from django.http import JsonResponse, HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.forms import inlineformset_factory, formset_factory
from django.utils.dateparse import parse_datetime
from django.db import transaction
from django.db.models import F, Q
from django.views.decorators.http import require_GET, require_POST
from collections import Counter
from reportlab.pdfgen import canvas
from django.http import HttpResponse
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Image
from reportlab.lib.utils import ImageReader
from reportlab.lib import colors
from django.http import HttpResponse
from datetime import datetime  # Make sure this line is included
from dashboard.models import Event
from .constants import get_supplier_choices, get_service_choices, effective_service_net, parse_money, service_has_issue_override
from .calendar_sync import sync_payment_event, sync_service_event
from .invoice_save import record_cancellation_refund, save_invoice_from_post
from .datetime_safety import get_leadtask_for_edit, services_for_leadtask
from django.db.models.signals import post_save
from django.dispatch import receiver
from reportlab.lib.units import inch 
# TASK
# @ user


@login_required(login_url="/login/")
def display_current_tasks(request):
    status_choices = Task.STATUS_CHOICES
    selected_status = request.GET.get('status', '')  # Get selected status from query parameters
    search_query = request.GET.get('search', '')  # Get search query from query parameters

    # Filter by status
    tasks = Task.objects.filter(assigned_to=request.user)
    if selected_status:
        tasks = tasks.filter(status=selected_status)

    # Smart Search
    if search_query:
        tasks = tasks.filter(
            Q(title__icontains=search_query) |
            Q(details__icontains=search_query)
        )

    # Calculate counts for each status
    status_counts = dict(Counter(tasks.values_list('status', flat=True)))

    return render(request, 'display_task.html', {'data': tasks, 'status_choices': status_choices, 'selected_status': selected_status, 'status_counts': status_counts})


# display expired tasks
@login_required(login_url="/login/")
def expired_tasks(request):
    status_choices = Task.STATUS_CHOICES
    selected_status = request.GET.get('status', '')  # Get selected status from query parameters
    search_query = request.GET.get('search', '')  # Get search query from query parameters
    expired_tasks = Task.objects.filter(due_time__lt=timezone.now(), assigned_to=request.user)

    # Filter by status
    tasks = Task.objects.filter(assigned_to=request.user)
    if selected_status:
        tasks = tasks.filter(status=selected_status)

    # Smart Search
    if search_query:
        tasks = tasks.filter(
            Q(title__icontains=search_query) |
            Q(details__icontains=search_query)
        )

    # Calculate counts for each status
    status_counts = dict(Counter(tasks.values_list('status', flat=True)))

    return render(request, 'expired_tasks.html', { 'status_choices': status_choices, 'selected_status': selected_status, 'status_counts': status_counts,'expired_tasks': expired_tasks})

# display done tasks
@login_required(login_url="/login/")
def display_done_tasks(request):
    data = Task.objects.filter(assigned_to=request.user, status='done')
    return render(request, 'done_tasks.html', {'data': data})


@login_required(login_url="/login/")
def edit_task(request, pk):
    task = get_object_or_404(Task, pk=pk)  # Ensures the task exists
    if request.method == 'POST':
        form = TaskForm(request.POST, request.FILES, instance=task)  # Ensure you handle file uploads if your task form includes file fields
        if form.is_valid():
            form.save()
            return redirect('current tasks')  # Redirect to the list of current tasks
    else:
        form = TaskForm(instance=task)

    # Fetch attachments using the related_name from the TaskAttachment model
    # Make sure the related_name is set to something like 'task_attachments' in the TaskAttachment model
    attachments = task.task_attachments.all()  

    return render(request, 'edit_task.html', {
        'form': form,
        'task': task,
        'attachments': attachments  # Pass attachments to the template
    })


@login_required
def add_task_attachment(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if request.method == 'POST':
        form = TaskAttachmentForm(request.POST, request.FILES)
        if form.is_valid():
            attachment = form.save(commit=False)
            attachment.task = task
            attachment.save()
            return redirect('edit_task', pk=pk)
        else:
            # If form is not valid, render the page with the form errors
            return render(request, 'add_task_attachment.html', {'form': form, 'pk': pk})
    else:
        form = TaskAttachmentForm()
    return render(request, 'add_task_attachment.html', {'form': form, 'pk': pk})



@login_required(login_url="/login/")
def delete_task_attachment(request, attachment_id, pk):
    attachment = get_object_or_404(TaskAttachment, pk=attachment_id)
    if attachment:
        attachment.delete()
    return redirect('edit_task', pk=pk)

# create task by user
@login_required(login_url="/login")
def input_task(request):
    if request.method == 'POST':
        form = TaskForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('current tasks')
    else:
        form = TaskForm()
    return render(request, 'input_task.html', {'form': form})


# LEAD TASK : do not give access of creation to anyone
# auto create of lead task

@login_required(login_url="/login/")
def delete_service(request, pk):
    service = Service.objects.get(pk=pk)
    leadid = service.leadtask.pk
    service.delete()
    return redirect('edit_lead_tasks', leadid)



def service_form(request):
    services = Service.objects.all()
    instance = LeadTask.objects.get(pk=2)
    
    if request.method == 'POST':
        form = ServiceForm(request.POST)
        if form.is_valid():
            new = form.save(commit=False)
            new.leadtask = instance
            new.save()
            return redirect('service_form')
    else:
        form = ServiceForm()
    
    return render(request, 'service_form.html', {'form': form, 'services': services})


@login_required(login_url="/login/")
def update_service(request, pk):
    """Full update of a service (all fields). Used by the Edit service form on edit leadtask page."""
    service = get_object_or_404(Service, pk=pk)
    leadtask_id = service.leadtask_id
    if request.method == 'POST':
        form = ServiceForm(request.POST, instance=service)
        if form.is_valid():
            saved = form.save()
            sync_service_event(saved)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'status': 'success',
                    'service': {
                        'id': saved.pk,
                        'service_name': saved.service_name,
                        'supplier': saved.supplier,
                        'details': saved.details,
                        'net': saved.net,
                        'issue_price': saved.issue_price,
                        'selling': saved.selling,
                        'due_time': saved.due_time.strftime('%Y-%m-%dT%H:%M') if saved.due_time else '',
                        'voucher_id': saved.voucher_id,
                        'is_checked': saved.is_checked,
                        'send_to_client': saved.send_to_client,
                    },
                })
        elif request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)
        # Always redirect back; checkbox can be toggled via AJAX elsewhere
        return redirect('edit_lead_tasks', pk=leadtask_id)
    # GET: show edit form (handled by inline edit on page)
    return redirect('edit_lead_tasks', pk=leadtask_id)


@login_required(login_url="/login/")
def update_payment(request, pk):
    payment = get_object_or_404(Payment, pk=pk)
    leadtask = payment.leadtask.pk
    if request.method == 'POST':
        if 'amount' in request.POST or 'date' in request.POST:
            raw_amount = (request.POST.get('amount') or '').strip()
            raw_date = (request.POST.get('date') or '').strip()
            try:
                amount = int(float(raw_amount))
            except (TypeError, ValueError):
                amount = None
            if amount is None or amount < 0:
                messages.error(request, 'Enter a valid payment amount.')
            else:
                payment.amount = amount
                if raw_date:
                    try:
                        naive = datetime.strptime(raw_date, '%Y-%m-%d')
                        if payment.date:
                            naive = naive.replace(
                                hour=payment.date.hour,
                                minute=payment.date.minute,
                                second=payment.date.second,
                            )
                        payment.date = timezone.make_aware(naive) if timezone.is_naive(naive) else naive
                    except ValueError:
                        messages.error(request, 'Enter a valid payment date.')
                        next_url = request.GET.get('next')
                        if next_url:
                            return redirect(next_url)
                        return redirect('edit_lead_tasks', leadtask)
                payment.save(update_fields=['amount', 'date'])
                sync_payment_event(payment)
        else:
            payment.is_checked = request.POST.get('payment_checked', 'off') == 'on'
            payment.save(update_fields=['is_checked'])
            sync_payment_event(payment)
        next_url = request.GET.get('next')
        if next_url:
            return redirect(next_url)
        return redirect('edit_lead_tasks', leadtask)
    next_url = request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('edit_lead_tasks', leadtask)


def delete_payment(request, pk):
    payment = Payment.objects.get(pk=pk)
    leadtask = payment.leadtask.pk
    payment.delete()
    return redirect('edit_lead_tasks', leadtask)  # Redirect to the main page

#
# def update_service(request, pk):
 #   service = Service.objects.get(pk=pk)
 #   leadid = service.leadtask
 #   form = ServiceForm(request.POST or None, instance=service)
 #   if form.is_valid():
 #       # Explicitly handle the checkbox
 #       service.is_checked = request.POST.get('is_checked', '') == 'on'
 #       service.save()
 #       return HttpResponseRedirect(request.META.get('HTTP_REFERER'))
 #   return redirect('edit_lead_tasks', leadid)
 #

def create_event_for_service(service):
    sync_service_event(service)



@login_required(login_url="/login/")
@require_POST
def save_all_services(request, leadid):
    """Update existing services from service_<pk>_* and create new ones from service_name[], etc. So 'Submit Services' saves edits and new rows."""
    leadtask = get_object_or_404(LeadTask, pk=leadid)
    prefix = 'service_'
    # Collect existing service IDs we have in POST (from hidden or visible inputs)
    seen_ids = set()
    for key in request.POST:
        if key.startswith(prefix) and '_' in key[len(prefix):]:
            sid = key[len(prefix):].split('_')[0]
            if sid.isdigit():
                seen_ids.add(int(sid))
    for pk in seen_ids:
        try:
            service = Service.objects.get(pk=pk, leadtask=leadtask)
        except Service.DoesNotExist:
            continue
        form = ServiceForm({
            'service_name': request.POST.get('service_%s_service_name' % pk, ''),
            'supplier': request.POST.get('service_%s_supplier' % pk, ''),
            'details': request.POST.get('service_%s_details' % pk, ''),
            'net': request.POST.get('service_%s_net' % pk, ''),
            'selling': request.POST.get('service_%s_selling' % pk, ''),
            'due_time': request.POST.get('service_%s_due_time' % pk) or None,
            'voucher_id': request.POST.get('service_%s_voucher_id' % pk, ''),
            'issue_price': request.POST.get('service_%s_issue_price' % pk, ''),
            'is_checked': request.POST.get('service_%s_is_checked' % pk) == 'on',
            'send_to_client': request.POST.get('service_%s_send_to_client' % pk) == 'on',
        }, instance=service)
        if form.is_valid():
            saved = form.save()
            sync_service_event(saved)
    # New rows: service_name[], supplier[], ...
    names = request.POST.getlist('service_name[]')
    suppliers = request.POST.getlist('supplier[]')
    details = request.POST.getlist('details[]')
    nets = request.POST.getlist('net[]')
    sellings = request.POST.getlist('selling[]')
    due_times = request.POST.getlist('due_time[]')
    voucher_ids = request.POST.getlist('voucher_id[]')
    send_to_clients = request.POST.getlist('send_to_client[]')
    new_services = []
    for i in range(len(names)):
        form = ServiceForm({
            'service_name': names[i] if i < len(names) else '',
            'supplier': suppliers[i] if i < len(suppliers) else '',
            'details': details[i] if i < len(details) else '',
            'net': nets[i] if i < len(nets) else '',
            'selling': sellings[i] if i < len(sellings) else '',
            'due_time': due_times[i] if i < len(due_times) else None,
            'voucher_id': voucher_ids[i] if i < len(voucher_ids) else '',
            'send_to_client': (send_to_clients[i] if i < len(send_to_clients) else '') == 'on',
        })
        if form.is_valid():
            service = form.save(commit=False)
            service.leadtask = leadtask
            new_services.append(service)
    if new_services:
        Service.objects.bulk_create(new_services)
        for service in new_services:
            create_event_for_service(service)
    return redirect('edit_lead_tasks', leadid)


@require_POST
def add_multiple_services(request, leadid):
    leadtask = get_object_or_404(LeadTask, pk=leadid)
    services_data = zip(
        request.POST.getlist('service_name[]'),
        request.POST.getlist('supplier[]'),
        request.POST.getlist('details[]'),
        request.POST.getlist('net[]'),
        request.POST.getlist('selling[]'),
        request.POST.getlist('due_time[]'),
        request.POST.getlist('voucher_id[]')
    )

    services = []
    for data in services_data:
        form = ServiceForm({
            'leadtask': leadid,
            'service_name': data[0],
            'supplier': data[1],
            'details': data[2],
            'net': data[3],
            'selling': data[4],
            'due_time': data[5],
            'voucher_id': data[6],
        })
        if form.is_valid():
            service = form.save(commit=False)
            service.leadtask = leadtask
            services.append(service)

    Service.objects.bulk_create(services)
    for service in services:
        create_event_for_service(service)  # Manually trigger what the signal would do

    return redirect('edit_lead_tasks', leadid)

@require_POST
def update_checked_status(request, service_id):
    service = Service.objects.get(pk=service_id)
    service.is_checked = request.POST.get('is_checked', 'off') == 'on'
    service.save()
    return JsonResponse({'status': 'success'}, status=200)


@login_required(login_url="/login/")
@require_POST
def update_send_to_client(request, service_id):
    service = get_object_or_404(Service, pk=service_id)
    service.send_to_client = request.POST.get('send_to_client', 'off') == 'on'
    service.save()
    return JsonResponse({'status': 'success'}, status=200)


@login_required(login_url="/login/")
@require_POST
def create_supplier(request):
    form = SupplierForm(request.POST)
    if form.is_valid():
        supplier = form.save()
        return JsonResponse({
            'status': 'success',
            'name': supplier.name,
            'is_active': supplier.is_active,
        })
    return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)

# views.py
from django.utils import timezone
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST
from .models import Service


@login_required(login_url="/login/")
def purchased_services(request):
    """Legacy URL — issued services live on the Purchases page."""
    params = {}
    legacy = request.GET.get('filter', '').strip()
    if legacy == 'unpaid':
        params['issued'] = 'unissued'
    elif legacy == 'overdue':
        params['overdue'] = 'on'
    elif legacy in ('paid', 'processed', 'unprocessed'):
        params['issued'] = 'issued'
    else:
        params['issued'] = 'issued'
    if request.GET.get('show_cancelled') == 'on':
        params['show_cancelled'] = 'on'
    query = '&'.join(f'{k}={v}' for k, v in params.items())
    return redirect(f"{reverse('supplier_payments_list')}?{query}")


@login_required
@require_POST
def mark_service_processed(request, pk):
    service = get_object_or_404(Service, pk=pk)
    service.processed = (
        service.is_checked and request.POST.get('processed') == 'on'
    )
    service.save(update_fields=['processed'])
    next_url = request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('supplier_payments_list')


@login_required(login_url='/login/')
@require_POST
def service_mark_done(request, pk):
    """Toggle issued status and sync the linked calendar event."""
    service = get_object_or_404(Service, pk=pk)
    service.is_checked = request.POST.get('is_checked') == 'on'
    if not service.is_checked:
        service.processed = False
    service.save(update_fields=['is_checked', 'processed'])
    try:
        event = service.calendar_event
        event.done = service.is_checked
        event.save()
    except Exception:
        pass  # No linked calendar event
    next_url = request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('supplier_payments_list')


def _redirect_after_leadtask_save(request, pk):
    dest = (request.POST.get("leave_after_save") or "").strip()
    if dest and url_has_allowed_host_and_scheme(
        dest,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(dest)
    return redirect('edit_lead_tasks', pk)


@login_required(login_url="/login/")
def edit_lead_task(request, pk):
    instance = get_leadtask_for_edit(pk)
    services = services_for_leadtask(instance)
    lead_task_payments = Payment.objects.filter(leadtask=instance)
    attachments = Attachment.objects.filter(parentleadtask=instance)

    if request.method == 'POST':
        updated, form = save_invoice_from_post(request, instance)
        if updated:
            from .invoice_save import sync_accounting_after_crm_invoice_save
            sync_accounting_after_crm_invoice_save(updated)
            return _redirect_after_leadtask_save(request, pk)
    else:
        form = LeadTaskForm(instance=instance)

    supplier_choices = get_supplier_choices()
    service_choices = get_service_choices()
    predefined_supplier_values = [v for v, _ in supplier_choices]
    predefined_service_values = [v for v, _ in service_choices]
    services_total = services.count()
    services_issued = services.filter(is_checked=True).count()
    services_list = list(services)
    # Profit uses the booking net only (issue price excluded).
    total_net = sum(parse_money(s.net) for s in services_list)
    total_selling = parse_money(instance.lead.selling_price)
    total_profit = total_selling - total_net
    # Post-issue profit recalculates using issue prices when they differ from net.
    total_issue_net = sum(parse_money(effective_service_net(s)) for s in services_list)
    has_issue_mismatch = any(service_has_issue_override(s) for s in services_list)
    post_issue_profit = total_selling - total_issue_net
    media_upload_links = ClientMediaUploadLink.objects.filter(leadtask=instance)
    active_media_upload_link = media_upload_links.filter(
        is_active=True,
        submitted_at__isnull=True,
    ).order_by('-created_at').first()
    active_media_upload_url = ''
    if active_media_upload_link:
        active_media_upload_url = request.build_absolute_uri(
            reverse('client_media_upload', kwargs={'token': active_media_upload_link.token}),
        )
    from accounting_bridge.services.invoices import leadtask_accounting_sync_context
    accounting_ctx = leadtask_accounting_sync_context(instance)
    return render(request, 'edit_leadtask.html', {
        'form': form,
        'leadid': pk,
        'lead': instance.lead,
        'services': services,
        'lead_task_payments': lead_task_payments,
        'attachments': attachments,
        'predefined_suppliers': supplier_choices,
        'predefined_supplier_values': predefined_supplier_values,
        'predefined_services': service_choices,
        'predefined_service_values': predefined_service_values,
        'services_total': services_total,
        'services_issued': services_issued,
        'total_net': total_net,
        'total_selling': total_selling,
        'total_profit': total_profit,
        'total_issue_net': total_issue_net,
        'has_issue_mismatch': has_issue_mismatch,
        'post_issue_profit': post_issue_profit,
        'media_upload_links': media_upload_links,
        'active_media_upload_link': active_media_upload_link,
        'active_media_upload_url': active_media_upload_url,
        'supplier_form': SupplierForm(),
        **accounting_ctx,
    })


@login_required(login_url="/login/")
@require_POST
def sync_leadtask_accounting(request, pk):
    from accounting_bridge.permissions import user_is_accountant
    from accounting_bridge.services.invoices import force_sync_crm_leadtask_to_accounting

    if not user_is_accountant(request.user):
        messages.error(request, 'Only main accountant users can sync invoices with accounting.')
        return redirect('edit_lead_tasks', pk)

    leadtask = get_object_or_404(LeadTask, pk=pk)
    if not leadtask.service_set.exists():
        messages.error(request, 'Add at least one service line before syncing with accounting.')
        return redirect('edit_lead_tasks', pk)

    try:
        queue = force_sync_crm_leadtask_to_accounting(leadtask)
    except Exception:
        messages.error(request, 'Could not sync this invoice with accounting. Check server logs.')
        return redirect('edit_lead_tasks', pk)

    if not queue or not queue.sales_invoice_id:
        messages.error(request, 'Accounting sync is disabled or this invoice could not be linked.')
        return redirect('edit_lead_tasks', pk)

    messages.success(
        request,
        f'Invoice synced with accounting ({queue.sales_invoice.invoice_no}). '
        'Future edits to this CRM invoice will update the accounting copy.',
    )
    return redirect('edit_lead_tasks', pk)


@login_required
@require_POST
def update_service_supplier(request, pk):
    """Update only the supplier field of a service. Redirect back to edit leadtask."""
    service = get_object_or_404(Service, pk=pk)
    supplier = (request.POST.get('supplier') or '').strip()
    service.supplier = supplier
    service.save()
    return redirect('edit_lead_tasks', pk=service.leadtask_id)




@login_required
def generate_pdf(request, pk):
    from tasks.models import Attachment
    from tasks.pdf_template import build_internal_invoice_pdf

    lead_task = get_object_or_404(
        LeadTask.objects.select_related('lead', 'assigned_to').prefetch_related('lead__passengers'),
        pk=pk,
    )
    services = Service.objects.filter(leadtask=lead_task).order_by('sort_order', 'pk')
    payments = Payment.objects.filter(leadtask=lead_task).order_by('date')
    attachments = Attachment.objects.filter(parentleadtask=lead_task)

    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Invoice - {lead_task.lead.name}.pdf"'
    return build_internal_invoice_pdf(
        response=response,
        lead_task=lead_task,
        services=services,
        payments=payments,
        attachments=attachments,
    )


@login_required
def generate_client_pdf(request, pk):
    from tasks.pdf_template import build_client_invoice_pdf
    from .datetime_safety import services_for_client_pdf

    lead_task = get_object_or_404(LeadTask, pk=pk)
    services = list(services_for_client_pdf(lead_task))
    payments = Payment.objects.filter(leadtask=lead_task).order_by('date')

    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Client Invoice - {lead_task.lead.name}.pdf"'
    return build_client_invoice_pdf(
        response=response,
        lead_task=lead_task,
        services=services,
        payments=payments,
    )


@login_required(login_url="/login/")
def order_analytics(request):
    """Restricted financial and payment analytics for CRM orders."""
    from display.permissions import user_can_view_management_dashboards

    if not user_can_view_management_dashboards(request.user):
        return HttpResponse(
            "Access restricted. This dashboard is available only to authorized users.",
            status=403,
        )
    from .order_analytics import build_order_analytics_context

    return render(
        request,
        "order_analytics.html",
        build_order_analytics_context(request.GET),
    )


@login_required(login_url="/login/")
def supplier_services_detail(request):
    """Supplier services drill-down from Order Analytics (same access gate)."""
    from display.permissions import user_can_view_management_dashboards

    if not user_can_view_management_dashboards(request.user):
        return HttpResponse(
            "Access restricted. This dashboard is available only to authorized users.",
            status=403,
        )
    from .supplier_services import build_supplier_services_context

    return render(
        request,
        "supplier_services_detail.html",
        build_supplier_services_context(request.GET, user=request.user),
    )


def _parse_filter_date(value):
    try:
        return datetime.strptime((value or '').strip(), '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


def orders_for_user(user):
    orders = LeadTask.objects.all()
    return orders if user.is_staff else orders.filter(assigned_to=user)


@login_required(login_url="/login/")
def current_leadtasks(request):
    status_choices = LeadTask.STATUS_CHOICES
    selected_status = request.GET.get('status', 'default')
    search_query = request.GET.get('search', '')
    travel_date_only = request.GET.get('travel_date_only', '') == 'on'
    assigned_to_me = request.GET.get('assigned_to_me', '') == 'on'
    supplier_filter = request.GET.get('supplier', '').strip()
    sort = request.GET.get('sort', 'newest')
    if sort not in ('newest', 'travel', '-travel'):
        sort = 'newest'
    sold_from = _parse_filter_date(request.GET.get('sold_from'))
    sold_to = _parse_filter_date(request.GET.get('sold_to'))

    visible_orders = orders_for_user(request.user)
    if assigned_to_me and request.user.is_staff:
        visible_orders = visible_orders.filter(assigned_to=request.user)
    lead_tasks = visible_orders

    if selected_status in ('', 'default'):
        lead_tasks = lead_tasks.exclude(status='done')
    elif selected_status != 'all':
        lead_tasks = lead_tasks.filter(status=selected_status)

    if travel_date_only:
        lead_tasks = lead_tasks.filter(travel_date__isnull=False)

    # Drill-down filters from Order Analytics (supplier + sold-date period).
    if supplier_filter:
        if supplier_filter.lower() == 'none':
            lead_tasks = lead_tasks.filter(service__supplier='').distinct()
        else:
            lead_tasks = lead_tasks.filter(
                service__supplier__iexact=supplier_filter
            ).distinct()
    if sold_from:
        lead_tasks = lead_tasks.filter(created_at__date__gte=sold_from)
    if sold_to:
        lead_tasks = lead_tasks.filter(created_at__date__lte=sold_to)

    if search_query:
        lead_tasks = lead_tasks.filter(
            Q(pk__icontains=search_query) |
            Q(lead__name__icontains=search_query) |
            Q(lead__passengers__name__icontains=search_query) |
            Q(lead__destination__icontains=search_query) |
            Q(lead__additional_destinations__icontains=search_query) |
            Q(lead__phone__icontains=search_query) |
            Q(notes__icontains=search_query) |
            Q(lead__finalization_notes__icontains=search_query) |
            Q(assigned_to__username__icontains=search_query)
        ).distinct()

    lead_tasks = lead_tasks.select_related('lead', 'assigned_to').prefetch_related('lead__passengers')
    if sort == 'travel':
        lead_tasks = lead_tasks.order_by(F('travel_date').asc(nulls_last=True), '-pk')
    elif sort == '-travel':
        lead_tasks = lead_tasks.order_by(F('travel_date').desc(nulls_last=True), '-pk')
    else:
        lead_tasks = lead_tasks.order_by('-pk')

    # Calculate counts for each status (include all tasks for counts)
    status_counts = dict(Counter(visible_orders.values_list('status', flat=True)))

    return render(request, 'leadtasks.html', {
        'data': lead_tasks,
        'status_choices': status_choices,
        'selected_status': selected_status,
        'search_query': search_query,  # Pass the search query to the template
        'status_counts': status_counts,
        'travel_date_only': travel_date_only,
        'assigned_to_me': assigned_to_me,
        'is_staff': request.user.is_staff,
        'supplier_filter': supplier_filter,
        'sort': sort,
        'sold_from': sold_from,
        'sold_to': sold_to,
    })

@login_required(login_url="/login/")
def done_leadtasks(request):
    # Sort done LeadTasks from newest to oldest
    data = LeadTask.objects.filter(assigned_to=request.user, status='done').order_by('-pk')
    return render(request, 'doneleadtasks.html', {'data': data, 'status_choices': LeadTask.STATUS_CHOICES})


@login_required
@require_POST
def update_order_status(request, pk):
    form = OrderStatusForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'error': ' '.join(message for errors in form.errors.values() for message in errors)}, status=422)

    data = form.cleaned_data
    with transaction.atomic():
        order = get_object_or_404(orders_for_user(request.user).select_for_update(), pk=pk)
        if order.status == data['status']:
            return JsonResponse({'status': order.status})
        if order.status != data['current_status']:
            return JsonResponse({'error': 'This order changed. Reload the page before changing its status.'}, status=409)
        order.status = data['status']
        order.save(update_fields=['status', 'updated_at'])
        if order.status == 'cancelled' and data['refund_amount'] is not None:
            record_cancellation_refund(order, data['refund_amount'], data['refund_date'])
    return JsonResponse({'status': order.status})


@login_required
@require_GET
def order_history(request, pk):
    orders = orders_for_user(request.user).filter(lead__is_ehkina_pilot=False)
    current = get_object_or_404(
        orders.select_related('lead__accounting_client_link', 'accounting_sync__sales_invoice'), pk=pk,
    )
    invoice = getattr(getattr(current, 'accounting_sync', None), 'sales_invoice', None)
    client_link = getattr(current.lead, 'accounting_client_link', None)
    client_id = invoice.client_id if invoice else getattr(client_link, 'client_id', None)
    matches = Q(lead_id=current.lead_id)
    if client_id:
        matches |= Q(accounting_sync__sales_invoice__client_id=client_id) | Q(
            accounting_sync__sales_invoice__isnull=True, lead__accounting_client_link__client_id=client_id,
        )
    if current.lead.contact_phone_key:
        phone_match = Q(lead__contact_phone_key=current.lead.contact_phone_key)
        if client_id:
            phone_match &= Q(
                accounting_sync__sales_invoice__isnull=True, lead__accounting_client_link__isnull=True,
            )
        matches |= phone_match
    history = orders.filter(matches).exclude(pk=pk).select_related('lead', 'assigned_to').order_by('-pk')
    return render(request, 'order_history_rows.html', {'history': history})


@login_required(login_url="/login/")
def add_payment(request, pk):
    leadtask = LeadTask.objects.get(pk=pk)
    if request.method == 'POST':
        form = PaymentForm(request.POST)
        if form.is_valid():
            payment = form.save(commit=False)
            payment.leadtask = leadtask
            payment.save()
            sync_payment_event(payment)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                from django.urls import reverse as payment_reverse
                return JsonResponse({
                    'status': 'success',
                    'payment': {
                        'id': payment.pk,
                        'amount': payment.amount,
                        'date': payment.date.strftime('%Y-%m-%d'),
                        'date_display': f"{payment.date.day} {payment.date.strftime('%b %Y')}",
                        'date_input': payment.date.strftime('%Y-%m-%d'),
                        'is_checked': payment.is_checked,
                        'update_url': payment_reverse('update_payment', args=[payment.pk]),
                        'delete_url': payment_reverse('delete_payment', args=[payment.pk]),
                    },
                })
            return redirect("edit_lead_tasks", pk=pk)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)
    else:
        form = PaymentForm()
    return render(request, 'add_payment.html', {'form': form})


@login_required(login_url="/login/")
def client_payments(request):
    """Legacy URL — use calendar client payments list."""
    params = {}
    legacy = request.GET.get('filter', '').strip()
    if legacy == 'paid':
        params['issued'] = 'issued'
    elif legacy == 'unpaid':
        params['issued'] = 'unissued'
    elif legacy == 'overdue':
        params['overdue'] = 'on'
    if request.GET.get('show_cancelled') == 'on':
        params['show_cancelled'] = 'on'
    query = '&'.join(f'{k}={v}' for k, v in params.items())
    url = reverse('client_payments_list')
    if query:
        url = f'{url}?{query}'
    return redirect(url)


@login_required(login_url="/login/")
def travellers_list(request):
    """List leadtasks with a travel date (travellers)."""
    from django.db.models import Count, Q
    from datetime import datetime as dt

    now = timezone.now()
    today = now.date() if hasattr(now, 'date') else now

    if request.user.is_staff:
        qs = LeadTask.objects.filter(travel_date__isnull=False).select_related('lead', 'assigned_to')
    else:
        qs = LeadTask.objects.filter(
            travel_date__isnull=False,
            assigned_to=request.user,
        ).select_related('lead', 'assigned_to')

    qs = qs.annotate(
        services_total=Count('service', distinct=True),
        services_issued=Count('service', filter=Q(service__is_checked=True), distinct=True),
    )

    show_cancellations = request.GET.get('show_cancellations', '') == 'on'
    if not show_cancellations:
        qs = qs.exclude(status='cancelled')

    destination = request.GET.get('destination', '').strip()
    if destination:
        qs = qs.filter(lead__destination=destination)

    month_str = request.GET.get('month', '').strip()
    if month_str:
        try:
            year, month = (int(x) for x in month_str.split('-'))
            qs = qs.filter(travel_date__year=year, travel_date__month=month)
        except (ValueError, TypeError):
            pass

    travel_from = request.GET.get('travel_from', '').strip()
    travel_to = request.GET.get('travel_to', '').strip()
    if travel_from:
        try:
            parsed = dt.strptime(travel_from, '%Y-%m-%d').date()
            qs = qs.filter(travel_date__date__gte=parsed)
        except ValueError:
            pass
    if travel_to:
        try:
            parsed = dt.strptime(travel_to, '%Y-%m-%d').date()
            qs = qs.filter(travel_date__date__lte=parsed)
        except ValueError:
            pass

    show_past = request.GET.get('show_past', '') == 'on'
    if not show_past:
        qs = qs.filter(travel_date__date__gte=today)

    return_from = request.GET.get('return_from', '').strip()
    return_to = request.GET.get('return_to', '').strip()
    if return_from:
        try:
            parsed = dt.strptime(return_from, '%Y-%m-%d').date()
            qs = qs.filter(return_date__date__gte=parsed)
        except ValueError:
            pass
    if return_to:
        try:
            parsed = dt.strptime(return_to, '%Y-%m-%d').date()
            qs = qs.filter(return_date__date__lte=parsed)
        except ValueError:
            pass

    travellers = qs.order_by('travel_date')

    from display.models import Destination
    destinations = list(Destination.objects.all().order_by('name').values_list('name', flat=True))

    return render(request, 'travellers.html', {
        'travellers': travellers,
        'now': now,
        'today': today,
        'destinations': destinations,
        'request_destination': destination,
        'request_month': month_str,
        'travel_from': travel_from,
        'travel_to': travel_to,
        'show_past': show_past,
        'return_from': return_from,
        'return_to': return_to,
        'show_cancellations': show_cancellations,
    })


@login_required(login_url="/login/")
def travellers_pdf(request):
    from datetime import datetime as dt
    from django.db.models import Count, Q
    from tasks.pdf_template import build_report_pdf, travellers_applied_filters

    now = timezone.now()
    today = now.date()

    if request.user.is_staff:
        qs = LeadTask.objects.filter(travel_date__isnull=False).select_related('lead', 'assigned_to')
    else:
        qs = LeadTask.objects.filter(
            travel_date__isnull=False,
            assigned_to=request.user,
        ).select_related('lead', 'assigned_to')

    qs = qs.annotate(
        services_total=Count('service', distinct=True),
        services_issued=Count('service', filter=Q(service__is_checked=True), distinct=True),
    )

    show_cancellations = request.GET.get('show_cancellations', '') == 'on'
    if not show_cancellations:
        qs = qs.exclude(status='cancelled')

    destination = request.GET.get('destination', '').strip()
    if destination:
        qs = qs.filter(lead__destination=destination)

    month_str = request.GET.get('month', '').strip()
    if month_str:
        try:
            year, month = (int(x) for x in month_str.split('-'))
            qs = qs.filter(travel_date__year=year, travel_date__month=month)
        except (ValueError, TypeError):
            pass

    travel_from = request.GET.get('travel_from', '').strip()
    travel_to = request.GET.get('travel_to', '').strip()
    if travel_from:
        try:
            parsed = dt.strptime(travel_from, '%Y-%m-%d').date()
            qs = qs.filter(travel_date__date__gte=parsed)
        except ValueError:
            pass
    if travel_to:
        try:
            parsed = dt.strptime(travel_to, '%Y-%m-%d').date()
            qs = qs.filter(travel_date__date__lte=parsed)
        except ValueError:
            pass

    show_past = request.GET.get('show_past', '') == 'on'
    if not show_past:
        qs = qs.filter(travel_date__date__gte=today)

    return_from = request.GET.get('return_from', '').strip()
    return_to = request.GET.get('return_to', '').strip()
    if return_from:
        try:
            parsed = dt.strptime(return_from, '%Y-%m-%d').date()
            qs = qs.filter(return_date__date__gte=parsed)
        except ValueError:
            pass
    if return_to:
        try:
            parsed = dt.strptime(return_to, '%Y-%m-%d').date()
            qs = qs.filter(return_date__date__lte=parsed)
        except ValueError:
            pass

    qs = qs.order_by('travel_date')
    applied_filters = travellers_applied_filters(request.GET)

    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="travellers-report.pdf"'

    rows = [
        [
            lt.lead.name,
            lt.lead.destination or '—',
            lt.travel_date.strftime('%Y-%m-%d') if lt.travel_date else '—',
            lt.return_date.strftime('%Y-%m-%d') if lt.return_date else '—',
            f'{lt.services_issued} / {lt.services_total}',
            lt.assigned_to.get_full_name() or lt.assigned_to.username,
            str(lt.pk),
        ]
        for lt in qs[:500]
    ]
    from tasks.pdf_policy import PDF_TARGET_TRAVELLERS_REPORT
    build_report_pdf(
        response=response,
        doc_title='Travellers',
        applied_filters=applied_filters,
        headers=['Client', 'Destination', 'Travel', 'Return', 'Services', 'Assigned', 'Order'],
        rows=rows,
        pdf_target=PDF_TARGET_TRAVELLERS_REPORT,
    )
    return response


@login_required
@require_POST
def mark_payment_processed(request, pk):
    payment = get_object_or_404(Payment, pk=pk)
    payment.processed = True
    payment.save()
    return redirect('client_payments_list')


# create attachment and upload
@login_required(login_url="/login/")
def add_attachment(request, pk):
    """Single-file upload (legacy): form with attachment_name + file. Redirects back to edit leadtask."""
    leadtask = get_object_or_404(LeadTask, pk=pk)
    if request.method == 'POST':
        form = AttachmentForm(request.POST, request.FILES)
        if form.is_valid():
            attach = form.save(commit=False)
            attach.parentleadtask = leadtask
            attach.save()
            return redirect("edit_lead_tasks", pk=pk)
    else:
        form = AttachmentForm()
    return render(request, 'add_attachment.html', {'form': form})


@login_required(login_url="/login/")
def add_attachments_multiple(request, pk):
    """Upload multiple files at once; attachment_name = original file name. Keeps existing data unchanged."""
    leadtask = get_object_or_404(LeadTask, pk=pk)
    if request.method == 'POST':
        files = request.FILES.getlist('files')
        for f in files:
            if not f.name:
                continue
            # Use original file name; sanitize for storage if needed
            name = f.name
            if len(name) > 120:
                import os
                base, ext = os.path.splitext(name)
                name = base[: 120 - len(ext)] + ext
            Attachment.objects.create(
                parentleadtask=leadtask,
                attachment_name=name,
                file=f,
            )
        return redirect("edit_lead_tasks", pk=pk)
    return redirect("edit_lead_tasks", pk=pk)


@login_required(login_url="/login/")
def rename_attachment(request, attachment_id, pk):
    """Rename an uploaded attachment (edit its display name)."""
    attachment = get_object_or_404(Attachment, pk=attachment_id, parentleadtask_id=pk)
    if request.method == 'POST':
        new_name = (request.POST.get('attachment_name') or '').strip()
        if new_name:
            if len(new_name) > 120:
                new_name = new_name[:120]
            attachment.attachment_name = new_name
            attachment.save(update_fields=['attachment_name'])
    return redirect('edit_lead_tasks', pk=pk)


@login_required(login_url="/login/")
def delete_attachment(request, attachment_id, pk):
    # get the attachment (and delete directly)
    attachment = get_object_or_404(Attachment, pk=attachment_id)

    if attachment:
        attachment.delete()
        return redirect('edit_lead_tasks', pk=pk)
    else:
        return redirect('edit_lead_tasks', pk=pk)


# get attachments of a specific invoice
def attachment_list(request, invoiceid):
    attachments = Attachment.objects.filter(parentleadtask=invoiceid)
    return render(request, 'attachment_list.html', {'attachments': attachments})


def _get_active_upload_link(token):
    return get_object_or_404(
        ClientMediaUploadLink,
        token=token,
        is_active=True,
    )


def _sanitize_filename(name, max_len=255):
    if len(name) <= max_len:
        return name
    base, ext = os.path.splitext(name)
    return base[: max_len - len(ext)] + ext


@login_required(login_url="/login/")
@require_POST
def create_client_media_link(request, pk):
    leadtask = get_object_or_404(LeadTask, pk=pk)
    upload_link = ClientMediaUploadLink.objects.filter(
        leadtask=leadtask,
        is_active=True,
        submitted_at__isnull=True,
    ).order_by('-created_at').first()
    if not upload_link:
        upload_link = ClientMediaUploadLink.objects.create(
            leadtask=leadtask,
            client_name=leadtask.lead.name,
            created_by=request.user,
        )
    upload_url = request.build_absolute_uri(
        reverse('client_media_upload', kwargs={'token': upload_link.token}),
    )
    return JsonResponse({
        'status': 'success',
        'token': str(upload_link.token),
        'url': upload_url,
    })


def client_media_upload_page(request, token):
    upload_link = _get_active_upload_link(token)
    files = upload_link.files.all().order_by('-uploaded_at')
    return render(request, 'client_media_upload.html', {
        'upload_link': upload_link,
        'files': files,
        'is_submitted': upload_link.is_submitted,
    })


@require_POST
def client_media_upload_files(request, token):
    upload_link = _get_active_upload_link(token)
    if upload_link.is_submitted:
        return JsonResponse({'status': 'error', 'message': 'Uploads are closed.'}, status=403)

    uploaded = []
    for f in request.FILES.getlist('files'):
        if not f.name:
            continue
        media_file = ClientMediaFile.objects.create(
            upload_link=upload_link,
            file=f,
            original_name=_sanitize_filename(f.name),
        )
        uploaded.append({
            'id': media_file.pk,
            'name': media_file.original_name,
            'url': media_file.file.url,
            'is_video': media_file.original_name.lower().endswith(
                ('.mp4', '.mov', '.avi', '.webm', '.mkv')
            ),
        })

    if uploaded:
        from notifications.services import notify_media_upload_link
        notify_media_upload_link(upload_link, files_added=len(uploaded))

    return JsonResponse({'status': 'success', 'files': uploaded})


@require_POST
def client_media_delete_file(request, token, file_id):
    upload_link = _get_active_upload_link(token)
    if upload_link.is_submitted:
        return JsonResponse({'status': 'error', 'message': 'Uploads are closed.'}, status=403)

    media_file = get_object_or_404(ClientMediaFile, pk=file_id, upload_link=upload_link)
    media_file.file.delete(save=False)
    media_file.delete()
    return JsonResponse({'status': 'success'})


@require_POST
def client_media_submit(request, token):
    upload_link = _get_active_upload_link(token)
    if upload_link.is_submitted:
        return JsonResponse({'status': 'error', 'message': 'Already submitted.'}, status=400)

    if not upload_link.files.exists():
        return JsonResponse(
            {'status': 'error', 'message': 'Please upload at least one file.'},
            status=400,
        )

    upload_link.submitted_at = timezone.now()
    upload_link.save(update_fields=['submitted_at'])
    return JsonResponse({'status': 'success'})


@login_required(login_url="/login/")
def client_media_uploads_list(request):
    links = ClientMediaUploadLink.objects.select_related(
        'leadtask', 'leadtask__lead', 'created_by'
    ).prefetch_related('files')
    return render(request, 'client_media_uploads_list.html', {'links': links})


@login_required(login_url="/login/")
def client_media_upload_detail(request, token):
    upload_link = get_object_or_404(
        ClientMediaUploadLink.objects.select_related('leadtask', 'leadtask__lead'),
        token=token,
    )
    files = upload_link.files.all().order_by('-uploaded_at')
    return render(request, 'client_media_upload_detail.html', {
        'upload_link': upload_link,
        'files': files,
    })


@login_required(login_url="/login/")
def client_media_download_all(request, token):
    import io
    import zipfile

    from django.http import FileResponse

    upload_link = get_object_or_404(ClientMediaUploadLink, token=token)
    files = list(upload_link.files.all().order_by('uploaded_at'))
    if not files:
        return JsonResponse({'error': 'No files to download.'}, status=404)

    buffer = io.BytesIO()
    used_names: set[str] = set()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for index, media in enumerate(files, start=1):
            base_name = (media.original_name or media.file.name.split('/')[-1] or f'file-{index}').strip()
            name = base_name
            suffix = 1
            while name in used_names:
                if '.' in base_name:
                    stem, ext = base_name.rsplit('.', 1)
                    name = f'{stem}-{suffix}.{ext}'
                else:
                    name = f'{base_name}-{suffix}'
                suffix += 1
            used_names.add(name)
            with media.file.open('rb') as handle:
                archive.writestr(name, handle.read())

    buffer.seek(0)
    safe_client = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in upload_link.client_name)
    filename = f'{safe_client or "client"}-media.zip'
    return FileResponse(buffer, as_attachment=True, filename=filename, content_type='application/zip')
