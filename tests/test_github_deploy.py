"""The GitHub deploy: deploy/server/quoterunner-deploy run against a throwaway git repo (its
test mode swaps the pip install, the restart and /healthz for stand-ins), plus checks that the
workflow and the server setup keep their safety rules."""

import os
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
SCRIPT = DEPLOY / "server" / "quoterunner-deploy"
SETUP = DEPLOY / "server" / "setup-github-deploy.sh"
WORKFLOW = DEPLOY.parent / ".github" / "workflows" / "deploy.yml"

not_root = pytest.mark.skipif(os.geteuid() == 0, reason="the script's test mode only runs as non-root")


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name):
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def server(tmp_path):
    """origin (main with two commits, plus a commit on another branch) and the server's checkout of it."""
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    first = commit(work, "one")
    second = commit(work, "two")
    git(work, "checkout", "-q", "-b", "side")
    side = commit(work, "side")
    git(work, "checkout", "-q", "main")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(origin)], check=True)
    app = tmp_path / "app"
    subprocess.run(["git", "clone", "-q", str(origin), str(app)], check=True)
    git(app, "checkout", "-q", "-B", "main", first)          # the server is one commit behind
    return {"app": app, "state": tmp_path / "state", "first": first, "second": second, "side": side,
            "log": tmp_path / "calls.log"}


def run(server, arg, served='git -C "$QR_APP_DIR" rev-parse --short HEAD'):
    env = {**os.environ, "QR_DEPLOY_TEST": "1", "QR_APP_DIR": str(server["app"]), "QR_STATE": str(server["state"]),
           "QR_INSTALL": f"echo install >> {server['log']}", "QR_RESTART": f"echo restart >> {server['log']}",
           "QR_SERVED": served}
    return subprocess.run(["bash", str(SCRIPT), arg], env=env, capture_output=True, text=True)


def head(server):
    return git(server["app"], "rev-parse", "HEAD")


@not_root
def test_deploys_a_commit_on_main_and_keeps_main_pullable(server):
    out = run(server, server["second"])
    assert out.returncode == 0, out.stderr
    assert head(server) == server["second"]
    assert git(server["app"], "rev-parse", "--abbrev-ref", "HEAD") == "main"   # deploy.sh's git pull still works
    assert (server["state"] / "previous").read_text().strip() == server["first"]
    assert server["log"].read_text().split() == ["install", "restart"]
    assert f"deploy {server['second']}" in (server["state"] / "history").read_text()


@not_root
def test_refuses_a_commit_that_is_not_on_main(server):
    out = run(server, server["side"])
    assert out.returncode == 1 and "isn't on main" in out.stderr
    assert head(server) == server["first"] and not server["log"].exists()


@not_root
@pytest.mark.parametrize("arg", ["", "main", "abc123", "$(reboot)", "a" * 39, "A" * 40])
def test_refuses_anything_but_a_full_sha_or_rollback(server, arg):
    out = run(server, arg)
    assert out.returncode == 2 and "Usage" in out.stderr
    assert head(server) == server["first"]


@not_root
def test_goes_back_when_the_new_commit_never_reports_healthy(server):
    out = run(server, server["second"], served="echo 0000000")
    assert out.returncode == 1 and "Going back" in out.stderr
    assert head(server) == server["first"]
    assert not (server["state"] / "previous").exists()


@not_root
def test_rollback_returns_to_the_commit_before(server):
    assert run(server, server["second"]).returncode == 0
    out = run(server, "rollback")
    assert out.returncode == 0, out.stderr
    assert head(server) == server["first"]
    assert (server["state"] / "previous").read_text().strip() == server["second"]


@not_root
def test_rollback_with_nothing_to_go_back_to_changes_nothing(server):
    out = run(server, "rollback")
    assert out.returncode == 1 and "no previous deploy" in out.stderr
    assert head(server) == server["first"]


@not_root
def test_never_throws_away_edits_made_on_the_server(server):
    (server["app"] / "one").write_text("edited by hand")
    out = run(server, server["second"])
    assert out.returncode == 1 and "uncommitted changes" in out.stderr
    assert (server["app"] / "one").read_text() == "edited by hand"


def test_scripts_are_valid_bash():
    for script in (SCRIPT, SETUP):
        subprocess.run(["bash", "-n", str(script)], check=True)


def test_the_deploy_key_can_run_only_the_deploy_script():
    setup = SETUP.read_text()
    assert 'restrict,command="sudo -n /usr/local/sbin/quoterunner-deploy' in setup
    assert "NOPASSWD: /usr/local/sbin/quoterunner-deploy\\n" in setup     # one script, nothing else
    assert "visudo -cf" in setup and "passwd -l" in setup
    assert "USER_NAME=qrdeploy" in setup                                  # not Jhola's "deploy" user


def test_workflow_deploys_only_main_after_ci_over_a_pinned_host_key():
    text = WORKFLOW.read_text()
    assert "workflow_run:\n    workflows: [CI]\n    types: [completed]\n    branches: [main]" in text
    assert "github.event.workflow_run.conclusion == 'success'" in text
    assert "github.event.workflow_run.event == 'push'" in text           # not CI runs on pull requests
    assert "StrictHostKeyChecking=yes" in text and '"qrdeploy@${DEPLOY_HOST' in text
    assert "vars.DEPLOY_KNOWN_HOSTS" in text and "secrets.DEPLOY_SSH_KEY" in text
    assert "cancel-in-progress: false" in text
    assert "permissions:\n  contents: read" in text
