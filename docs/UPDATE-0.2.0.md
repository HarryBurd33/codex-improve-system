# Validation — 0.2.0

The 25 local tests include 17 synthetic CLI tests that use temporary regular
files, missing targets, swapped files and directories, and synthetic approval
records. The positive case verifies the selected proposal and both targets,
then confirms the record, existing target, and missing target are unchanged.
The negative cases exercise changed content and scope, a zero-byte file
appearing at a previously absent target, changed identity and mode, symbolic
links, invalid records and paths, stale proposal versions, and invalid approval
events. The remaining eight tests cover package structure and rollback primitives.

Run the suite with `python3 -m unittest discover -s tests -v`. It passed locally
on macOS with Python 3.15. The existing CI configuration also targets Python 3.9
and 3.14. The helper uses POSIX descriptor-relative, no-follow file inspection
and native review remains available on other hosts.

The history and project handoff updates are instructional. These tests exercise
the package and local helper. They do not exercise a live history connector,
native skill selection, or model adherence to the new history procedure. The
preflight reports a point-in-time comparison and leaves authorization and file
edits to the host. Historical [0.1.1 evidence](UPDATE-0.1.1.md) remains available.
