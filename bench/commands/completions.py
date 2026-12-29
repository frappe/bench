import os
import shlex
from pathlib import Path

import click

from bench.commands.completion_utils import (
	command_spec,
	looks_like_path_name,
	looks_like_path_option,
)
from bench.utils import find_parent_bench, get_cmd_output, get_env_frappe_commands
from bench.utils.bench import get_env_cmd


ROOT_KEY = "__root__"
FRAPPE_KEY = "__frappe__"
MAX_FRAPPE_DEPTH = 4
FORWARDED_FLAGS = ["--verbose", "-v", "--profile", "--force"]
FORWARDED_VALUE_OPTIONS = ["--site", "-s"]

# Path to the collector script that runs inside the frappe virtualenv.
# Kept as a separate file so it gets syntax highlighting, linting, and can be
# run or inspected directly without extracting it from a string constant.
_FRAPPE_SPEC_COLLECTOR = Path(__file__).parent / "frappe_spec_collector.py"

# Each bench has its own frappe commands. The completion script loads them from
# a file in this folder and updates the file if it is outdated. To do so, it runs
# code from the bench. A bench has a file only after the user has approved the bench.
TRUSTED_BENCHES_DIR = ".config/bench/trusted"

# Name of the shell lookup function -> key in the spec of each command
_LOOKUP_FUNCTIONS = {
	"subcommands_for": "commands",
	"options_for": "options",
	"value_options_for": "value_options",
	"path_options_for": "path_options",
	"path_positionals_for": "path_positionals",
	"app_positionals_for": "app_positionals",
	"site_positionals_for": "site_positionals",
}


@click.command(
	"completions",
	help="Install shell completion for bench (bash or zsh).",
)
@click.option("--bash", "shell", flag_value="bash", help="Generate bash completion.")
@click.option("--zsh", "shell", flag_value="zsh", help="Generate zsh completion.")
@click.option(
	"--path",
	type=click.Path(path_type=Path, dir_okay=False, resolve_path=True),
	help="Where to write the completion script.",
)
@click.option(
	"--rc-file",
	type=click.Path(path_type=Path, dir_okay=False, resolve_path=True),
	help="Shell rc file to append the source line to.",
)
@click.option(
	"--skip-rc",
	is_flag=True,
	help="Write the completion file but do not modify shell rc files.",
)
@click.option(
	"--yes",
	"-y",
	is_flag=True,
	help="Skip the rc-file confirmation (useful in scripts or dotfile setups).",
)
@click.option(
	"--trust",
	is_flag=True,
	help="Complete the frappe commands of this bench. Tab can then run code from it.",
)
def completions(shell, path, rc_file, skip_rc, yes, trust):
	from bench.commands import bench_command

	if trust:
		bench_path = find_parent_bench(os.path.abspath("."))
		if not bench_path:
			raise click.UsageError("Run this command in a bench directory.")
		write_frappe_completion(bench_path)
		click.echo(f"Tab now completes the frappe commands of {bench_path}")
		return

	interactive = not any([shell, path, rc_file, skip_rc, yes])

	shell = shell or _detect_shell()
	if shell not in {"bash", "zsh"}:
		raise click.UsageError("Could not detect shell. Pass --bash or --zsh.")

	path = path or _default_completion_path(shell)
	rc_file = rc_file or _default_rc_file(shell)

	if interactive:
		path = Path(
			click.prompt("Completion file", default=str(path), type=str)
		).expanduser()
		if not skip_rc:
			rc_default = str(rc_file) if rc_file else ""
			rc_response = click.prompt("Shell rc file", default=rc_default, type=str)
			rc_file = Path(rc_response).expanduser() if rc_response else None

	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(generate_completion(shell, bench_command), encoding="utf-8")
	click.echo(f"Wrote completion script to {path}")
	click.echo("Run this once in each bench to complete its frappe commands:")
	click.echo("  bench completions --trust")

	if skip_rc:
		click.echo(f"Source it manually with: source {shlex.quote(str(path))}")
		return

	if rc_file is None:
		click.echo(f"Source it manually with: source {shlex.quote(str(path))}")
		return

	if not yes:
		should_update_rc = click.confirm(
			f"Append a source line to {rc_file}?", default=True
		)
		if not should_update_rc:
			click.echo(f"Source it manually with: source {shlex.quote(str(path))}")
			return

	loader_line = _loader_line(path)
	created = _ensure_line(rc_file, loader_line)
	if created:
		click.echo(f"Updated {rc_file}")
	else:
		click.echo(f"Loader already present in {rc_file}")

	click.echo("Open a new shell or source your rc file to activate completions.")


