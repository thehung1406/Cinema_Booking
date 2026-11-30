import json
from pathlib import Path

import httpx
import pytest

from scripts.ai import benchmark_rag_answers as benchmark


@pytest.mark.parametrize('provider', ['openai', 'disabled'])
def test_benchmark_uses_configured_api_without_warmup(tmp_path, monkeypatch, provider):
    monkeypatch.chdir(Path(__file__).resolve().parents[3])
    monkeypatch.setenv('AI_LLM_PROVIDER', provider)
    monkeypatch.setenv('AI_OPENAI_API_KEY', 'fixture-only')
    monkeypatch.setenv('AI_OPENAI_MODEL', 'fixture-openai')
    corpus, cases, output = [tmp_path / name for name in ('corpus.json', 'cases.jsonl', 'results')]
    corpus.write_text('[]')
    cases.write_text(json.dumps(dict(id='missing', question='Missing fact?', scope='policy', expected=[],
        expected_answerable=False, synthetic=True, annotation_origin='ai-authored-development'))+'\n')
    calls = []
    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={})
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    if provider == 'disabled':
        with pytest.raises(ValueError, match='AI_LLM_PROVIDER=openai'):
            benchmark.run([corpus], cases, output, 'lexical', '', '')
        assert not output.exists()
    else:
        result = benchmark.run([corpus], cases, output, 'lexical', '', '')
        assert result['runtime']['provider'] == provider
        assert result['runtime']['model']['name'] == 'fixture-openai'
        assert result['summary']['completed'] == 1
    assert calls == []
