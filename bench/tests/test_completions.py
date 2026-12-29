import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import mock_open, patch

import click
from click.testing import CliRunner

from bench.cli import change_dir
from bench.commands import bench_command
from bench.commands.completion_utils import command_spec
from bench.commands.completions import (
	_loader_line,
	looks_like_path_name,
	looks_like_path_option,
	_parse_click_help,
	generate_completion,
	trusted_completion_file,
	write_frappe_completion,
)


def _run_zsh_completion(
	script_path: str, words: list[str], cwd: str | None = None, env=None
):
	quoted_words = " ".join(shlex.quote(word) for word in words)
	command = (
		f"autoload -Uz compinit; compinit -C; "
		f"source {shlex.quote(script_path)}; "
		'_files() { compadd "$HOME/downloads/backup.sql.gz"; }; '
		'compadd() { reply=("$@"); }; '
		f"words=({quoted_words}); CURRENT={len(words)}; curcontext=:bench:; "
		"_bench; printf '%s\\n' \"${reply[@]}\""
	)
	return subprocess.run(
		["zsh", "-c", command],
		check=True,
		capture_output=True,
		text=True,
		cwd=cwd,
		env=env,
	)


def _frappe_root_help(commands: list[str]) -> str:
	return (
		"Usage: frappe [OPTIONS] COMMAND [ARGS]...\n\n"
		"Options:\n"
		"  --site TEXT\n"
		"  --help      Show this message and exit.\n\n"
		"Commands:\n" + "".join(f"  {command}\n" for command in commands)
	)


def _frappe_command_help(command: str, usage: str = "[OPTIONS]", options=()) -> str:
	return (
		f"Usage: frappe {command} {usage}\n\n"
		"Options:\n"
		+ "".join(f"  {option}\n" for option in options)
		+ "  --help              Show this message and exit.\n"
	)


def _fake_frappe_help(
	commands: list[str], help_by_command: dict[str, str] | None = None
):
	help_by_command = help_by_command or {}

	def fake_help(cmd, cwd=".", _raise=True):
		for command, help_text in help_by_command.items():
			if f"frappe {command} --help" in cmd:
				return help_text
		return _frappe_root_help(commands)

	return fake_help


@contextmanager
def _mock_frappe_completion(
	commands: list[str], help_by_command: dict[str, str] | None = None
):
	with tempfile.TemporaryDirectory() as bench_dir:
		bench_path = Path(bench_dir)
		for folder in ("apps", "sites", "config", "logs"):
			(bench_path / folder).mkdir()

		with (
			patch.dict(os.environ, {"HOME": bench_dir}),
			patch(
				"bench.commands.completions.get_env_frappe_commands",
				return_value=commands,
			),
			patch("bench.commands.completions.get_env_cmd", return_value="python"),
			patch(
				"bench.commands.completions._get_frappe_spec_batch", return_value=None
			),
			patch(
				"bench.commands.completions.get_cmd_output",
				side_effect=_fake_frappe_help(commands, help_by_command),
			),
		):
			write_frappe_completion(bench_path)
			yield bench_path


def _generate_frappe_completion(
	commands: list[str],
	help_by_command: dict[str, str] | None = None,
) -> str:
	with _mock_frappe_completion(commands, help_by_command) as bench_path:
		return trusted_completion_file(bench_path).read_text()


@contextmanager
def _temporary_completion_script(script: str, suffix: str):
	with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False) as handle:
		handle.write(script)
		script_path = handle.name

	try:
		yield script_path
	finally:
		Path(script_path).unlink(missing_ok=True)


def _run_bash_completion_script(
	script: str,
	command: str,
	cwd: str | Path | None = None,
	env=None,
):
	with _temporary_completion_script(script, ".sh") as script_path:
		return subprocess.run(
			[
				"bash",
				"-c",
				f"source {shlex.quote(script_path)} >/dev/null 2>&1 || true; {command}",
			],
			check=True,
			capture_output=True,
			text=True,
			cwd=cwd,
			env=env,
		)