def generate_completion(shell: str, root_command: click.Command) -> str:
	commands = {}
	_collect_command_tree(root_command, (), commands)

	if shell == "bash":
		return render_bash_completion(commands)

	return render_zsh_completion(commands)


def trusted_completion_file(bench_path) -> Path:
	"""Repeat the path of the bench below the folder, so that each bench has its own file."""
	return Path(
		f"{Path.home()}/{TRUSTED_BENCHES_DIR}{Path(bench_path).resolve()}/completion.sh"
	)


def trust_new_bench(bench_path):
	"""Approve a bench without its commands. The first Tab collects them."""
	completion_file = trusted_completion_file(bench_path)
	completion_file.parent.mkdir(parents=True, exist_ok=True)
	completion_file.touch()
	os.utime(completion_file, (0, 0))


def write_frappe_completion(bench_path):
	"""Write the frappe commands of a bench. The file works in bash and zsh."""
	frappe_commands = _unique(get_env_frappe_commands(bench_path))
	if not frappe_commands:
		raise click.ClickException(f"Could not get the frappe commands of {bench_path}")

	commands = _collect_frappe_tree(bench_path, frappe_commands)
	parts = [
		f"_BENCH_FRAPPE_COMMANDS={shlex.quote(' '.join(frappe_commands))}",
		"",
		*_render_lookup_functions("_bench_frappe_", commands, "printf '%s' ''"),
	]
	completion_file = trusted_completion_file(bench_path)
	completion_file.parent.mkdir(parents=True, exist_ok=True)
	temp_file = completion_file.with_suffix(f".{os.getpid()}.tmp")
	temp_file.write_text("\n".join(parts), encoding="utf-8")
	# Another shell must never load a file that is only partly written
	temp_file.replace(completion_file)


def _get_frappe_spec_batch(bench_path) -> dict | None:
	import json
	import subprocess

	python = get_env_cmd("python", bench_path=bench_path)
	sites_path = os.path.join(bench_path, "sites")

	try:
		proc = subprocess.run(
			[python, str(_FRAPPE_SPEC_COLLECTOR)],
			cwd=sites_path,
			stdout=subprocess.PIPE,
			stderr=subprocess.DEVNULL,
			text=True,
		)
		if proc.returncode != 0 or not proc.stdout.strip():
			return None
		return json.loads(proc.stdout)
	except Exception:
		return None


def _collect_frappe_tree(bench_path, fallback_commands) -> dict:
	spec = _get_frappe_spec_batch(bench_path)

	if spec is None:
		# get_app_groups() isn't available on older frappe versions, so fall back to
		# spawning one --help subprocess per command, parallelised across each BFS level.
		return _build_frappe_tree_bfs_spec(bench_path, fallback_commands)

	if FRAPPE_KEY in spec and fallback_commands:
		spec[FRAPPE_KEY]["commands"] = _unique(
			[*spec[FRAPPE_KEY]["commands"], *fallback_commands]
		)
	return spec


def _build_frappe_tree_bfs_spec(bench_path, fallback_commands):
	from concurrent.futures import ThreadPoolExecutor

	seen = set()
	pending = [()]
	spec = {}

	with ThreadPoolExecutor() as executor:
		while pending:
			pending = _collect_frappe_bfs_level(
				executor, bench_path, pending, seen, spec, fallback_commands
			)

	return spec


