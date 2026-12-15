import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.ai.bootstrap_chat_model import provision
from scripts.dev.prepare_messaging import SERVICE_KEY_CALLERS


ROOT = Path(__file__).resolve().parents[2]


def test_cached_wrong_model_is_not_warmed_or_silently_replaced():
    calls=[]
    def call(origin,path,body=None,**kwargs):
        calls.append(path)
        return {'models':[{'name':'test-model','digest':'unexpected'}]}
    with pytest.raises(ValueError,match='digest'):
        provision('http://test',{'model':'test-model','digest':'locked','context_length':4096},call)
    assert calls==['/api/tags']


def test_fresh_model_is_verified_before_warmup():
    calls=[]
    def call(origin,path,body=None,**kwargs):
        calls.append(path)
        if path=='/api/tags':
            return {'models':[] if len(calls)==1 else [{'name':'test-model','digest':'locked'}]}
        return {}
    result=provision('http://test',{'model':'test-model','digest':'locked','context_length':4096},call)
    assert calls==['/api/tags','/api/pull','/api/tags','/api/chat']
    assert result['status']=='verified-and-warmed'


@pytest.mark.parametrize("existing_graph", [False, True])
def test_portable_prepare_upgrades_existing_credentials_and_preserves_local_flags(tmp_path, existing_graph):
    manifest = Path("pipelines/knowledge/snapshot/manifest.json")
    for relative_path in ("scripts/ai/local_stack.py", "scripts/dev/prepare_messaging.py", manifest):
        target = tmp_path / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative_path, target)

    env_file = tmp_path / ".env.microservices"
    saved = {
        "IDENTITY_WRITES_ENABLED": "false",
        "IDENTITY_DB_PASSWORD": "portable-test-password",
        "AI_SERVICE_KEY": "existing-isolated-ai-service-test-key",
    }
    if existing_graph:
        saved.update(AI_GRAPH_RELEASE_ID="a" * 64, AI_GRAPH_PASSWORD="existing-graph-test-password")
    env_file.write_text(
        "INTERNAL_SERVICE_KEY=legacy-shared-test-key\n" + "".join(f"{key}={value}\n" for key, value in saved.items()),
        encoding="utf-8",
    )
    command = [sys.executable, str(tmp_path / "scripts/ai/local_stack.py"), "prepare"]
    subprocess.run(command, check=True, capture_output=True)

    first_run = env_file.read_text(encoding="utf-8")
    values = dict(line.split("=", 1) for line in first_run.splitlines() if line and not line.startswith("#"))
    assert "INTERNAL_SERVICE_KEY" not in values
    assert {key: values[key] for key in saved} == saved
    if not existing_graph:
        assert values["AI_GRAPH_RELEASE_ID"] == json.loads((tmp_path / manifest).read_bytes())["graph"]["release_id"]
        assert values["AI_GRAPH_PASSWORD"]
    for caller in SERVICE_KEY_CALLERS:
        key_var = f"{caller.upper()}_SERVICE_KEY"
        assert values[f"{key_var}_SHA256"] == hashlib.sha256(values[key_var].encode("utf-8")).hexdigest()

    subprocess.run(command, check=True, capture_output=True)
    assert env_file.read_text(encoding="utf-8") == first_run
