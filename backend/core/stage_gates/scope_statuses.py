"""Formal scope-decision statuses, including supported legacy aliases.

Default/unset ``pending`` and empty values are not scope work; scope
presentation already accepts the legacy aliases listed here.
"""

SCOPE_DECISION_STATUSES = frozenset({
    "current", "postponed", "exclude",
    "in_scope", "out_of_scope", "excluded", "deferred", "external_dependency",
    "本期", "暂缓", "排除",
})
