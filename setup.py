"""Shim so `pip install -e .` also works with older pip (< 21.3), e.g. the one shipped with macOS.
All settings live in pyproject.toml."""
from setuptools import setup

setup()
