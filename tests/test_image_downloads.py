import json
import subprocess

import pytest

from scripts import image_downloads as downloads


@pytest.fixture
def evidence(monkeypatch, tmp_path):
    (tmp_path / "evidence").mkdir()
    monkeypatch.setattr(downloads, "ROOT", tmp_path)
    monkeypatch.setattr(downloads.time, "sleep", lambda _: None)
    return tmp_path / "evidence/image-downloads.jsonl"


def test_unknown_image_is_rejected_before_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected subprocess call")
    monkeypatch.setattr(downloads.subprocess, "run", forbidden)
    with pytest.raises(ValueError):
        downloads.ensure_image("unrelated/image:latest")


def test_pinned_cached_image_needs_no_download(monkeypatch, evidence):
    monkeypatch.setattr(downloads, "inspect", lambda _: {"Id": "sha256:test", "RepoDigests": [downloads.NODE_IMAGE]})
    monkeypatch.setattr(downloads.subprocess, "run", lambda *a, **k: pytest.fail("Unexpected download"))
    downloads.ensure_image(downloads.NODE_IMAGE)
    record = json.loads(evidence.read_text())
    assert record["passed"] and record["source"] == "verified-local-cache"
    assert record["attempts"] == []


def test_transient_failure_retries_then_verifies_cached_digest(monkeypatch, evidence):
    observed = iter([None, {"Id": "sha256:test", "RepoDigests": [downloads.NODE_IMAGE]}])
    monkeypatch.setattr(downloads, "inspect", lambda _: next(observed))
    replies = iter([subprocess.CompletedProcess([], 1, "", "TLS handshake timeout"),
                    subprocess.CompletedProcess([], 0, "Pull complete", "")])
    monkeypatch.setattr(downloads.subprocess, "run", lambda *a, **k: next(replies))
    downloads.ensure_image(downloads.NODE_IMAGE)
    record = json.loads(evidence.read_text())
    assert record["passed"]
    assert [attempt["passed"] for attempt in record["attempts"]] == [False, True]


def test_authentication_error_is_not_retried_and_signed_query_is_redacted(monkeypatch, evidence):
    monkeypatch.setattr(downloads, "inspect", lambda _: None)
    calls = []
    def reject(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess([], 1, "", "unauthorized https://registry.example/blob?Signature=private-value")
    monkeypatch.setattr(downloads.subprocess, "run", reject)
    with pytest.raises(RuntimeError):
        downloads.ensure_image(downloads.NODE_IMAGE)
    assert len(calls) == 1
    assert "private-value" not in evidence.read_text()
    assert not json.loads(evidence.read_text())["passed"]
