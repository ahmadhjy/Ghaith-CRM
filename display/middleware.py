from django.core.exceptions import PermissionDenied


class EhkinaPilotAccessMiddleware:
    """Permit only the pilot Requests workflow for marked accounts."""

    allowed_views = frozenset({
        'display_data', 'request_status', 'request_quick_edit', 'request_summary', 'login_user', 'logout-user',
        'earlier_requests', 'resolve_returning_request',
        'start_new_ehkina_request',
        'activate_returning_chat', 'active_chats', 'terminate_active_chat',
        'request_chat_activity',
    })

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.ehkina_pilot = (
            request.user.is_authenticated
            and bool(getattr(getattr(request.user, 'crm_profile', None), 'ehkina_pilot', False))
        )
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.ehkina_pilot and request.resolver_match.view_name not in self.allowed_views:
            raise PermissionDenied('This pilot account is limited to Requests.')
