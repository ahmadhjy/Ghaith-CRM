"""Permissions shared by CRM management dashboards."""


MANAGEMENT_DASHBOARD_USERS = frozenset({
    "sara",
    "developer",
    "accounting",
})

GHAITH_PERFORMANCE_USERS = frozenset({'sara', 'developer'})


def user_can_view_ghaith_performance(user):
    return user.is_authenticated and user.username.casefold() in GHAITH_PERFORMANCE_USERS


def user_can_view_management_dashboards(user) -> bool:
    """Allow only the explicitly approved dashboard users."""
    return bool(
        user.is_authenticated
        and user.username.casefold() in MANAGEMENT_DASHBOARD_USERS
    )
