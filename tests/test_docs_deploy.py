"""Docs and deployment files (plan Verification › Docs and deployment, file checks)."""

from statrails.paths import REPO_ROOT


def _text(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_collaborator_doc_scopes_hosted_tier_and_names_stored_data():
    doc = _text("docs/collaborators.md")
    assert "non-sensitive data only" in doc
    assert "If your data is sensitive, do not use `api.statrails.com`" in doc
    assert "local mode" in doc
    notice = doc.split("## Data notice", 1)[1]
    for item in ("event log", "Audit cards", "journald", "Caddy access logs", 'set_data_retention("minimal")',
                 "statrails admin purge"):
        assert item in notice, item


def test_deploy_readme_has_iap_ssh_and_backup_steps():
    doc = _text("deploy/README.md")
    assert "35.235.240.0/20" in doc and "--tunnel-through-iap" in doc
    assert "Confirm that IAP SSH works" in doc and "before removing" in doc
    assert "Nightly `accounts.db` backup" in doc and ".backup" in _text("deploy/statrails-backup.service")


def test_deploy_server_stays_on_localhost():
    assert "reverse_proxy 127.0.0.1:8000" in _text("deploy/Caddyfile")
    assert "EnvironmentFile=/etc/statrails/env" in _text("deploy/statrails.service")
    assert 'HOST = "127.0.0.1"' in _text("src/statrails/cli.py")
