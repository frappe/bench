import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from click.testing import CliRunner
from crontab import CronTab

from bench.app import App
from bench.bench import Bench
from bench.commands import bench_command
from bench.exceptions import InvalidRemoteException, ValidationError
from bench.utils import is_valid_frappe_branch, paths_in_bench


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
			"https://github.com/frappe/frappe.git", frappe_branch="v15.0.0"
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


class TestDrop(unittest.TestCase):
	def setUp(self):
		temp_dir = tempfile.TemporaryDirectory()
		self.addCleanup(temp_dir.cleanup)
		self.bench_path = os.path.join(temp_dir.name, "test-bench")
		for folder in paths_in_bench:
			os.makedirs(os.path.join(self.bench_path, folder))

		# Never touch the crontab of the user who runs the tests
		self.crontab_file = os.path.join(temp_dir.name, "crontab")
		open(self.crontab_file, "w").close()
		crontab_module = Mock(CronTab=lambda user: CronTab(tabfile=self.crontab_file))
		crontab = patch.dict("sys.modules", crontab=crontab_module)
		crontab.start()
		self.addCleanup(crontab.stop)

		# The bench command replaces Logger.log in the same way
		log = patch("logging.Logger.log", lambda self, message: None)
		log.start()
		self.addCleanup(log.stop)

	def test_drop_keeps_a_bench_with_sites(self):
		site_path = os.path.join(self.bench_path, "sites", "one.localhost")
		os.makedirs(site_path)
		with open(os.path.join(site_path, "site_config.json"), "w") as f:
			f.write("{}")

		# The current folder is not the bench
		result = CliRunner().invoke(bench_command, ["drop", self.bench_path])

		self.assertIsInstance(result.exception, ValidationError)
		self.assertTrue(os.path.exists(site_path))

	def test_drop_removes_the_bench_and_its_backup_job(self):
		Bench(self.bench_path).setup.backups()
		with open(self.crontab_file) as f:
			self.assertIn(self.bench_path, f.read())

		result = CliRunner().invoke(bench_command, ["drop", self.bench_path])

		self.assertEqual(result.exit_code, 0, result.output)
		self.assertFalse(os.path.exists(self.bench_path))
		with open(self.crontab_file) as f:
			self.assertNotIn(self.bench_path, f.read())