def _collect_frappe_bfs_level(
	executor, bench_path, pending, seen, spec, fallback_commands
):
	paths = _unseen_frappe_paths(pending, seen)
	if not paths:
		return []

	futures = {
		executor.submit(_get_frappe_help_text, bench_path, path): path for path in paths
	}
	return _consume_frappe_help_futures(futures, spec, fallback_commands)


def _unseen_frappe_paths(pending, seen):
	paths = []
	for path in pending:
		key = _path_key((FRAPPE_KEY, *path))
		if key in seen:
			continue
		seen.add(key)
		paths.append(path)
	return paths


def _consume_frappe_help_futures(futures, spec, fallback_commands):
	from concurrent.futures import as_completed

	next_pending = []
	for future in as_completed(futures):
		path = futures[future]
		next_pending.extend(
			_record_frappe_spec_entry(path, future.result(), spec, fallback_commands)
		)
	return next_pending


def _record_frappe_spec_entry(path, help_text, spec, fallback_commands):
	parsed = _parse_click_help(help_text)
	children = _frappe_children(path, parsed["commands"], fallback_commands)
	key = _path_key((FRAPPE_KEY, *path))
	spec[key] = _frappe_spec_entry(parsed, children)
	return _child_frappe_paths(path, children)


def _frappe_children(path, commands, fallback_commands):
	if path or not fallback_commands:
		return commands
	return _unique([*commands, *fallback_commands])


def _frappe_spec_entry(parsed, children):
	value_options = _unique(parsed["value_options"])
	return {
		"commands": _unique(children),
		"options": _unique(["--help", *parsed["options"]]),
		"value_options": value_options,
		"path_options": _unique(
			[option for option in value_options if looks_like_path_option(option)]
		),
		"path_positionals": _unique(parsed["path_positionals"]),
		# Only the collector finds these. The help text fallback is rarely needed.
		"app_positionals": [],
		"site_positionals": [],
	}


def _child_frappe_paths(path, children):
	if len(path) >= MAX_FRAPPE_DEPTH:
		return []
	return [(*path, child) for child in children]


def _get_frappe_help_text(bench_path, path) -> str:
	python = get_env_cmd("python", bench_path=bench_path)
	sites_path = os.path.join(bench_path, "sites")
	args = " ".join(shlex.quote(part) for part in path)
	cmd = f"{python} -m frappe.utils.bench_helper frappe"
	if args:
		cmd = f"{cmd} {args}"
	cmd = f"{cmd} --help"
	return get_cmd_output(cmd, cwd=sites_path, _raise=False)


def _parse_click_help(help_text: str) -> dict:
	commands = []
	options = []
	value_options = []
	section = None

	for raw_line in help_text.splitlines():
		line = raw_line.rstrip()
		stripped = line.strip()

		if stripped == "Options:":
			section = "options"
			continue
		if stripped == "Commands:":
			section = "commands"
			continue
		if not stripped:
			continue
		if not line.startswith("  "):
			section = None
			continue

		if section == "commands":
			commands.append(stripped.split()[0])
			continue

		if section == "options" and stripped.startswith("-"):
			for option_text in stripped.split("  ", 1)[0].split(","):
				option_text = option_text.strip()
				if not option_text.startswith("-"):
					continue
				parts = option_text.split()
				options.append(parts[0])
				if len(parts) > 1:
					value_options.append(parts[0])

	path_positionals = []
	for raw_line in help_text.splitlines():
		stripped = raw_line.strip()
		if not stripped.startswith("Usage:"):
			continue
		path_positionals.extend(
			str(index)
			for index, token in enumerate(_usage_positional_tokens(stripped))
			if looks_like_path_name(token)
		)
		break

	return {
		"commands": _unique(commands),
		"options": _unique(options),
		"value_options": _unique(value_options),
		"path_positionals": _unique(path_positionals),
	}


def _detect_shell() -> str | None:
	shell = os.environ.get("SHELL", "").rsplit("/", 1)[-1]
	return shell if shell in {"bash", "zsh"} else None


def _default_completion_path(shell: str) -> Path:
	return Path.home() / ".config" / "bench" / f"completion.{shell}"


def _default_rc_file(shell: str) -> Path:
	return Path.home() / f".{shell}rc"


