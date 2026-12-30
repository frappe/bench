"""Mask secrets in commands before they are logged or printed."""

import re
from shlex import split

REDACTED = "********"
SECRET_HINTS = (
	"password",
	"passwd",
	"pwd",
	"passphrase",
	"credential",
	"secret",
	"token",
	"encryption",
)
CONFIG_OPTIONS = ("-c", "--config")
SHORT_PASSWORD_COMMANDS = ("worker", "mariadb", "db-console")
REDIS_HOST_COMMANDS = (
	"set-redis-cache-host",
	"set-redis-queue-host",
	"set-redis-socketio-host",
)
COMMANDS = (
	"set-admin-password",
	"set-password",
	"set-config",
	"set-common-config",
	*SHORT_PASSWORD_COMMANDS,
	*REDIS_HOST_COMMANDS,
)
URL_CREDENTIALS = re.compile(r"://[^\s/]+@")
URL_SECRET_PARAMS = re.compile(
	rf"([?&][^=&\s]*(?:{'|'.join(SECRET_HINTS)}|key|sig|signature)=)[^&#\s]+",
	re.IGNORECASE,
)


def redact_command(cmd: str) -> str:
	try:
		args = split(cmd)
	except ValueError:  # unbalanced quotes
		args = cmd.split()

	redacted = redact_secrets(args)
	return cmd if redacted == args else " ".join(redacted)


def redact_secrets(args: list[str]) -> list[str]:
	redacted, command = [], None
	mask_next = mask_rest = False

	for arg in args:
		if command == "set-common-config" and arg in CONFIG_OPTIONS:
			mask_rest = False  # the next key follows
		elif command == "set-common-config" and (
			redacted[-1] in CONFIG_OPTIONS or arg.startswith("--config=")
		):
			mask_rest = is_secret_key(arg)
		elif mask_next:
			arg, mask_next = REDACTED, False
		elif mask_rest:
			# Mask all of the rest: a password can start with "-" or contain unquoted spaces.
			arg = arg if arg == "--logout-all-sessions" else REDACTED
		elif arg.startswith("-"):
			arg, mask_next = redact_option(command, arg)
		elif command == "set-password":
			mask_rest = True  # this is the user, the password follows
		elif command == "set-config":
			mask_rest = is_secret_key(arg)
		elif command in REDIS_HOST_COMMANDS and "@" in arg:
			arg = f"{REDACTED}@{arg.rpartition('@')[2]}"
		elif arg in COMMANDS:
			command = arg
			mask_rest = command == "set-admin-password"

		redacted.append(redact_url(arg))

	return redacted


def redact_option(command: str | None, arg: str) -> tuple[str, bool]:
	"""Return the option to log and whether the next argument is its secret value"""
	if command in SHORT_PASSWORD_COMMANDS and arg.startswith("-p"):
		return (arg, True) if arg == "-p" else (f"-p{REDACTED}", False)

	option, has_value, _ = arg.partition("=")
	if not option.startswith("--") or not is_secret(option):
		return arg, False
	return (f"{option}={REDACTED}", False) if has_value else (arg, True)


def redact_url(text: str) -> str:
	text = URL_CREDENTIALS.sub(f"://{REDACTED}@", text)
	return URL_SECRET_PARAMS.sub(rf"\1{REDACTED}", text)


def is_secret_key(config_key: str) -> bool:
	return is_secret(config_key) or config_key.lower().endswith("key")


def is_secret(name: str) -> bool:
	return any(hint in name.lower() for hint in SECRET_HINTS)
