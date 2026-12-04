from ai_support import ai_store, ai_settings  # noqa: F401

import pytest


@pytest.fixture(autouse=True)
def no_unconfigured_reply_model(monkeypatch):
    # Unit suites explicitly supply model output; never spend real tokens for presentation.
    from ai_service import replies

    def unavailable(*args, **kwargs):
        raise RuntimeError('Reply model not configured in this test')

    monkeypatch.setattr(replies, 'structured', unavailable)
