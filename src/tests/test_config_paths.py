"""Regression tests for config path resolution (Docker bind-mount layout).

In the container the code lives at /app/src/app, so:
- .env must resolve to the repo/image root (/app/.env)
- the secret key must resolve to <src>/instance/.secret_key (/app/src/instance),
  which is where docker-compose bind-mounts ./instance — NOT <root>/instance.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import config


def test_project_root_is_repo_root():
    # src/app/core/config.py -> three levels up = repo root (holds .env)
    assert os.path.basename(config._PROJECT_ROOT) != "src"
    assert os.path.isfile(os.path.join(config._PROJECT_ROOT, "docker-compose.yml"))


def test_instance_dir_is_src_instance():
    # two levels up from src/app/core = src/, then instance/
    expected = os.path.normpath(
        os.path.join(os.path.dirname(config.__file__), "..", "..", "instance")
    )
    assert os.path.normpath(config._INSTANCE_DIR) == expected
    assert os.path.basename(os.path.dirname(expected)) == "src"


def test_secret_key_uses_instance_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr(config, "_INSTANCE_DIR", str(tmp_path / "instance"))
    key = config.secret_key()
    assert len(key) == 64
    key_file = tmp_path / "instance" / ".secret_key"
    assert key_file.is_file()
    assert key_file.read_text().strip() == key
    # second call reads the persisted key, not a new one
    assert config.secret_key() == key
    # SECRET_KEY env var takes precedence over the file
    monkeypatch.setenv("SECRET_KEY", "from-env")
    assert config.secret_key() == "from-env"
