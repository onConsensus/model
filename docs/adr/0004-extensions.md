# 0004: Areas as discovered extensions

**Status:** proposed for v1

Several sessions write to this repository at once. If each had to edit a shared
list of tools, commands or reason codes, they would conflict on every change.

An area therefore registers itself in `src/oc/<area>/extension.py`, which is
found by name. A malformed extension, a repeated tool or a repeated command
stops the program. Skipping it could remove a safety check without notice.
