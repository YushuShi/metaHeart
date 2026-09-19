"""Endpoint contract for time-to-event estimates in incidence reviews."""

VERSION = "incident-diagnosis-endpoint-2026-09-19-v1"

PROMPT_RULE = """
INCIDENCE ENDPOINT RULE FOR TIME-TO-EVENT ESTIMATES:
For every HR (and any other survival/time-to-event estimate), identify the
modeled failure event rather than inferring the outcome from the effect label.
Include an estimate when time runs to a first diagnosis or first incident event
of the requested cardiovascular disease in people free of that disease at
baseline. A fatal first myocardial infarction or other fatal first heart event
is eligible when the requested disease is diagnosed at that event; an incident
endpoint may therefore combine fatal and nonfatal first events. Exclude
mortality only when the death is not demonstrably the first incident disease
event, and exclude time from an earlier diagnosis to death, overall or
disease-free survival, recurrence, and progression as S2-WRONG-OUTCOME. A paper
may discuss mortality or survival and still contribute a separately reported
incidence HR, but the selected estimate must itself model time to the first
requested disease event.
""".strip()
