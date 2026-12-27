from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from helm.config import load_config


def test_an_empty_token_variable_is_the_same_as_an_unset_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "helm.yaml"
    f.write_text("http: {token: from-the-file}")
    monkeypatch.setenv("HELM_TOKEN", "")
    assert load_config(f).http.token == "from-the-file"
    f.write_text('http: {token: "${HELM_TOKEN}"}')
    for value in ("", None):
        monkeypatch.setenv("HELM_TOKEN", value) if value is not None else monkeypatch.delenv("HELM_TOKEN")
        with pytest.raises(ValidationError, match="isn't set"):
            load_config(f)
    monkeypatch.setenv("HELM_TOKEN", "s3")
    assert load_config(f).http.token == "s3"


@pytest.mark.parametrize("text", ["", "http: {port: 8000}", 'http: {token: ""}'])
def test_a_file_that_asks_for_no_token_still_runs_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    f = tmp_path / "helm.yaml"
    f.write_text(text)
    monkeypatch.setenv("HELM_TOKEN", "")
    assert not load_config(f).http.token
    monkeypatch.delenv("HELM_TOKEN")
    assert not load_config(f).http.token


@pytest.mark.parametrize("section", [
    "http: {token: SECRET}",
    "nats: {password: SECRET}",
    "nats: {token: SECRET}",
    'lattice: {url: "http://l", namespace: home, token: SECRET}',
])
@pytest.mark.parametrize("secret", ["p-${SOME_SECRET}", " ${SOME_SECRET} ", "${SOME_SECRET:-}", "${A}${B}", "${SOME_SECRET"])
def test_a_variable_with_anything_around_it_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: str, secret: str
) -> None:
    """It used to be taken as text, so the text in the file was the password."""
    monkeypatch.setenv("SOME_SECRET", "s3")
    f = tmp_path / "helm.yaml"
    f.write_text(section.replace("SECRET", f'"{secret}"'))
    with pytest.raises(ValidationError, match="has to be the whole value"):
        load_config(f)


@pytest.mark.parametrize("field", ["password", "token"])
def test_the_nats_password_and_token_come_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    monkeypatch.setenv("SOME_SECRET", "s3")
    f = tmp_path / "helm.yaml"
    f.write_text(f'nats: {{{field}: "${{SOME_SECRET}}"}}')
    assert load_config(f).nats.options()[field] == "s3"
    for value in ("", None):
        monkeypatch.setenv("SOME_SECRET", value) if value is not None else monkeypatch.delenv("SOME_SECRET")
        with pytest.raises(ValidationError, match="isn't set"):
            load_config(f)


def test_a_named_file_that_isnt_there_stops_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gone = tmp_path / "helm.yaml"
    with pytest.raises(ValueError, match="--config names a config file that isn't there: .*helm.yaml"):
        load_config(gone)
    monkeypatch.setenv("HELM_CONFIG", str(gone))
    with pytest.raises(ValueError, match=r"\$HELM_CONFIG names a config file that isn't there"):
        load_config()
    monkeypatch.setenv("HELM_CONFIG", "")
    assert load_config()


def test_a_refused_config_does_not_print_the_secret(tmp_path: Path) -> None:
    f = tmp_path / "helm.yaml"
    for text in ('http: {token: "hunter2-${NOPE}"}', "htpp: {token: hunter2}"):
        f.write_text(text)
        with pytest.raises(ValidationError) as e:
            load_config(f)
        assert "hunter2" not in str(e.value)
        assert text[:4] in str(e.value)
