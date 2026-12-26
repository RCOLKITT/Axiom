"""Tests for the helpers in axiom.errors."""

from __future__ import annotations

import pytest

from axiom.errors import AxiomError, require_extra


class TestRequireExtra:
    def test_an_installed_package_is_returned(self) -> None:
        assert require_extra("json", "none", "Nothing").dumps({}) == "{}"

    def test_a_missing_package_names_the_extra_to_install(self) -> None:
        with pytest.raises(AxiomError) as error:
            require_extra("not_a_real_package.sub", "cross-vendor", "A model from another vendor")

        message = str(error.value)
        assert message.startswith("A model from another vendor needs the 'not_a_real_package'")
        assert "pip install 'axiom-spec[cross-vendor]'" in message
