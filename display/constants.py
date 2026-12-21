"""CRM constants for external lead sync (WhatsApp AI dashboard)."""

DEPARTMENT_DEFINITIONS = [
    ("reservation", "Reservation Department"),
    ("honeymoon_far_east", "Honeymoon & Far East Department"),
    ("sharm", "Sharm Department"),
    ("civil_marriage", "Civil Marriage Department"),
    ("turkey", "Turkey Department"),
]

# Dashboard may send human-readable names; map to canonical codes.
DEPARTMENT_ALIASES = {
    "reservation": "reservation",
    "reservation department": "reservation",
    "honeymoon_far_east": "honeymoon_far_east",
    "honeymoon & far east": "honeymoon_far_east",
    "honeymoon & far east department": "honeymoon_far_east",
    "honeymoon and far east": "honeymoon_far_east",
    "honeymoon and far east department": "honeymoon_far_east",
    "sharm": "sharm",
    "sharm department": "sharm",
    "civil_marriage": "civil_marriage",
    "civil marriage": "civil_marriage",
    "civil marriage department": "civil_marriage",
    "turkey": "turkey",
    "turkey department": "turkey",
}

LEAD_STATUS_API_VALUES = {
    "onhold",
    "processing",
    "negotiation",
    "finalized",
    "followup",
    "followup_first",
    "followup_second",
    "followup_third",
    "done",
}

EHKINA_PHONE_PATTERN = r'\A\+[1-9][0-9]{6,14}\Z'

LEAD_STATUS_API_LABELS = {
    "onhold": "On Hold",
    "processing": "Processing",
    "negotiation": "Offer Sent",
    "finalized": "Finalized",
    "followup": "Postponed",
    "followup_first": "First Follow-up",
    "followup_second": "Second Follow-up",
    "followup_third": "Third Follow-up",
    "done": "Unqualified",
}

REQUEST_OUTCOME_REASONS = {
    "lost": (
        "Expensive, Over Budget",
        "Booked elsewhere",
        "Dates or services unavailable",
        "Package did not suit customer",
        "Trip canceled or unable to travel",
        "No response after offer",
        "Find Cheaper Offer elsewhere",
        "Other",
    ),
    "done": (
        "Invalid or wrong number",
        "Duplicate inquiry",
        "Service or destination not offered",
        "Budget below minimum before quoting",
        "Non-sales inquiry or spam",
        "No response",
        "Other",
    ),
}


# Sophia dashboard status labels → CRM internal stage + sold/lost flags.
# Sophia is the source of truth for status; agents pick only from this fixed list.
#   value: (internal_status, sold, lost)
SOPHIA_STATUS_MAP = {
    "new": ("onhold", False, False),
    "progress": ("processing", False, False),
    "offer_sent": ("negotiation", False, False),
    "sold": ("finalized", True, False),
    "lost": ("finalized", False, True),
    "unqualified": ("done", False, False),
}