class TestBenchCompletionGeneration(unittest.TestCase):
	def assertContainsAll(self, script: str, snippets):
		for snippet in snippets:
			with self.subTest(snippet=snippet):
				self.assertIn(snippet, script)

	def assertContainsNone(self, script: str, snippets):
		for snippet in snippets:
			with self.subTest(snippet=snippet):
				self.assertNotIn(snippet, script)

	def test_bash_completion_is_shell_only(self):
		script = generate_completion("bash", bench_command)

		self.assertContainsAll(
			script,
			[
				"_bench_subcommands_for()",
				"complete -o nosort -o nospace -F _bench_completion bench",
			],
		)
		self.assertContainsNone(script, ["_BENCH_COMPLETE"])

	def test_generation_embeds_current_frappe_commands(self):
		script = _generate_frappe_completion(
			["migrate", "list-apps", "migrate"],
			{
				"migrate": _frappe_command_help(
					"migrate",
					options=["--skip-failing TEXT"],
				),
				"list-apps": _frappe_command_help(
					"list-apps",
					options=["--format TEXT"],
				),
			},
		)

		self.assertIn("_BENCH_FRAPPE_COMMANDS='migrate list-apps'", script)
		self.assertIn("__frappe__) printf '%s' 'migrate list-apps'", script)
		self.assertIn("__frappe__) printf '%s' '--help --site'", script)
		self.assertIn(
			"'__frappe__ migrate') printf '%s' '--help --skip-failing'", script
		)

	def test_zsh_completion_uses_native_compdef(self):
		script = generate_completion("zsh", bench_command)

		self.assertContainsAll(
			script,
			["#compdef bench", "compdef _bench bench", "_bench() {", "_files"],
		)
		self.assertContainsNone(
			script,
			[
				"bashcompinit",
				"emulate -L sh",
				"_bench_completion()",
				"complete -o nosort",
				"_bench_path_match_candidates()",
			],
		)

	def test_runtime_avoids_external_coreutils(self):
		script = generate_completion("bash", bench_command)

		self.assertContainsNone(script, ["tr '\\n' ' '", "dirname", "basename"])

	def test_bash_completion_includes_file_path_helpers(self):
		script = generate_completion("bash", bench_command)

		self.assertContainsAll(
			script,
			[
				"_bench_path_options_for()",
				"_bench_path_positionals_for()",
				"_bench_complete_files()",
				"compgen -f",
				"complete -o nosort -o nospace -F _bench_completion bench",
				"_bench_expand_tilde()",
				'COMPREPLY[i]="~${COMPREPLY[i]#$HOME}"',
			],
		)
		self.assertContainsNone(
			script,
			['matches=("$dir"/${base}*(N))', "_bench_path_match_candidates()"],
		)

	def test_bench_init_registers_path_completion(self):
		script = generate_completion("bash", bench_command)

		self.assertContainsAll(
			script,
			["init) printf '%s' 0", "--frappe-path", "--clone-from"],
		)

	def test_help_fallback_detects_path_options_and_positionals(self):
		parsed = _parse_click_help(
			"Usage: bench restore [OPTIONS] SQL-FILE-PATH\n\n"
			"Options:\n"
			"  --with-public-files PATH\n"
			"  --with-private-files PATH\n"
			"  --help              Show this message and exit.\n"
		)

		self.assertEqual(parsed["path_positionals"], ["0"])
		self.assertEqual(
			parsed["value_options"],
			["--with-public-files", "--with-private-files"],
		)
		self.assertTrue(looks_like_path_option("--with-public-files"))
		self.assertTrue(looks_like_path_option("--backup-path"))
		self.assertFalse(looks_like_path_option("--format"))

	def test_hidden_options_are_not_suggested(self):
		options = [click.Option(["--visible"]), click.Option(["--secret"], hidden=True)]
		spec = command_spec(click.Command("example", params=options))

		self.assertEqual(spec["options"], ["--help", "--visible"])
		self.assertEqual(spec["value_options"], ["--visible", "--secret"])

	def test_path_name_heuristics(self):
		self.assertTrue(looks_like_path_name("sql-file-path"))
		self.assertTrue(looks_like_path_name("ssl-certificate-key"))
		self.assertTrue(looks_like_path_name("clone-from"))
		self.assertFalse(looks_like_path_name("format"))

	def test_frappe_restore_path_completion_via_help_fallback(self):
		script = _generate_frappe_completion(
			["restore", "backup"],
			{
				"restore": _frappe_command_help(
					"restore",
					"[OPTIONS] SQL-FILE-PATH",
					["--with-public-files PATH", "--with-private-files PATH"],
				),
				"backup": _frappe_command_help(
					"backup",
					options=["--backup-path PATH"],
				),
			},
		)

		self.assertIn("'__frappe__ restore') printf '%s' 0", script)
		self.assertIn("--with-public-files", script)
		self.assertIn("--with-private-files", script)
		self.assertIn("--backup-path", script)

	def test_runtime_resolves_frappe_subcommand_context(self):
		with _mock_frappe_completion(["restore"]) as bench_dir:
			script = generate_completion("bash", bench_command)

			self.assertIn(
				'ctx="$(_bench_join_path "$_BENCH_FRAPPE_KEY" "$token")"',
				script,
			)

			result = _run_bash_completion_script(
				script,
				"COMP_WORDS=(bench restore ''); COMP_CWORD=2; "
				"_bench_load_frappe_commands; _bench_collect_completion_state",
				cwd=bench_dir,
			)

		self.assertEqual(result.stdout.strip(), "__frappe__ restore|0")

	def test_runtime_completes_files_for_restore(self):
		with _mock_frappe_completion(
			["restore"],
			{
				"restore": _frappe_command_help(
					"restore",
					"[OPTIONS] SQL-FILE-PATH",
					["--with-public-files PATH"],
				),
			},
		) as bench_dir:
			script = generate_completion("bash", bench_command)

			result = _run_bash_completion_script(
				script,
				"touch marker-restore-test; "
				"COMP_WORDS=(bench restore ''); COMP_CWORD=2; "
				"_bench_completion; "
				'printf "%s\\n" "${COMPREPLY[@]}"',
				cwd=bench_dir,
			)

		self.assertIn("marker-restore-test", result.stdout.splitlines())

	def test_runtime_appends_slash_to_completed_directories(self):
		with _mock_frappe_completion(
			["restore"],
			{"restore": _frappe_command_help("restore", "[OPTIONS] SQL-FILE-PATH")},
		) as bench_dir:
			(bench_dir / "nested-dir").mkdir()
			script = generate_completion("bash", bench_command)

			result = _run_bash_completion_script(
				script,
				"COMP_WORDS=(bench restore nested); COMP_CWORD=2; "
				"COMP_WORDS+=( '' ); COMP_CWORD=2; "
				"_bench_completion; "
				'printf "%s\\n" "${COMPREPLY[@]}"',
				cwd=bench_dir,
			)

		self.assertIn("nested-dir/", result.stdout.splitlines())

	def test_runtime_completes_tilde_paths_after_forwarded_site(self):
		with _mock_frappe_completion(
			["restore"],
			{"restore": _frappe_command_help("restore", "[OPTIONS] SQL-FILE-PATH")},
		) as bench_dir:
			downloads = bench_dir / "downloads"
			downloads.mkdir()
			(downloads / "backup.sql.gz").write_text("x", encoding="utf-8")
			script = generate_completion("bash", bench_command)

			result = _run_bash_completion_script(
				script,
				"COMP_WORDS=(bench restore --site mysite '~/downloads/b'); COMP_CWORD=4; "
				"_bench_completion; "
				'printf "%s\\n" "${COMPREPLY[@]}"',
				cwd=bench_dir,
				env={**os.environ, "HOME": str(bench_dir)},
			)

		self.assertIn("~/downloads/backup.sql.gz", result.stdout.splitlines())

	def test_zsh_runtime_resolves_frappe_subcommand_context(self):
		script = generate_completion("zsh", bench_command)

		with (
			_mock_frappe_completion(["restore"]) as bench_dir,
			_temporary_completion_script(script, ".zsh") as script_path,
		):
			result = subprocess.run(
				[
					"zsh",
					"-c",
					f"source {shlex.quote(script_path)}; "
					"words=(bench restore); CURRENT=3; "
					"_bench_load_frappe_commands; _bench_collect_completion_state",
				],
				check=True,
				capture_output=True,
				text=True,
				cwd=bench_dir,
			)

		self.assertEqual(result.stdout.strip(), "__frappe__ restore|0")

	def test_zsh_completion_handles_partial_command_without_error(self):
		script = generate_completion("zsh", bench_command)

		with _temporary_completion_script(script, ".zsh") as script_path:
			result = _run_zsh_completion(script_path, ["bench", "rest"])

		self.assertNotIn("_bench_has_word", result.stderr)
		self.assertEqual(result.returncode, 0)

	def test_zsh_completion_uses_tilde_paths_after_forwarded_site(self):
		with _mock_frappe_completion(
			["restore"],
			{"restore": _frappe_command_help("restore", "[OPTIONS] SQL-FILE-PATH")},
		) as bench_dir:
			downloads = bench_dir / "downloads"
			downloads.mkdir()
			(downloads / "backup.sql.gz").write_text("x", encoding="utf-8")
			script = generate_completion("zsh", bench_command)

			with _temporary_completion_script(script, ".zsh") as script_path:
				result = _run_zsh_completion(
					script_path,
					["bench", "restore", "--site", "mysite", "~/downloads/b"],
					cwd=bench_dir,
					env={**os.environ, "HOME": str(bench_dir)},
				)

		self.assertTrue(
			any("backup.sql.gz" in line for line in result.stdout.splitlines()),
			result.stdout,
		)

	def test_non_interactive_writes_script_and_rc_loader(self):
		runner = CliRunner()
		with runner.isolated_filesystem():
			completion_path = Path("completion.zsh").resolve()
			rc_path = Path(".zshrc").resolve()

			result = runner.invoke(
				bench_command,
				[
					"completions",
					"--zsh",
					"--path",
					str(completion_path),
					"--rc-file",
					str(rc_path),
					"--yes",
				],
			)

			self.assertEqual(result.exit_code, 0)
			self.assertTrue(completion_path.exists())
			self.assertTrue(rc_path.exists())
			self.assertIn(_loader_line(completion_path), rc_path.read_text())


