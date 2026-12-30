import click


_PATH_NAME_HINTS = ("path", "file", "certificate", "sql", "clone_from")

_APP_ARGUMENTS = {"app", "apps", "app_name", "source_app", "target_app"}
_SITE_ARGUMENTS = {"site"}

# Their arguments look like an app or site, but take a new name or a Studio App.
# A tuple, because bench commands with aliases have an unhashable list as name.
_COMMANDS_WITHOUT_APP_OR_SITE = ("new-app", "make-app", "new-site", "build-studio-app")


def normalize_param_name(name: str) -> str:
	return name.lower().replace("-", "_")


def looks_like_path_name(name: str) -> bool:
	normalized = normalize_param_name(name)
	return any(hint in normalized for hint in _PATH_NAME_HINTS)


def looks_like_path_option(option: str) -> bool:
	return looks_like_path_name(option.lstrip("-"))


def param_expects_path(param) -> bool:
	if isinstance(param.type, click.Path):
		return True

	names = []
	if isinstance(param, click.Option):
		if param.name:
			names.append(param.name)
		names.extend(option.lstrip("-") for option in param.opts)
	elif isinstance(param, click.Argument) and param.name:
		names.append(param.name)

	return any(looks_like_path_name(name) for name in names)


def command_spec(command) -> dict:
	"""Describe the options and arguments of a single command."""
	options = ["--help"]
	value_options = []
	path_options = []

	for param in command.params:
		if not isinstance(param, click.Option):
			continue

		flags = [*param.opts, *param.secondary_opts]
		if not param.hidden:
			options.extend(flags)
		if param.is_flag or param.nargs == 0:
			continue

		value_options.extend(flags)
		if param_expects_path(param):
			path_options.extend(flags)

	arguments = [param for param in command.params if isinstance(param, click.Argument)]
	return {
		"options": _dedupe(options),
		"value_options": _dedupe(value_options),
		"path_options": _dedupe(path_options),
		"path_positionals": [
			str(index)
			for index, argument in enumerate(arguments)
			if param_expects_path(argument)
		],
		"app_positionals": _positionals_named(_APP_ARGUMENTS, command, arguments),
		"site_positionals": _positionals_named(_SITE_ARGUMENTS, command, arguments),
	}


def _positionals_named(names, command, arguments):
	"""Return the matching positions. "1+" stands for position 1 and all later ones."""
	if command.name in _COMMANDS_WITHOUT_APP_OR_SITE:
		return []

	return [
		f"{index}+" if argument.nargs == -1 else str(index)
		for index, argument in enumerate(arguments)
		if normalize_param_name(argument.name) in names
	]


def _dedupe(values):
	return list(dict.fromkeys(values))