def _loader_line(path: Path) -> str:
	return f"source {shlex.quote(str(path))}"


def _ensure_line(path: Path, line: str) -> bool:
	path.parent.mkdir(parents=True, exist_ok=True)
	if path.exists():
		content = path.read_text(encoding="utf-8")
		if line in content:
			return False
	else:
		content = ""

	with path.open("a", encoding="utf-8") as handle:
		if content and not content.endswith("\n"):
			handle.write("\n")
		handle.write(line)
		handle.write("\n")

	return True


def _collect_command_tree(command: click.Command, path, commands):
	commands[_path_key(path)] = {
		**command_spec(command),
		"commands": _command_child_names(command),
	}
	for name, child in _command_map(command).items():
		_collect_command_tree(child, (*path, name), commands)


def _command_child_names(command: click.Command):
	return _unique(list(_command_map(command).keys()))


def _command_map(command: click.Command):
	return getattr(command, "commands", None) or {}


def _usage_positional_tokens(usage_line: str) -> list[str]:
	import re

	usage = usage_line.split(":", 1)[-1].strip()
	usage = re.sub(r"\[[^\]]*\]", "", usage)
	tokens = re.findall(r"\b[A-Z][A-Z0-9_-]*\b", usage)
	return [token for token in tokens if token not in {"OPTIONS", "ARGS", "COMMAND"}]


def _path_key(path) -> str:
	return " ".join(path) if path else ROOT_KEY


def _unique(values):
	return list(dict.fromkeys(value for value in values if value))


def render_bash_completion(commands: dict) -> str:
	parts = [
		"# shellcheck shell=bash",
		*_render_constants(),
		"",
		*_render_bench_lookup_functions(commands),
		_render_bash_runtime(),
		"",
		"complete -o nosort -o nospace -F _bench_completion bench",
	]
	return "\n".join(parts) + "\n"


def render_zsh_completion(commands: dict) -> str:
	parts = [
		"#compdef bench",
		"",
		*_render_constants(),
		"",
		*_render_bench_lookup_functions(commands),
		_ZSH_RUNTIME,
	]
	return "\n".join(parts) + "\n"


def _render_constants() -> list[str]:
	return [
		f"_BENCH_ROOT_KEY={shlex.quote(ROOT_KEY)}",
		f"_BENCH_FRAPPE_KEY={shlex.quote(FRAPPE_KEY)}",
		f"_BENCH_TRUSTED_BENCHES_DIR={shlex.quote(TRUSTED_BENCHES_DIR)}",
		f"_BENCH_FORWARDED_FLAGS={shlex.quote(' '.join(FORWARDED_FLAGS))}",
		f"_BENCH_FORWARDED_VALUE_OPTIONS={shlex.quote(' '.join(FORWARDED_VALUE_OPTIONS))}",
	]


def _render_bench_lookup_functions(commands: dict) -> list[str]:
	return _render_lookup_functions("_bench_", commands, '_bench_frappe_{name} "$1"')


def _render_lookup_functions(prefix: str, commands: dict, default: str) -> list[str]:
	parts = []
	for name, field in _LOOKUP_FUNCTIONS.items():
		values = {key: command[field] for key, command in commands.items()}
		function = _render_case_function(prefix + name, values, default.format(name=name))
		parts.extend([function, ""])
	return parts


def _render_case_function(name: str, mapping: dict, default: str) -> str:
	lines = [f"{name}() {{", '\tcase "$1" in']

	for key, values in mapping.items():
		joined = " ".join(values)
		lines.append(f"\t\t{shlex.quote(key)}) printf '%s' {shlex.quote(joined)} ;;")

	lines.extend([f"\t\t*) {default} ;;", "\tesac", "}"])
	return "\n".join(lines)


def _render_bash_runtime() -> str:
	return _BASH_RUNTIME_PREFIX + _BENCH_COMPLETE_FILES_BASH + _BASH_RUNTIME_SUFFIX


