"""The paths that hold secrets, and the commands that name one."""

import pytest

from app.gateway.classifier.paths import is_secret_path, mentions_secret_path


@pytest.mark.parametrize("path", [
    "/srv/app/.env", ".env", "/srv/app/.env.production", "/home/a/.ssh/id_rsa", "/home/a/.ssh/id_ecdsa",
    "/home/a/.ssh/id_ed25519", "/root/.ssh/id_dsa", "/etc/nginx/site.pem", "/etc/nginx/site.key", "/srv/cert.p12",
    "/srv/cert.pfx", "/etc/shadow", "/etc/gshadow", "/etc/sudoers", "/etc/ssl/private/site.crt",
    "/etc/ssl/private/x/y", "/etc//shadow", "/etc/./sudoers",
])
def test_a_secret_path_is_known(path):
    assert is_secret_path(path)


@pytest.mark.parametrize("path", [
    "/etc/hosts", "/home/a/.ssh/id_rsa.pub", "/srv/app/environment.txt", "/etc/ssl/private", "/etc/shadow-x",
    "/etc/sudoers.d/megoo", "/srv/app/env", "/srv/app/x.env", "", "-n",
])
def test_other_paths_are_not_secret(path):
    assert not is_secret_path(path)


@pytest.mark.parametrize("command", [
    "cat /srv/app/.env",
    "grep x /home/a/.ssh/id_ed25519",
    "sudo -n head -c 65536 -- /etc/shadow",
    "ls; bash -c 'cat /etc/sudoers'",
    "echo x > /srv/app/.env",
    "docker run --env-file=/srv/app/.env web",
])
def test_a_command_that_names_a_secret_path_mentions_one(command):
    assert mentions_secret_path(command)


@pytest.mark.parametrize("command", ["cat /etc/hosts", "cat /home/a/.ssh/id_rsa.pub", "uptime", "", "cat '"])
def test_a_command_without_a_secret_path_mentions_none(command):
    assert not mentions_secret_path(command)
