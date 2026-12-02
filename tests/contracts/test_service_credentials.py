"""Verify per-service credentials, SHA-256 hash derivation, and compose separation."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CALLERS = (
    "ai",
    "booking",
    "catalog",
    "cinema",
    "identity",
    "notification",
    "payment",
    "review",
    "reporting",
    "operator",
)
EXPECTED_RECEIVER_CALLERS = {
    "AI_CALLER_KEY_HASHES": {"ai", "operator"},
    "BOOKING_CALLER_KEY_HASHES": {"ai", "booking", "cinema", "payment", "review", "reporting", "operator"},
    "CATALOG_CALLER_KEY_HASHES": {"ai", "booking", "catalog", "cinema", "review", "reporting", "operator"},
    "CINEMA_CALLER_KEY_HASHES": {"booking", "ai", "catalog", "cinema", "reporting", "operator"},
    "IDENTITY_CALLER_KEY_HASHES": set(CALLERS),
    "NOTIFICATION_CALLER_KEY_HASHES": {"operator"},
    "PAYMENT_CALLER_KEY_HASHES": {"payment", "reporting", "operator"},
    "REVIEW_CALLER_KEY_HASHES": {"ai", "review", "reporting", "operator"},
}


def _load_prepare_messaging():
    spec = importlib.util.spec_from_file_location(
        "prepare_messaging_under_test", ROOT / "scripts/dev/prepare_messaging.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_prepare_messaging_generates_10_distinct_keys_and_hashes_without_shared_key():
    mod = _load_prepare_messaging()
    values = {"INTERNAL_SERVICE_KEY": "legacy-shared-key-32-characters-long-value"}
    mod.ensure_service_keys(values, test_mode=False)

    assert "INTERNAL_SERVICE_KEY" not in values
    raw_keys = {}
    for caller in CALLERS:
        key_var = f"{caller.upper()}_SERVICE_KEY"
        hash_var = f"{key_var}_SHA256"
        assert key_var in values and len(values[key_var]) >= 32
        assert values[hash_var] == hashlib.sha256(values[key_var].encode("utf-8")).hexdigest()
        raw_keys[caller] = values[key_var]
    assert len(set(raw_keys.values())) == len(CALLERS)

    # Re-running preserves existing per-service keys and refreshes hashes deterministically.
    preserved_ai = values["AI_SERVICE_KEY"]
    values["AI_SERVICE_KEY_SHA256"] = "0" * 64
    mod.ensure_service_keys(values, test_mode=False)
    assert values["AI_SERVICE_KEY"] == preserved_ai
    assert values["AI_SERVICE_KEY_SHA256"] == hashlib.sha256(preserved_ai.encode("utf-8")).hexdigest()

    # Deterministic test mode also yields 10 distinct keys and matching hashes.
    test_values = {}
    mod.ensure_service_keys(test_values, test_mode=True)
    test_raw = [test_values[f"{c.upper()}_SERVICE_KEY"] for c in CALLERS]
    assert len(set(test_raw)) == len(CALLERS)
    for caller in CALLERS:
        key_var = f"{caller.upper()}_SERVICE_KEY"
        assert test_values[f"{key_var}_SHA256"] == hashlib.sha256(test_values[key_var].encode("utf-8")).hexdigest()


@pytest.mark.parametrize("invalid_key", ["", "x" * 31, "x" * 513, "a" * 64])
def test_prepare_messaging_rejects_invalid_saved_keys_without_exposing_them(invalid_key):
    mod = _load_prepare_messaging()
    values = {"AI_SERVICE_KEY": "a" * 64, "BOOKING_SERVICE_KEY": invalid_key}

    with pytest.raises(ValueError, match="BOOKING_SERVICE_KEY") as exc:
        mod.ensure_service_keys(values, test_mode=False)

    assert "a" * 64 not in str(exc.value)


def test_compose_uses_per_service_keys_and_sha256_caller_maps_only():
    compose_text = (ROOT / "compose.yml").read_text(encoding="utf-8")
    test_compose = (ROOT / "infra/compose/compose.migration-tests.yml").read_text(encoding="utf-8")
    runbook = (ROOT / "docs/runbooks/notification.md").read_text(encoding="utf-8")

    assert "INTERNAL_SERVICE_KEY" not in compose_text
    assert "INTERNAL_SERVICE_KEY" not in test_compose
    assert "INTERNAL_SERVICE_KEY" not in runbook
    assert "OPERATOR_SERVICE_KEY" in runbook

    for env_name, expected_callers in EXPECTED_RECEIVER_CALLERS.items():
        marker = f"{env_name}: '"
        assert marker in compose_text, f"Missing {env_name} in compose.yml"
        line = next(l for l in compose_text.splitlines() if marker in l)
        raw_json = line.split(marker, 1)[1].rsplit("'", 1)[0]
        mapping = json.loads(raw_json)
        assert set(mapping.keys()) == expected_callers, (env_name, set(mapping.keys()), expected_callers)
        for caller, expr in mapping.items():
            assert expr == f"${{{caller.upper()}_SERVICE_KEY_SHA256}}", (env_name, caller, expr)