_BASH_RUNTIME_PREFIX = r"""_bench_find_root() {
	local dir="$PWD"

	while [[ -n "$dir" && "$dir" != "/" ]]; do
		if [[ -d "$dir/apps" && -d "$dir/sites" && -d "$dir/config" && -d "$dir/logs" ]]; then
			printf '%s\n' "$dir"
			return 0
		fi
		dir="${dir%/*}"
		if [[ -z "$dir" ]]; then
			break
		fi
	done

	return 1
}

# Load the frappe commands of the current bench, if the user has approved it.
# Collect them first, if a file that defines commands is newer than the last result.
_bench_load_frappe_commands() {
	local root
	local cache
	local file
	local outdated=0

	_BENCH_FRAPPE_COMMANDS=""
	root="$(_bench_find_root)" || return 0
	root="$(builtin cd "$root" && builtin pwd -P)"
	cache="$HOME/$_BENCH_TRUSTED_BENCHES_DIR$root/completion.sh"
	[[ -f "$cache" ]] || return 0

	# The folder is newer if one of its files was deleted
	for file in "$root"/sites/apps.txt "$root"/apps/*/*/commands{,.py,/*.py}; do
		[[ "$file" -nt "$cache" ]] && outdated=1
	done

	if (( outdated )); then
		(builtin cd "$root" && command bench completions --trust) </dev/null >/dev/null 2>&1
	fi

	source "$cache"
}

_bench_list_sites() {
	local root
	local path
	local site

	root="$(_bench_find_root)" || return 0

	for path in "$root"/sites/*/site_config.json; do
		[[ -f "$path" ]] || continue
		site="${path%/site_config.json}"
		site="${site##*/}"
		printf '%s\n' "$site"
	done
}

_bench_list_apps() {
	local root
	local path
	local app

	root="$(_bench_find_root)" || return 0

	if [[ -f "$root/sites/apps.txt" ]]; then
		# apps.txt has no newline after the last app
		while IFS= read -r path || [[ -n "$path" ]]; do
			[[ -n "$path" ]] || continue
			printf '%s\n' "$path"
		done < "$root/sites/apps.txt"
		return 0
	fi

	for path in "$root"/apps/*; do
		[[ -d "$path" ]] || continue
		app="${path##*/}"
		printf '%s\n' "$app"
	done
}

_bench_has_word() {
	local needle="$1"
	local haystack="$2"
	local word

	for word in $haystack; do
		[[ "$word" == "$needle" ]] && return 0
	done

	return 1
}

_bench_join_path() {
	if [[ "$1" == "$_BENCH_ROOT_KEY" ]]; then
		printf '%s' "$2"
		return 0
	fi

	printf '%s %s' "$1" "$2"
}

_bench_collect_completion_state() {
	local ctx="$_BENCH_ROOT_KEY"
	local positional_index=0
	local skip_next=0
	local index
	local token
	local value_opts
	local subcommands

	for ((index = 1; index < COMP_CWORD; index++)); do
		token="${COMP_WORDS[index]}"

		if (( skip_next )); then
			skip_next=0
			continue
		fi

		if [[ "$token" == "--" ]]; then
			break
		fi

		value_opts="$(_bench_value_options_for "$ctx")"
		if [[ "$ctx" == "$_BENCH_ROOT_KEY" || "$ctx" == "$_BENCH_FRAPPE_KEY" || "$ctx" == "$_BENCH_FRAPPE_KEY "* ]]; then
			value_opts="$value_opts $_BENCH_FORWARDED_VALUE_OPTIONS"
		fi

		if _bench_has_word "$token" "$value_opts"; then
			skip_next=1
			continue
		fi

		if [[ "$token" == -* ]]; then
			continue
		fi

		subcommands="$(_bench_subcommands_for "$ctx")"
		if _bench_has_word "$token" "$subcommands"; then
			ctx="$(_bench_join_path "$ctx" "$token")"
			positional_index=0
			continue
		fi

		if [[ "$ctx" == "$_BENCH_ROOT_KEY" ]] && _bench_has_word "$token" "$_BENCH_FRAPPE_COMMANDS"; then
			ctx="$(_bench_join_path "$_BENCH_FRAPPE_KEY" "$token")"
			positional_index=0
			continue
		fi

		((positional_index++))
	done

	# The current word is the value of an option, not an argument
	(( skip_next )) && positional_index=-1

	printf '%s|%s' "$ctx" "$positional_index"
}

_bench_complete_words() {
	local cur="$1"
	local words="$2"

	compopt +o nospace 2>/dev/null
	COMPREPLY=( $(compgen -W "$words" -- "$cur") )
}

# Unlike compgen -W, this does not run shell expansions on the names
_bench_complete_names() {
	local cur="$1"
	local name

	compopt +o nospace 2>/dev/null
	while IFS= read -r name; do
		[[ "$name" == "$cur"* ]] && COMPREPLY+=("$name")
	done
}

_bench_complete_apps() {
	_bench_complete_names "$1" < <(_bench_list_apps)
}

_bench_complete_sites() {
	_bench_complete_names "$1" < <(_bench_list_sites)
}

_bench_has_position() {
	local index="$1"
	local position

	for position in $2; do
		[[ "$position" == "$index" ]] && return 0
		[[ "$position" == *+ ]] && (( index >= ${position%+} )) && return 0
	done

	return 1
}

"""

