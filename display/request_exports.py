from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from tasks.pdf_template import build_report_pdf


HEADERS = ('ID', 'Client', 'Phone', 'Destinations', 'Status', 'Agent', 'WhatsApp line', 'Created', 'Notes')


def export_requests(queryset, file_format, *, title='CRM Requests', filters=()):
    rows = [
        (
            lead.pk, lead.name or '', lead.phone, ', '.join(lead.requested_destinations),
            {'sold': 'Sold', 'lost': 'Lost'}.get(lead.request_stage, lead.get_status_display()),
            (lead.assigned_to.get_full_name() or lead.assigned_to.username) if lead.assigned_to else '',
            getattr(lead, 'active_whatsapp_line', None) or lead.whatsapp_received_on or '',
            timezone.localtime(lead.created_at).strftime('%d %b %Y, %H:%M') if lead.created_at else '',
            lead.request_notes,
        )
        for lead in queryset.select_related('assigned_to').iterator()
    ]
    if file_format == 'pdf':
        response = HttpResponse(content_type='application/pdf')
        response['Content-Disposition'] = 'attachment; filename="crm-requests.pdf"'
        build_report_pdf(
            response=response, doc_title=title.upper(), headers=(*HEADERS[:-1], 'Notes preview'),
            rows=[
                [escape(str(value)) for value in (*row[:-1], row[-1][:240] + ('…' if len(row[-1]) > 240 else ''))]
                for row in rows
            ],
            applied_filters=[escape(value) for value in filters if value],
        )
        return response

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Requests'
    sheet.append(HEADERS)
    sheet.freeze_panes = 'B2'
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for index, row in enumerate(rows, start=2):
        sheet.append(row)
        for cell in sheet[index]:
            if isinstance(cell.value, str):
                cell.data_type = 's'
                cell.alignment = Alignment(vertical='top', wrap_text=True)
    sheet.auto_filter.ref = sheet.dimensions
    for index, width in enumerate((10, 26, 20, 32, 20, 26, 20, 24, 48), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="crm-requests.xlsx"'
    workbook.save(response)
    return response
