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

	def test_update_skips_pinned_apps(self):
		from contextlib import chdir, redirect_stdout
		from io import StringIO
		from tempfile import TemporaryDirectory
		from unittest.mock import patch

		from bench.app import pull_apps
		from bench.utils.app import get_current_branch, is_version_upgrade

		def git(*args, cwd):
			config = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
			return subprocess.check_output(
				["git", *config, *args], cwd=cwd, stderr=subprocess.STDOUT, text=True
			).strip()

		def release(path, version):
			with open(os.path.join(path, "frappe", "__init__.py"), "w") as f:
				f.write(f'__version__ = "{version}"\n')
			git("add", ".", cwd=path)
			git("commit", "-m", version, cwd=path)

		with TemporaryDirectory() as temp_dir, chdir(temp_dir):
			os.makedirs("remote/frappe")
			git("init", "-b", "develop", cwd="remote")
			release("remote", "15.0.0")
			git("tag", "v15.0.0", cwd="remote")

			os.makedirs("bench/apps")
			os.makedirs("bench/sites")
			for app in ("frappe", "pinned"):
				git("clone", "-o", "upstream", "../../remote", app, cwd="bench/apps")
			git("checkout", "v15.0.0", cwd="bench/apps/pinned")
			release("remote", "16.0.0")

			with chdir("bench"):
				pinned_commit = git("rev-parse", "HEAD", cwd="apps/pinned")
				latest_commit = git("rev-parse", "HEAD", cwd="../remote")

				self.assertEqual(get_current_branch("frappe"), "develop")
				self.assertEqual(is_version_upgrade(), (True, 15, 16))

				for reset in (False, True):
					with patch("bench.app.logger"), redirect_stdout(StringIO()) as output:
						pull_apps(apps=["pinned", "frappe"], reset=reset)
					self.assertIn("Skipping pull for app pinned", output.getvalue())
					self.assertEqual(git("rev-parse", "HEAD", cwd="apps/pinned"), pinned_commit)
					self.assertEqual(git("rev-parse", "HEAD", cwd="apps/frappe"), latest_commit)

				git("checkout", "v15.0.0", cwd="apps/frappe")
				self.assertFalse(get_current_branch("frappe"))
				self.assertEqual(is_version_upgrade(), (False, 15, 15))