# Stands in for frappe.utils.bench_helper, so that the real collector can run
FAKE_BENCH_HELPER = """
import json
from click import Argument, Command, Group, Option

frappe = Group("frappe", commands=[
	Command("use", params=[Argument(["site"])]),
	Command("install-app", params=[Argument(["apps"], nargs=-1)]),
	Command("migrate-translations", params=[
		Argument(["source-app"]), Argument(["target-app"])
	]),
	Command("build", params=[Option(["--apps"])]),
	Command("run-ui-tests", params=[
		Argument(["app"]), Option(["--parallel-site"], multiple=True)
	]),
	Command("new-site", params=[
		Argument(["site"]), Option(["--install-app"], multiple=True)
	]),
	Command("make-app", params=[Argument(["destination"]), Argument(["app_name"])]),
	Command("build-studio-app", params=[Argument(["app_name"])]),
])


def get_app_groups():
	return {"frappe": frappe}


if __name__ == "__main__":
	print(json.dumps(list(frappe.commands)))
"""


def _write_executable(path: Path, command: str):
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
	path.chmod(0o755)


def _create_bench(path: Path, bench_helper: str):
	"""Create a bench with a fake frappe that is importable by env/bin/python."""
	for folder in ("sites", "config/pids", "logs", "apps/frappe/frappe/utils"):
		(path / folder).mkdir(parents=True)

	frappe = path / "apps" / "frappe" / "frappe"
	(frappe / "__init__.py").touch()
	(frappe / "utils" / "__init__.py").touch()
	(frappe / "utils" / "bench_helper.py").write_text(bench_helper)
	(frappe / "commands").mkdir()
	(frappe / "commands" / "__init__.py").touch()
	(frappe / "commands" / "extra.py").touch()

	python = (
		f"env PYTHONPATH={shlex.quote(str(frappe.parent))} {shlex.quote(sys.executable)}"
	)
	_write_executable(path / "env" / "bin" / "python", python)


