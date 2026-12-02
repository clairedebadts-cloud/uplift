"""No-model baseline: keyword rules for the five feedback labels (no AI).

The first label whose word list matches wins, in the order below; otherwise "other".
Word lists cover EN, DE, FR, IT stems. Matching is case-insensitive on word prefixes.
"""
from __future__ import annotations

import re

RULES: list[tuple[str, list[str]]] = [
    ("app_evening_shopping", ["evening", "night", "10pm", "9pm", "after 9", "abends", "abend", "uhr",
                              "le soir", "soir", "21h", "22h", "la sera", "sera tardi", "late in the"]),
    ("delivery_delay", ["deliver", "delivery", "late", "parcel", "package", "tracking", "courier",
                        "shipping estimate", "arrive", "waiting", "lieferung", "spaet", "verspaet",
                        "retard", "livr", "colis", "consegna", "ritardo"]),
    ("product_quality", ["broke", "broken", "damaged", "quality", "fell apart", "cheap material",
                         "material", "zipper", "faded", "poor", "qualitaet", "kaputt", "naht",
                         "qualite", "casse", "rotto", "qualita", "nothing like the photos"]),
    ("price", ["price", "expensive", "cheaper", "discount", "deal", "fees", "cost", "preis", "teuer",
               "cher", "prix", "prezz", "costos"]),
]
_COMPILED = [(label, re.compile("|".join(re.escape(w) for w in words), re.I)) for label, words in RULES]


def classify(text: str) -> str:
    for label, pattern in _COMPILED:
        if pattern.search(text or ""):
            return label
    return "other"
