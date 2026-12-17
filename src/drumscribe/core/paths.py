"""Checkout-relative data locations (trained models and reference data shipped with the program)."""

from pathlib import Path


def _checkout() -> Path:
    checkout = Path(__file__).resolve().parents[3]  # src/drumscribe/core/paths.py
    return checkout if (checkout / "pyproject.toml").exists() else Path.cwd().resolve()


CHECKOUT = _checkout()
ROOT = CHECKOUT  # older stored relative paths are relative to the checkout
DATA = Path(__import__("os").environ["DRUMSCRIBE_DATA"]).expanduser().resolve() if __import__("os").environ.get("DRUMSCRIBE_DATA") else CHECKOUT / "data"
BENCHMARK = CHECKOUT / "benchmark"


def resolve(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else CHECKOUT / p
