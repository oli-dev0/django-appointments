from enum import StrEnum

from django.utils.translation import gettext_lazy as _


MAX_ONE_OFF_COPY_DAYS = 732


class OneOffCopyMode(StrEnum):
    ADD = 'add'
    REPLACE = 'replace'


FOLLOW_UP_CONSENT_TEXT = _(
    'Ik geef toestemming om mij na ongeveer zes weken te herinneren aan een nieuwe '
    'autoreiniging. Ik kan deze toestemming altijd intrekken.'
)

PHOTO_CONSENT_TEXT = _(
    'Ik geef toestemming om foto’s van mijn wagen te maken en te gebruiken voor '
    'voor-en-nafoto’s op de website en sociale media. Persoonlijke gegevens, zoals de '
    'nummerplaat, worden niet zichtbaar weergegeven.'
)
