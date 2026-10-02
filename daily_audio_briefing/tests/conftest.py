"""Suite-wide defaults.

The opt-in switches are read from the environment first and the developer's
real .env second. Pin both OFF so a test never inherits a local opt-in — with
DAB_LLM_CLEAN=1 in .env an un-stubbed clean would otherwise reach the network.
A test that wants a switch on sets it; one that tests the .env read deletes it.
"""
import pytest


@pytest.fixture(autouse=True)
def _paid_and_llm_switches_off(monkeypatch):
    monkeypatch.setenv("ENABLE_GEMINI", "0")
    monkeypatch.setenv("DAB_LLM_CLEAN", "0")
