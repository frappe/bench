import os
import shutil
import subprocess
import unittest

from bench.app import App
from bench.bench import Bench
from bench.exceptions import InvalidRemoteException
from bench.utils import is_valid_frappe_branch


class TestUtils(unittest.TestCase):
	def test_app_utils(self):
		git_url = "https://github.com/frappe/frappe"
		branch = "develop"
		app = App(name=git_url, branch=branch, bench=Bench("."))
		self.assertTrue(
			all(
				[
					app.name == git_url,
					app.branch == branch,
					app.tag == branch,
					app.is_url is True,
					app.on_disk is False,
					app.org == "frappe",
					app.url == git_url,
				]
			)
		)

	def test_is_valid_frappe_branch(self):
		with self.assertRaises(InvalidRemoteException):
			is_valid_frappe_branch(
				"https://github.com/frappe/frappe.git", frappe_branch="random-branch"
			)
			is_valid_frappe_branch(
				"https://github.com/random/random.git", frappe_branch="random-branch"
			)

		is_valid_frappe_branch(
			"https://github.com/frappe/frappe.git", frappe_branch="develop"
		)
		is_valid_frappe_branch(
			"https://github.com/frappe/frappe.git", frappe_branch="v13.29.0"
		)

	def test_app_states(self):
		bench_dir = "./sandbox"
		sites_dir = os.path.join(bench_dir, "sites")

		if not os.path.exists(sites_dir):
			os.makedirs(sites_dir)

		fake_bench = Bench(bench_dir)

		self.assertTrue(hasattr(fake_bench.apps, "states"))

		fake_bench.apps.states = {
			"frappe": {
				"resolution": {"branch": "develop", "commit_hash": "234rwefd"},
				"version": "14.0.0-dev",
			}
		}
		fake_bench.apps.update_apps_states()

		self.assertEqual(fake_bench.apps.states, {})

		frappe_path = os.path.join(bench_dir, "apps", "frappe")

		os.makedirs(os.path.join(frappe_path, "frappe"))

		subprocess.run(["git", "init"], cwd=frappe_path, capture_output=True, check=True)

		with open(os.path.join(frappe_path, "frappe", "__init__.py"), "w+") as f:
			f.write("__version__ = '11.0'")

		subprocess.run(["git", "add", "."], cwd=frappe_path, capture_output=True, check=True)
		subprocess.run(
			["git", "config", "user.email", "bench-test_app_states@gha.com"],
			cwd=frappe_path,
			capture_output=True,
			check=True,
		)
		subprocess.run(
			["git", "config", "user.name", "App States Test"],
			cwd=frappe_path,
			capture_output=True,
			check=True,
		)
		subprocess.run(
			["git", "commit", "-m", "temp"], cwd=frappe_path, capture_output=True, check=True
		)

		fake_bench.apps.update_apps_states(app_name="frappe")

		self.assertIn("frappe", fake_bench.apps.states)
		self.assertIn("version", fake_bench.apps.states["frappe"])
		self.assertEqual("11.0", fake_bench.apps.states["frappe"]["version"])

		shutil.rmtree(bench_dir)

	def test_ssh_ports(self):
		app = App("git@github.com:22:frappe/frappe")
		self.assertEqual(
			(app.use_ssh, app.org, app.repo, app.app_name), (True, "frappe", "frappe", "frappe")
		)

	def test_resolve_deps_overwrite_skips_prompt(self):
		from unittest.mock import MagicMock, patch

		from bench.app import install_resolved_deps

		app = MagicMock(tag="v1")
		fake_bench = MagicMock()
		fake_bench.apps.states = {"my_app": {"resolution": {"branch": "v1"}}}

		with (
			patch(
				"bench.utils.app.check_existing_dir", return_value=(True, "apps/my_app")
			),
			patch("bench.app.click.confirm", side_effect=AssertionError("prompted")),
			patch("bench.app.shutil.rmtree") as rmtree,
		):
			install_resolved_deps(fake_bench, {"my_app": app}, overwrite=True)

		rmtree.assert_called_once_with("apps/my_app")
		app.install_resolved_apps.assert_called_once()

	def test_node_install_command(self):
		from tempfile import TemporaryDirectory
		from unittest.mock import patch

		from bench.exceptions import ValidationError
		from bench.utils.bench import get_node_install_command

		with TemporaryDirectory() as app_path:
			self.assertEqual(get_node_install_command(app_path), "yarn install --check-files")

			open(os.path.join(app_path, "pnpm-lock.yaml"), "w").close()
			with patch("bench.utils.bench.which", return_value="/usr/bin/pnpm"):
				self.assertEqual(
					get_node_install_command(app_path),
					"pnpm install --frozen-lockfile --config.confirm-modules-purge=false",
				)
				self.assertEqual(
					get_node_install_command(app_path, verbose=True),
					"pnpm install --frozen-lockfile --config.confirm-modules-purge=false --loglevel debug",
				)

			with (
				patch("bench.utils.bench.which", return_value=None),
				self.assertRaisesRegex(ValidationError, "needs pnpm"),
			):
				get_node_install_command(app_path)

	def test_redact_secrets(self):
		from bench.utils import REDACTED as R
		from bench.utils import redact_secrets

		cases = {
			"new-site s --db-root-password r --admin-password a --install-app erpnext": f"new-site s --db-root-password {R} --admin-password {R} --install-app erpnext",
			"new-site s --mariadb-root-password=r --db-password=d": f"new-site s --mariadb-root-password={R} --db-password={R}",
			"new-site s --db-root-password  --db-type mariadb": f"new-site s --db-root-password {R} --db-type mariadb",
			"drop-site s --db-root-password r --force --no-backup": f"drop-site s --db-root-password {R} --force --no-backup",
			"--site s reinstall --admin-password a --db-root-password r --yes": f"--site s reinstall --admin-password {R} --db-root-password {R} --yes",
			"--site s restore f.sql.gz --db-root-password r": f"--site s restore f.sql.gz --db-root-password {R}",
			"--site s restore f.sql.gz --encryption-key k --force": f"--site s restore f.sql.gz --encryption-key {R} --force",
			"--site s partial-restore f.sql.gz --encryption-key=k": f"--site s partial-restore f.sql.gz --encryption-key={R}",
			"--site s add-user a@b.c --password p --add-role Sales User": f"--site s add-user a@b.c --password {R} --add-role Sales User",
			"--site s add-system-manager a@b.c --password=p": f"--site s add-system-manager a@b.c --password={R}",
			"setup role mariadb --mysql_root_password r": f"setup role mariadb --mysql_root_password {R}",
			"install mariadb --mariadb-root-password=r": f"install mariadb --mariadb-root-password={R}",
			"worker --rq-password p": f"worker --rq-password {R}",
			"worker -u default -p p --burst": f"worker -u default -p {R} --burst",
			"worker -pp": f"worker -p{R}",
			"--site s set-admin-password p": f"--site s set-admin-password {R}",
			"--site s set-admin-password --logout-all-sessions p": f"--site s set-admin-password --logout-all-sessions {R}",
			"--site s set-admin-password": "--site s set-admin-password",
			"--site s set-password a@b.c p": f"--site s set-password a@b.c {R}",
			"--site s set-password --logout-all-sessions a@b.c p": f"--site s set-password --logout-all-sessions a@b.c {R}",
			"--site s set-password -- a@b.c -p": f"--site s set-password -- a@b.c {R}",
			"--site s set-password a@b.c": "--site s set-password a@b.c",
			"--site worker set-password a@b.c p": f"--site worker set-password a@b.c {R}",
			"--site s set-config -g db_password p": f"--site s set-config -g db_password {R}",
			"--site s set-config encryption_key k": f"--site s set-config encryption_key {R}",
			"--site s set-config -p developer_mode 1": "--site s set-config -p developer_mode 1",
			"config set-common-config -c root_password p -c background_workers 2": f"config set-common-config -c root_password {R} -c background_workers 2",
			"config set-common-config --config redis_password p": f"config set-common-config --config redis_password {R}",
			"config set-common-config -c title token -c root_password p": f"config set-common-config -c title token -c root_password {R}",
			"config set-common-config --config=redis_password p": f"config set-common-config --config=redis_password {R}",
			"get-app https://user:tok@github.com/org/app": f"get-app https://{R}@github.com/org/app",
			"get-app https://tok:x-oauth-basic@github.com/org/app": f"get-app https://{R}@github.com/org/app",
			"get-app https://tok@github.com/org/app --branch develop": f"get-app https://{R}@github.com/org/app --branch develop",
			"get-app https://user:a:b@c@github.com/org/app": f"get-app https://{R}@github.com/org/app",
			"get-app https://github.com/org/app --cache-key 1a2b": "get-app https://github.com/org/app --cache-key 1a2b",
			"init b --frappe-path=https://u:p@git.example.com/frappe": f"init b --frappe-path=https://{R}@git.example.com/frappe",
			"get-app git@github.com:org/app": "get-app git@github.com:org/app",
			"get-app https://github.com/org/app": "get-app https://github.com/org/app",
			"--site s migrate --skip-failing": "--site s migrate --skip-failing",
			"--site s set-config developer_mode 1": "--site s set-config developer_mode 1",
			"start": "start",
		}

		for command, expected in cases.items():
			with self.subTest(command=command):
				args = command.split(" ")
				self.assertEqual(" ".join(redact_secrets(args)), expected)
				self.assertEqual(" ".join(args), command)

	def test_exec_cmd_log_is_redacted(self):
		from unittest.mock import patch

		from bench import PROJECT_NAME
		from bench.utils import exec_cmd

		for cmd, secret in (
			("git clone https://user:tok@github.com/org/app", "tok"),
			("mysql --password=pw123 -e 'select 1'", "pw123"),
		):
			with (
				self.subTest(cmd=cmd),
				patch("bench.utils.subprocess.call", return_value=1) as call,
				self.assertLogs(PROJECT_NAME, level="DEBUG") as logs,
			):
				exec_cmd(cmd, _raise=False)
				self.assertNotIn(secret, "\n".join(logs.output))
				self.assertTrue(any(secret in arg for arg in call.call_args.args[0]))

	def test_redact_command(self):
		from bench.utils import redact_command

		self.assertEqual(
			redact_command("git pull 'upstream' develop"), "git pull 'upstream' develop"
		)
		self.assertEqual(
			redact_command("git clone https://u:p@x.io/a 'oops"),
			"git clone https://********@x.io/a 'oops",
		)
