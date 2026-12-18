# Ansible Role: MariaDB

Installs MariaDB

## Supported platforms

```
CentOS Stream 9
Ubuntu 22.04 & 24.04
Debian 12
```

## Post install

Run `mariadb-secure-installation`

## Requirements

None

## Role Variables

MariaDB version:

```
mariadb_version: 10.11
```

Configuration template:

```
mysql_conf_tpl: change_me
```

Configuration filename:

```
mysql_conf_file: settings.cnf
```

### Experimental unattended mariadb-secure-installation

```
ansible-playbook release.yml --extra-vars "mysql_secure_installation=true mysql_root_password=your_very_secret_password"
```

## Dependencies

None

## Example Playbook

```
- hosts: servers
  roles:
    - { role: mariadb }
```

## Credits

- [Attila van der Velde](https://github.com/vdvm)

