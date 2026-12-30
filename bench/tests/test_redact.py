import unittest
from unittest.mock import patch

from bench import PROJECT_NAME
from bench.exceptions import CommandFailedError
from bench.utils import exec_cmd
from bench.utils.redact import REDACTED as R
from bench.utils.redact import redact_command, redact_secrets


class TestRedact(unittest.TestCase):
	def test_redact_secrets(self):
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
			"--site s set-admin-password -Secret": f"--site s set-admin-password {R}",
			"--site s set-admin-password my secret": f"--site s set-admin-password {R} {R}",
			"--site s set-password a@b.c -Secret": f"--site s set-password a@b.c {R}",
			"--site s set-config db_password -Secret": f"--site s set-config db_password {R}",
			"--site s set-config mail_pwd p": f"--site s set-config mail_pwd {R}",
			"--site s set-config ssh_passphrase p": f"--site s set-config ssh_passphrase {R}",
			"config set-common-config -c mail_pwd my secret -c background_workers 2": f"config set-common-config -c mail_pwd {R} {R} -c background_workers 2",
			"--site s mariadb -- --password=p": f"--site s mariadb -- --password={R}",
			"--site s mariadb -pp": f"--site s mariadb -p{R}",
			"set-redis-cache-host :p@localhost:6379/1": f"set-redis-cache-host {R}@localhost:6379/1",
			"set-redis-queue-host localhost:6379/2": "set-redis-queue-host localhost:6379/2",
			"init b --apps_path https://x.io/apps.json?ref=main&token=t": f"init b --apps_path https://x.io/apps.json?ref=main&token={R}",
			"start": "start",
		}

		for command, expected in cases.items():
			with self.subTest(command=command):
				args = command.split(" ")
				self.assertEqual(" ".join(redact_secrets(args)), expected)
				self.assertEqual(" ".join(args), command)

	def test_redact_command(self):
		cases = {
			"git pull 'upstream' develop": "git pull 'upstream' develop",
			"git clone https://u:p@x.io/a 'oops": f"git clone https://{R}@x.io/a 'oops",
			"mysql --password=it's": f"mysql --password={R}",
		}

		for command, expected in cases.items():
			with self.subTest(command=command):
				self.assertEqual(redact_command(command), expected)

	def test_exec_cmd_hides_secrets(self):
		for cmd, secret in (
			("git clone https://user:tok@github.com/org/app", "tok"),
			("mysql --password=pw123 -e 'select 1'", "pw123"),
		):
			with (
				self.subTest(cmd=cmd),
				patch("bench.utils.subprocess.call", return_value=1) as call,
				patch("bench.utils.click.secho") as secho,
				self.assertLogs(PROJECT_NAME, level="DEBUG") as logs,
			):
				with self.assertRaises(CommandFailedError) as error:
					exec_cmd(cmd)

				shown = [*logs.output, str(secho.call_args), str(error.exception)]
				self.assertNotIn(secret, "\n".join(shown))
				self.assertTrue(any(secret in arg for arg in call.call_args.args[0]))
