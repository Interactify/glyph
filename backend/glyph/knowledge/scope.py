"""The canonical scope dimensions the architect must cover before planning. Knowledge-layer (no
agent dependency) so BlueprintStore and the builtin tools can both import it."""
SCOPE_DIMENSIONS: list[tuple[str, str]] = [
    ("purpose", "Purpose / Goals"),
    ("audience", "Target Audience"),
    ("features", "Key Features / Pages"),
    ("content", "Content / Data"),
    ("technology", "Technology / Constraints"),
    ("design", "Design / Tone"),
    ("success_criteria", "Success Criteria"),
    ("scope_boundaries", "Scope Boundaries / Deadline"),
]
SCOPE_KEYS = {k for k, _ in SCOPE_DIMENSIONS}

# Alias map: normalized (lowercased, stripped) old Danish keys, old Danish labels,
# and new English labels → canonical English key.
SCOPE_ALIASES: dict[str, str] = {
    # Old Danish keys
    "formaal": "purpose",
    "maalgruppe": "audience",
    "features": "features",
    "indhold": "content",
    "teknologi": "technology",
    "design": "design",
    "succeskriterier": "success_criteria",
    "scope_graenser": "scope_boundaries",
    # Old Danish labels
    "formål/mål": "purpose",
    "formål": "purpose",
    "målgruppe": "audience",
    "nøgle-features/sider": "features",
    "indhold/data": "content",
    "teknologi/begrænsninger": "technology",
    "design/tone": "design",
    "succeskriterier": "success_criteria",  # same as key
    "scope-grænser/deadline": "scope_boundaries",
    # New English labels (lowercased)
    "purpose / goals": "purpose",
    "target audience": "audience",
    "key features / pages": "features",
    "content / data": "content",
    "technology / constraints": "technology",
    "design / tone": "design",
    "success criteria": "success_criteria",
    "scope boundaries / deadline": "scope_boundaries",
}


def resolve_scope_dimension(s: str) -> str | None:
    """Resolve a dimension string (key, alias, or label) to the canonical English key.

    Accepts: canonical English keys, old Danish keys, old Danish labels, English labels,
    and any of the above with leading/trailing whitespace or different casing.
    Returns the canonical key, or None if not recognised.
    """
    normalized = s.strip().lower()
    # Direct hit on canonical key
    if normalized in SCOPE_KEYS:
        return normalized
    # Alias map lookup
    return SCOPE_ALIASES.get(normalized)
