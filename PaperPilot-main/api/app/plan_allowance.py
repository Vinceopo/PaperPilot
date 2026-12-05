"""Single source of truth for plan scan limits (server).

WHY: Free/Premium/Pro caps lived in compliance_db, config defaults, and both
client plans.js files. Analysis could enforce Free/3 while Subscription still
showed Premium/50. Everything that needs a numeric cap reads this module.
"""

from __future__ import annotations

PLAN_LIMITS = {
    "free": 3,
    "premium": 50,
    "pro": 75,
}

PAID_TIERS = frozenset({"premium", "pro"})


def normalize_tier(tier) -> str:
    value = str(tier or "free").lower()
    return value if value in PAID_TIERS else "free"


def is_paid_tier(tier) -> bool:
    return normalize_tier(tier) in PAID_TIERS


def plan_limit(tier) -> int:
    """Catalogue cap for a tier. Env overrides are applied by callers when needed."""
    return int(PLAN_LIMITS[normalize_tier(tier)])


def allowance_from_counts(*, tier, limit: int, used: int) -> dict:
    """Normalize limit/used/remaining so every consumer shows the same triple."""
    resolved = normalize_tier(tier)
    cap = max(0, int(limit if limit is not None else plan_limit(resolved)))
    used_n = max(0, int(used or 0))
    if cap > 0:
        used_n = min(cap, used_n)
    remaining = max(cap - used_n, 0)
    return {
        "tier": resolved,
        "limit": cap,
        "used": used_n,
        "remaining": remaining,
    }