_BENCH_COMPLETE_FILES_BASH = r"""_bench_expand_tilde() {
	local cur="$1"

	if [[ "$cur" == "~" || "$cur" == "~/"* ]]; then
		printf '%s' "${cur/#\~/$HOME}"
		return 0
	fi

	printf '%s' "$cur"
}

_bench_complete_files() {
	local cur="$1"
	local expanded
	local use_tilde=0
	local i

	if [[ "$cur" == "~" || "$cur" == "~/"* ]]; then
		use_tilde=1
	fi

	expanded="$(_bench_expand_tilde "$cur")"

	compopt -o filenames 2>/dev/null
	COMPREPLY=()
	while IFS= read -r path; do
		COMPREPLY+=("$path")
	done < <(compgen -f -- "$expanded")

	for ((i = 0; i < ${#COMPREPLY[@]}; i++)); do
		if [[ -d "${COMPREPLY[i]}" && "${COMPREPLY[i]}" != */ ]]; then
			COMPREPLY[i]+=/
		fi

		if (( use_tilde )) && [[ "${COMPREPLY[i]}" == "$HOME"/* || "${COMPREPLY[i]}" == "$HOME" ]]; then
			COMPREPLY[i]="~${COMPREPLY[i]#$HOME}"
		fi
	done
}

"""

