"""``${...}`` substitution language (DESIGN §4).

Only ``${name}`` tokens are expanded.  ``{...}`` / ``{% ... %}`` (Klipper Jinja,
RepRapFirmware meta expressions, Prusa/Buddy expressions) pass through
verbatim, so firmware templates are never mangled by the post-processor.

An unknown ``${token}`` (missing key, or a key whose value could not be
resolved — e.g. ``${temp}`` with no temperature ever seen) is a hard error
(``SubstitutionError``), which maps to exit code 4.  A typo means a broken
print, so ToolChainer fails loudly instead of silently emitting empty fields.
"""

from __future__ import annotations

import re

from .errors import SubstitutionError

# ``${name}`` where name is ``[A-Za-z0-9_.]+`` — the dot enables ``metadata.x``.
_TOKEN_RE = re.compile(r"\$\{([A-Za-z0-9_.]+)\}")


def substitute(template: str, context: dict) -> str:
    """Expand every ``${name}`` in *template* against *context*.

    Raises :class:`SubstitutionError` on any unknown or unresolved token.
    """
    def _repl(match: "re.Match") -> str:
        name = match.group(1)
        if name not in context or context[name] is None:
            raise SubstitutionError(f"unknown token ${{{name}}}")
        return str(context[name])

    return _TOKEN_RE.sub(_repl, template)


def substitute_lines(template: str, context: dict) -> list:
    """Substitute a (possibly multi-line) template, returning one line per row.

    A trailing ``\\n`` on a block scalar does not produce a phantom empty line:
    ``splitlines()`` drops the trailing terminator but keeps interior blank
    lines (which are legitimate in templates).
    """
    if not template:
        return []
    return [substitute(line, context) for line in template.splitlines()]
