"""ToolChainer — universal G-code post-processor for tool-changer 3D printers.

ToolChainer reads ordinary OrcaSlicer / Bambu Studio / PrusaSlicer output,
recognises tool-change boundaries (leading ``T<n>``, ``M6``, or comment markers),
and injects the dock/undock, purge, wipe, and temperature-management G-code for
a configured tool-changer system (StealthChanger, TapChanger, INDX, MedusaHC,
CxChanger, ...).

The authoritative contract is ``DESIGN.md``; the formal YAML contract is
``schema/system.schema.json``.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