_ZSH_RUNTIME = r"""_bench_find_root() {
	local dir=$PWD

	while [[ -n $dir && $dir != / ]]; do
		if [[ -d $dir/apps && -d $dir/sites && -d $dir/config && -d $dir/logs ]]; then
			print -r -- $dir
			return 0
		fi
		dir=${dir:h}
	done

	return 1
}

# Load the frappe commands of the current bench, if the user has approved it.
# Collect them first, if a file that defines commands is newer than the last result.
_bench_load_frappe_commands() {
	local root cache file
	local outdated=0

	_BENCH_FRAPPE_COMMANDS=""
	root=$(_bench_find_root) || return 0
	root=$(builtin cd -q $root && builtin pwd -P)
	cache=$HOME/$_BENCH_TRUSTED_BENCHES_DIR$root/completion.sh
	[[ -f $cache ]] || return 0

	# The folder is newer if one of its files was deleted
	for file in $root/sites/apps.txt $root/apps/*/*/commands{,.py,/*.py}(N); do
		[[ $file -nt $cache ]] && outdated=1
	done

	if (( outdated )); then
		(builtin cd -q $root && command bench completions --trust) </dev/null >/dev/null 2>&1
	fi

	source $cache
}

_bench_list_sites() {
	local root site_config site

	root=$(_bench_find_root) || return 0

	for site_config in $root/sites/*/site_config.json(N); do
		site=${site_config:h:t}
		print -r -- $site
	done
}

_bench_list_apps() {
	local root app line

	root=$(_bench_find_root) || return 0

	if [[ -f $root/sites/apps.txt ]]; then
		# apps.txt has no newline after the last app
		while IFS= read -r line || [[ -n $line ]]; do
			[[ -n $line ]] || continue
			print -r -- $line
		done < $root/sites/apps.txt
		return 0
	fi

	for app in $root/apps/*(N/); do
		print -r -- ${app:t}
	done
}

_bench_has_word() {
	(( $# )) || return 1
	local needle=$1
	shift
	local word

	for word in "$@"; do
		[[ $word == $needle ]] && return 0
	done

	return 1
}

_bench_join_path() {
	if [[ $1 == $_BENCH_ROOT_KEY ]]; then
		print -r -- $2
		return 0
	fi

	print -r -- $1 $2
}

_bench_collect_completion_state() {
	local ctx=$_BENCH_ROOT_KEY
	local positional_index=0
	local skip_next=0
	local i token value_opts subcommands

	for (( i = 2; i < CURRENT; i++ )); do
		token=$words[i]

		if (( skip_next )); then
			skip_next=0
			continue
		fi

		if [[ $token == -- ]]; then
			break
		fi

		value_opts=(${(z)"$(_bench_value_options_for "$ctx")"})
		if [[ $ctx == $_BENCH_ROOT_KEY || $ctx == $_BENCH_FRAPPE_KEY || $ctx == $_BENCH_FRAPPE_KEY\ * ]]; then
			value_opts+=(${(z)_BENCH_FORWARDED_VALUE_OPTIONS})
		fi

		if _bench_has_word $token $value_opts; then
			skip_next=1
			continue
		fi

		if [[ $token == -* ]]; then
			continue
		fi

		subcommands=(${(z)"$(_bench_subcommands_for "$ctx")"})
		if _bench_has_word $token $subcommands; then
			ctx=$(_bench_join_path "$ctx" "$token")
			positional_index=0
			continue
		fi

		if [[ $ctx == $_BENCH_ROOT_KEY ]] && _bench_has_word $token ${(z)_BENCH_FRAPPE_COMMANDS}; then
			ctx=$(_bench_join_path "$_BENCH_FRAPPE_KEY" "$token")
			positional_index=0
			continue
		fi

		(( positional_index++ ))
	done

	# The current word is the value of an option, not an argument
	(( skip_next )) && positional_index=-1

	print -r -- $ctx\|$positional_index
}

_bench_complete_apps() {
	local -a apps

	apps=(${(@f)"$(_bench_list_apps)"})
	[[ ${#apps[@]} -gt 0 ]] && _describe -t apps app apps
}

_bench_complete_sites() {
	local -a sites

	sites=(${(@f)"$(_bench_list_sites)"})
	[[ ${#sites[@]} -gt 0 ]] && _describe -t sites site sites
}

_bench_has_position() {
	local index=$1
	shift
	local position

	for position in "$@"; do
		[[ $position == $index ]] && return 0
		[[ $position == *+ ]] && (( index >= ${position%+} )) && return 0
	done

	return 1
}

_bench() {
	local curcontext=$curcontext state
	local cur prev ctx positional_index
	local -a state_parts options subcommands path_options path_positionals words_list

	cur=$words[CURRENT]
	(( CURRENT > 2 )) && prev=$words[CURRENT-1]

	case $prev in
		(--site|-s|--parallel-site)
			_bench_complete_sites
			return $?
			;;
		(--app|--apps|--install-app)
			_bench_complete_apps
			return $?
			;;
	esac

	_bench_load_frappe_commands
	state_parts=("${(@s:|:)$(_bench_collect_completion_state)}")
	ctx=$state_parts[1]
	positional_index=$state_parts[2]

	path_options=(${(z)"$(_bench_path_options_for "$ctx")"})
	if _bench_has_word $prev $path_options; then
		_files
		return $?
	fi

	path_positionals=(${(z)"$(_bench_path_positionals_for "$ctx")"})
	if [[ $cur != -* ]] && _bench_has_word $positional_index $path_positionals; then
		_files
		return $?
	fi

	if [[ $cur != -* ]] && _bench_has_position $positional_index ${(z)"$(_bench_app_positionals_for "$ctx")"}; then
		_bench_complete_apps
		return $?
	fi

	if [[ $cur != -* ]] && _bench_has_position $positional_index ${(z)"$(_bench_site_positionals_for "$ctx")"}; then
		_bench_complete_sites
		return $?
	fi

	options=(${(z)"$(_bench_options_for "$ctx")"})
	subcommands=(${(z)"$(_bench_subcommands_for "$ctx")"})

	if [[ $ctx == $_BENCH_ROOT_KEY ]]; then
		subcommands+=(${(z)_BENCH_FRAPPE_COMMANDS})
		options+=(${(z)_BENCH_FORWARDED_FLAGS})
		options+=(${(z)_BENCH_FORWARDED_VALUE_OPTIONS})
	elif [[ $ctx == $_BENCH_FRAPPE_KEY || $ctx == $_BENCH_FRAPPE_KEY\ * ]]; then
		options+=(${(z)_BENCH_FORWARDED_FLAGS})
		options+=(${(z)_BENCH_FORWARDED_VALUE_OPTIONS})
	fi

	if [[ $cur == -* ]]; then
		[[ ${#options[@]} -gt 0 ]] && _describe -t options option options
		return $?
	fi

	words_list=($subcommands $options)
	[[ ${#words_list[@]} -gt 0 ]] && _describe -t commands command words_list
}

compdef _bench bench
"""