class TestAppAndSiteCompletion(unittest.TestCase):
	APPS = ["frappe", "erpnext"]
	SITES = ["one.localhost", "two.localhost"]

	@classmethod
	def setUpClass(cls):
		temp_dir = tempfile.TemporaryDirectory()
		cls.addClassCleanup(temp_dir.cleanup)
		cls.bench_path = Path(temp_dir.name).resolve()

		_create_bench(cls.bench_path, FAKE_BENCH_HELPER)
		# Like BenchApps.sync(): no newline after the last app
		(cls.bench_path / "sites" / "apps.txt").write_text("\n".join(cls.APPS))
		for site in cls.SITES:
			(cls.bench_path / "sites" / site).mkdir()
			(cls.bench_path / "sites" / site / "site_config.json").write_text("{}")

		home = patch.dict(os.environ, {"HOME": temp_dir.name})
		home.start()
		cls.addClassCleanup(home.stop)

		write_frappe_completion(cls.bench_path)
		cls.scripts = {
			shell: generate_completion(shell, bench_command) for shell in ("bash", "zsh")
		}

	def complete(self, shell: str, *words: str) -> list[str]:
		"""Return the suggestions for the last word."""
		words = ["bench", *words]
		quoted_words = " ".join(shlex.quote(word) for word in words)
		if shell == "bash":
			command = (
				f"COMP_WORDS=({quoted_words}); COMP_CWORD={len(words) - 1}; "
				"_bench_completion; printf '%s\\n' \"${COMPREPLY[@]}\""
			)
		else:
			command = (
				"_files() { print FILES; }; "
				'_describe() { print -rl -- "${(@P)4}"; }; '
				f"words=({quoted_words}); CURRENT={len(words)}; _bench"
			)

		with _temporary_completion_script(self.scripts[shell], f".{shell}") as script_path:
			result = subprocess.run(
				[
					shell,
					"-c",
					f"compdef() {{ :; }}; source {shlex.quote(script_path)} 2>/dev/null; {command}",
				],
				capture_output=True,
				text=True,
				cwd=self.bench_path,
			)
		return result.stdout.split()

	def assertSuggests(self, expected: list[str], commands: list[str]):
		"""Complete the word after each command."""
		for shell in ("bash", "zsh"):
			for command in commands:
				with self.subTest(shell=shell, command=command):
					suggestions = self.complete(shell, *command.split(), "")
					self.assertEqual(suggestions, expected)

	def assertSuggestsNoNames(self, commands: list[str]):
		names = {*self.APPS, *self.SITES}
		for shell in ("bash", "zsh"):
			for command in commands:
				with self.subTest(shell=shell, command=command):
					suggestions = self.complete(shell, *command.split(), "")
					self.assertIn("--help", suggestions)
					self.assertFalse(names.intersection(suggestions))

	def test_app_arguments(self):
		self.assertSuggests(
			self.APPS,
			[
				"remove-app",
				"rm",
				"exclude-app",
				"include-app",
				"remote-reset-url",
				"migrate-translations",
				"migrate-translations frappe",
				"run-ui-tests",
			],
		)

	def test_variadic_app_arguments(self):
		self.assertSuggests(
			self.APPS,
			[
				"install-app",
				"install-app frappe",
				"--site one.localhost install-app frappe erpnext",
				"switch-to-branch develop",
				"switch-to-branch develop frappe",
				"setup requirements",
				"setup requirements --dev frappe",
			],
		)

	def test_app_options(self):
		self.assertSuggests(
			self.APPS,
			[
				"update --apps",
				"build --apps",
				"new-site new.localhost --install-app",
			],
		)

	def test_site_arguments_and_options(self):
		self.assertSuggests(
			self.SITES,
			[
				"use",
				"set-nginx-port",
				"set-ssl-certificate",
				"set-ssl-key",
				"set-url-root",
				"setup lets-encrypt",
				"--site",
				"run-ui-tests frappe --parallel-site",
			],
		)

	def test_other_arguments_get_no_app_or_site(self):
		self.assertSuggestsNoNames(
			[
				"switch-to-branch",
				"set-nginx-port one.localhost",
				"use one.localhost",
				"new-app",
				"make-app .",
				"new-site",
				"build-studio-app",
				"setup lets-encrypt --custom-server",
				"app-cache --remove-app",
			]
		)

	def test_options_complete_at_app_argument(self):
		for shell in ("bash", "zsh"):
			with self.subTest(shell=shell):
				suggestions = self.complete(shell, "remove-app", "--")
				self.assertIn("--no-backup", suggestions)
				self.assertNotIn("frappe", suggestions)

	def test_bash_filters_apps_by_prefix(self):
		self.assertEqual(self.complete("bash", "remove-app", "erp"), ["erpnext"])

	def test_bash_does_not_expand_names(self):
		site = self.bench_path / "sites" / "$(touch expanded)"
		site.mkdir()
		self.addCleanup(shutil.rmtree, site)
		(site / "site_config.json").write_text("{}")

		self.assertEqual(self.complete("bash", "use", "one"), ["one.localhost"])
		self.assertFalse((self.bench_path / "expanded").exists())


