"""
Collect the frappe click command tree and emit it as JSON to stdout.

Run inside the frappe virtualenv (bench's Python) so that frappe is importable.
Progress lines are written to stderr so they can be shown or suppressed
independently of the JSON output.

stdout: JSON object mapping completion-key strings to
        {"options": [...], "value_options": [...], "path_options": [...],
         "path_positionals": [...], "app_positionals": [...],
         "site_positionals": [...], "commands": [...]}
stderr: one line per command as it is scanned
exit 1: if the frappe click group cannot be located
"""

import json
import sys

import frappe.utils.bench_helper as _bh

from completion_utils import command_spec

FRAPPE_KEY = "__frappe__"
MAX_DEPTH = 4


def _walk_children(cmd, path, depth, result):
	commands = getattr(cmd, "commands", None)
	if not commands or depth >= MAX_DEPTH:
		return []

	for name, child in commands.items():
		_walk(child, path + [name], depth + 1, result)
	return list(commands)


def _walk(cmd, path, depth, result):
	key = f"{FRAPPE_KEY} {' '.join(path)}" if path else FRAPPE_KEY
	child_commands = _walk_children(cmd, path, depth, result)
	result[key] = {**command_spec(cmd), "commands": child_commands}
	label = " ".join(["frappe", *path]) if path else "frappe"
	print(f"  {label}", file=sys.stderr, flush=True)


app_groups = _bh.get_app_groups()
frappe_group = app_groups.get("frappe")

if frappe_group is None or not hasattr(frappe_group, "commands"):
	print("error: frappe group not found in bench_helper", file=sys.stderr)
	sys.exit(1)

result = {}
_walk(frappe_group, [], 0, result)
print(json.dumps(result))
