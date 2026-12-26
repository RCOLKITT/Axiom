"""Tests for the helpers in axiom.errors."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from axiom import errors
from axiom.errors import MissingExtraError, require_extra


def _uninstall(monkeypatch: pytest.MonkeyPatch, *packages: str) -> None:
    """Make require_extra see the given packages as not installed."""
    real = importlib.import_module

    def fake(name: str, package: str | None = None) -> ModuleType:
        if name.split(".")[0] in packages:
            raise ImportError(f"No module named '{name}'")
        return real(name, package)

    monkeypatch.setattr(errors.importlib, "import_module", fake)


class TestRequireExtra:
    def test_an_installed_package_is_returned(self) -> None:
        assert require_extra("json", "none", "Nothing").dumps({}) == "{}"

    def test_a_missing_package_names_the_extra_to_install(self) -> None:
        with pytest.raises(MissingExtraError) as error:
            require_extra("not_a_real_package.sub", "cross-vendor", "A model from another vendor")

        message = str(error.value)
        assert message.startswith("A model from another vendor needs the 'not_a_real_package'")
        assert "pip install 'axiom-spec[cross-vendor]'" in message


class TestFeaturesWithoutTheirExtra:
    def test_a_reviewer_from_another_vendor_asks_for_the_extra(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from axiom.verify import adversarial

        def author_client(**_: object) -> str:
            raise AssertionError("another vendor's model must not go to the author's client")

        _uninstall(monkeypatch, "litellm")
        monkeypatch.setattr(adversarial, "call_llm", author_client)

        with pytest.raises(MissingExtraError, match=r"axiom-spec\[cross-vendor\]"):
            adversarial._ask_reviewer("prompt", "openai/some-model", 0.0, 5)

    def test_the_authors_models_need_no_extra(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from axiom.verify import adversarial

        _uninstall(monkeypatch, "litellm")
        monkeypatch.setattr(adversarial, "call_llm", lambda **_: "reply")

        assert adversarial._ask_reviewer("prompt", "claude-some-model", 0.0, 5) == "reply"

    def test_a_fastapi_router_is_not_run_without_the_extra(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from axiom.verify import http_runner, performance_runner

        _uninstall(monkeypatch, "fastapi")
        code = "raise RuntimeError('router code ran')\n"

        for load in (http_runner._load_router, performance_runner._load_router):
            with pytest.raises(MissingExtraError, match=r"axiom-spec\[fastapi\]"):
                load(code)

    def test_the_lsp_script_says_how_to_install_it(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from axiom.cli.lsp_cmd import start_lsp

        _uninstall(monkeypatch, "pygls")

        with pytest.raises(SystemExit) as stop:
            start_lsp()

        assert stop.value.code == 1
        assert "pip install 'axiom-spec[lsp]'" in capsys.readouterr().err

    def test_an_unknown_provider_is_not_sent_to_the_authors_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from axiom.errors import AxiomError
        from axiom.verify import adversarial

        def author_client(**_: object) -> str:
            raise AssertionError("a model written with a provider is not the author's")

        monkeypatch.setattr(adversarial, "call_llm", author_client)

        with pytest.raises(AxiomError, match="Cannot tell which provider"):
            adversarial._ask_reviewer("prompt", "no-such-provider/some-model", 0.0, 5)
