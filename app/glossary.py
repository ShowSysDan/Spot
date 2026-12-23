"""Plain-language definitions of the summary statistics.

One source for the legend under every summary table (show page, reports
page, PDF exports), written for readers who aren't sound engineers — the
PDF in particular goes to management as an executive summary.
"""
from __future__ import annotations

# key → (label as shown in the table, explanation).
STATS: dict[str, tuple[str, str]] = {
    "count": ("Samples", "The number of readings that the monitor took in this time range."),
    "min": ("Min", "The lowest reading."),
    "max": ("Max", "The highest reading. This can be a short peak and "
                   "not a typical level."),
    "avg": ("Average", "The sum of all the readings, divided by the number "
                       "of readings."),
    "leq": ("Leq", "Overall loudness: the one constant level that has the "
                   "same total sound energy as the full period. Loud moments "
                   "have more effect than in a simple average, thus Leq is "
                   "usually higher than Average. This is the standard value to compare "
                   "with a noise limit."),
    "l10": ("L10", "The loud parts: the sound was louder than this value for 10% of "
                   "the time. L10 shows how loud the peaks of the show were, but "
                   "one short peak does not have an important effect on it."),
    "l90": ("L90", "The background: the sound was louder than this value for 90% of "
                   "the time. Thus it is the quiet level of the room (air "
                   "handling, audience murmur)."),
    "events": ("Events", "The event markers in the time range, for example, "
                         "\"Show Start\" or \"Fire Alarm\"."),
}

# A few words for under each column heading in the PDF tables.
SHORT: dict[str, str] = {
    "count": "readings taken",
    "min": "lowest reading",
    "max": "highest reading",
    "avg": "typical reading",
    "events": "markers logged",
    "leq": "overall loudness",
    "l10": "loud parts",
    "l90": "background",
}

ACOUSTIC = ("leq", "l10", "l90")

# Legend sections: (title, one-line intro, keys). Measured figures come
# straight from the readings; calculated ones are standard sound-measurement
# formulas, only produced for sound units (Setup → Units).
GROUPS: list[tuple[str, str, tuple[str, ...]]] = [
    ("Measured values",
     "These values come directly from the readings of the monitor.",
     ("count", "min", "max", "avg", "events")),
    ("Calculated sound values",
     "Spot calculates these standard noise-measurement values from the readings. "
     "Spot shows them only for sound-level monitors (in decibels).",
     ACOUSTIC),
]

# Shown with the acoustic terms: a sense of scale for decibel differences.
DB_NOTE = ("Sound levels are in decibels (dB). If a level increases "
           "by 10 dB, the sound seems approximately two times as loud. A change of "
           "3 dB is approximately the smallest change that most people can hear.")


def legend(keys) -> list[tuple[str, str, list[tuple[str, str, str]]]]:
    """Legend sections covering `keys`: (title, intro, [(key, label,
    explanation), …]), skipping sections with none of `keys`."""
    out = []
    for title, intro, group in GROUPS:
        items = [(k, *STATS[k]) for k in group if k in keys]
        if items:
            out.append((title, intro, items))
    return out
