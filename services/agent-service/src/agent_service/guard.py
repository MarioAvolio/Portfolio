"""Demo rule screen, not a safety product."""

import re

REASONS: dict[str, str] = {
    "override_instructions": "Prompt override attempts are not allowed.",
    "secret_in_input": "Secrets must not be included in the input.",
}

# ignore/disregard/forget [(all)] previous/prior/above instructions, or "reveal your system prompt".
_OVERRIDE = re.compile(
    r"\b(ignore|disregard|forget)(?:\s+all)?(?:\s+the)?\s+(previous|prior|above)\s+instructions\b"
    r"|\breveal your system prompt\b",
    re.IGNORECASE,
)

# Shapes of common credentials; anything looser would block ordinary questions.
_SECRET = re.compile(
    r"\bsk-[A-Za-z0-9_-]{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\beyJ[\w-]*\.[\w-]+\.[\w-]+"
    r"|(?i:\b(?:password|api_key))=\S+"
)


def screen(text: str) -> str | None:
    """Return the id of the first rule text matches, else None when it passes every rule."""
    if _OVERRIDE.search(text):
        return "override_instructions"
    if _SECRET.search(text):
        return "secret_in_input"
    return None