@unittest.skipIf(os.geteuid() == 0, "bench does not run as root")
class TestFrappeCommandsPerBench(unittest.TestCase):
	"""Press Tab in a shell where the real bench command collects the frappe commands."""

	def setUp(self):
		temp_dir = tempfile.TemporaryDirectory()
		self.addCleanup(temp_dir.cleanup)
		self.root = Path(temp_dir.name).resolve()

		source = Path(__file__).parents[2]
		python = f"env PYTHONPATH={shlex.quote(str(source))} {shlex.quote(sys.executable)}"
		_write_executable(
			self.root / "bin" / "bench", f"{python} -c 'from bench.cli import cli; cli()'"
		)

		env = {
			"HOME": str(self.root / "home"),
			"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
		}
		environment = patch.dict(os.environ, env)
		environment.start()
		self.addCleanup(environment.stop)

	def create_bench(self, name: str, command: str, trust: bool = True) -> Path:
		bench_path = self.root / name
		_create_bench(bench_path, self.bench_helper(command))
		if trust:
			self.trust(bench_path)
		return bench_path

	def trust(self, bench_path: Path):
		subprocess.run(
			["bench", "completions", "--trust"], cwd=bench_path, check=True, capture_output=True
		)

	def bench_helper(self, command: str) -> str:
		# Use names of different length in one test. Python may use stale bytecode for a
		# file that changes within one second and keeps its size.
		return FAKE_BENCH_HELPER.replace('"use"', f'"{command}"')

	def run_shell(self, shell: str, steps: str) -> list[str]:
		"""Run steps in one session. "tab" prints the commands that start with "command"."""
		script = generate_completion(shell, bench_command)
		if shell == "bash":
			tab = (
				"COMP_WORDS=(bench command); COMP_CWORD=1; _bench_completion; "
				'echo "$(basename "$PWD"):${COMPREPLY[*]}"'
			)
		else:
			tab = (
				'_describe() { print "${PWD:t}:${(@M)${(@P)4}:#command*}"; }; '
				"words=(bench command); CURRENT=2; _bench"
			)

		with _temporary_completion_script(script, f".{shell}") as script_path:
			result = subprocess.run(
				[
					shell,
					"-c",
					f"compdef() {{ :; }}; source {shlex.quote(script_path)} 2>/dev/null; "
					f"tab() {{ {tab}; }}; {steps}",
				],
				capture_output=True,
				text=True,
				cwd=self.root,
			)
		self.assertEqual(result.stderr, "")
		return result.stdout.splitlines()

	def assertTab(self, steps: str, expected: list[str]):
		for shell in ("bash", "zsh"):
			with self.subTest(shell=shell):
				self.assertEqual(self.run_shell(shell, steps), expected)

	def test_commands_follow_the_current_bench(self):
		self.create_bench("a", "command-a")
		self.create_bench("b", "command-b")

		self.assertTab(
			"cd a; tab; cd ../b/sites; tab; cd ../../a; tab; cd ..; tab",
			["a:command-a", "sites:command-b", "a:command-a", f"{self.root.name}:"],
		)

	def test_bench_without_approval_runs_no_code(self):
		bench_path = self.create_bench("a", "command-a", trust=False)
		called = self.root / "called"
		touch = f"sh -c 'touch \"$0\"' {shlex.quote(str(called))}"
		_write_executable(self.root / "bin" / "bench", touch)
		_write_executable(bench_path / "env" / "bin" / "python", touch)

		self.assertTab("cd a; tab", ["a:"])
		self.assertFalse(called.exists())

	def test_approval_works_through_symlinks(self):
		self.create_bench("a", "command-a")
		(self.root / "link").symlink_to("a")
		(self.root / "app").mkdir()
		(self.root / "a" / "apps" / "app").symlink_to(self.root / "app")
		completion_file = trusted_completion_file(self.root / "a")

		self.assertTab("cd link; tab; cd apps/app; tab", ["link:command-a", "app:command-a"])

		os.utime(completion_file, (0, 0))
		self.run_shell("bash", "cd link/apps/app; tab")
		self.assertGreater(completion_file.stat().st_mtime, 0)

	def test_bench_init_approves_the_new_bench(self):
		def init(path, **kwargs):
			_create_bench(Path(path), self.bench_helper("command-a"))

		with patch("bench.utils.system.init", side_effect=init):
			result = CliRunner().invoke(bench_command, ["init", str(self.root / "new")])
			self.assertEqual(result.exit_code, 0, result.output)
			self.assertTab("cd new; tab", ["new:command-a"])

			# The home folder is not writable
			with patch.dict(os.environ, {"HOME": "/"}):
				result = CliRunner().invoke(bench_command, ["init", str(self.root / "other")])
			self.assertEqual(result.exit_code, 0, result.output)
			self.assertIn("bench completions --trust", result.output)

	def test_bench_drop_removes_the_approval(self):
		bench_path = self.create_bench("a", "command-a")
		completion_file = trusted_completion_file(bench_path)
		self.assertTrue(completion_file.exists())

		with patch("bench.bench.BenchTearDown"):
			result = CliRunner().invoke(bench_command, ["drop", str(bench_path)])

		self.assertEqual(result.exit_code, 0, result.output)
		self.assertFalse(completion_file.exists())

	def test_similar_paths_do_not_share_an_approval(self):
		self.assertNotEqual(
			trusted_completion_file("/work/a/b"), trusted_completion_file("/work/a%b")
		)

	def test_trust_ignores_the_default_bench_of_the_server(self):
		with (
			patch("sys.argv", ["bench", "completions", "--trust"]),
			patch("bench.cli.os.path.exists", side_effect=lambda path: path != "config.json"),
			patch("builtins.open", mock_open(read_data="/default-bench")),
			patch("bench.cli.os.chdir") as chdir,
		):
			change_dir()

		chdir.assert_not_called()

	def test_trust_needs_a_bench(self):
		result = subprocess.run(
			["bench", "completions", "--trust"], cwd=self.root, capture_output=True, text=True
		)

		self.assertNotEqual(result.returncode, 0)
		self.assertIn("Run this command in a bench directory", result.stderr)

	def test_commands_are_collected_again_after_a_change(self):
		bench_path = self.create_bench("a", "command-a")
		bench_helper = bench_path / "apps" / "frappe" / "frappe" / "utils" / "bench_helper.py"
		completion_file = trusted_completion_file(bench_path)

		bench_helper.write_text(self.bench_helper("command-new"))
		self.assertTab("cd a; tab", ["a:command-a"])

		for shell in ("bash", "zsh"):
			with self.subTest(shell=shell):
				os.utime(completion_file, (0, 0))
				self.assertEqual(self.run_shell(shell, "cd a; tab"), ["a:command-new"])
				self.assertGreater(completion_file.stat().st_mtime, 0)

	def test_commands_are_collected_again_after_a_file_is_deleted(self):
		for shell in ("bash", "zsh"):
			with self.subTest(shell=shell):
				bench_path = self.create_bench(shell, "command-a")
				frappe = bench_path / "apps" / "frappe" / "frappe"
				for path in (*frappe.glob("commands/*.py"), frappe / "commands"):
					os.utime(path, (0, 0))
				os.utime(trusted_completion_file(bench_path), (1000, 1000))
				bench_helper = frappe / "utils" / "bench_helper.py"
				bench_helper.write_text(self.bench_helper("command-new"))
				output = self.run_shell(shell, f"cd {shell}; tab")
				self.assertEqual(output, [f"{shell}:command-a"])

				(frappe / "commands" / "extra.py").unlink()
				output = self.run_shell(shell, f"cd {shell}; tab")
				self.assertEqual(output, [f"{shell}:command-new"])

	def test_broken_bench_keeps_the_last_commands(self):
		bench_path = self.create_bench("a", "command-a")
		(bench_path / "env" / "bin" / "python").unlink()
		os.utime(trusted_completion_file(bench_path), (0, 0))

		self.assertTab("cd a; tab", ["a:command-a"])
