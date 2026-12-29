import click


_PATH_NAME_HINTS = ("path", "file", "certificate", "sql", "clone_from")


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
	}


def _dedupe(values):
	return list(dict.fromkeys(values))