_BASH_RUNTIME_SUFFIX = r"""_bench_completion() {
	local cur="${COMP_WORDS[COMP_CWORD]}"
	local prev=""
	local ctx
	local positional_index=0
	local words
	local options
	local subcommands
	local path_options
	local path_positionals
	local state

	COMPREPLY=()

	if (( COMP_CWORD > 0 )); then
		prev="${COMP_WORDS[COMP_CWORD-1]}"
	fi

	case "$prev" in
		--site|-s|--parallel-site)
			_bench_complete_sites "$cur"
			return 0
			;;
		--app|--apps|--install-app)
			_bench_complete_apps "$cur"
			return 0
			;;
	esac

	_bench_load_frappe_commands
	state="$(_bench_collect_completion_state)"
	ctx="${state%|*}"
	positional_index="${state##*|}"

	path_options="$(_bench_path_options_for "$ctx")"
	if _bench_has_word "$prev" "$path_options"; then
		_bench_complete_files "$cur"
		return 0
	fi

	path_positionals="$(_bench_path_positionals_for "$ctx")"
	if [[ "$cur" != -* ]] && _bench_has_word "$positional_index" "$path_positionals"; then
		_bench_complete_files "$cur"
		return 0
	fi

	if [[ "$cur" != -* ]] && _bench_has_position "$positional_index" "$(_bench_app_positionals_for "$ctx")"; then
		_bench_complete_apps "$cur"
		return 0
	fi

	if [[ "$cur" != -* ]] && _bench_has_position "$positional_index" "$(_bench_site_positionals_for "$ctx")"; then
		_bench_complete_sites "$cur"
		return 0
	fi

	options="$(_bench_options_for "$ctx")"
	subcommands="$(_bench_subcommands_for "$ctx")"

	if [[ "$ctx" == "$_BENCH_ROOT_KEY" ]]; then
		subcommands="$subcommands $_BENCH_FRAPPE_COMMANDS"
		options="$options $_BENCH_FORWARDED_FLAGS $_BENCH_FORWARDED_VALUE_OPTIONS"
	elif [[ "$ctx" == "$_BENCH_FRAPPE_KEY" || "$ctx" == "$_BENCH_FRAPPE_KEY "* ]]; then
		options="$options $_BENCH_FORWARDED_FLAGS $_BENCH_FORWARDED_VALUE_OPTIONS"
	fi

	if [[ "$cur" == -* ]]; then
		words="$options"
	else
		words="$subcommands $options"
	fi

	_bench_complete_words "$cur" "$words"
	return 0
}"""
