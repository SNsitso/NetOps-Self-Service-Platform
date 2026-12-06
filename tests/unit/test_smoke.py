"""Smoke test: the package is installed and importable."""

import netops


def test_package_is_importable() -> None:
    assert netops.__doc__ is not None
