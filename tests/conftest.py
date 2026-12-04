import os
import random
import sys
from datetime import date
from pathlib import Path

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bondengine.generator import random_bond  # noqa: E402

# Derandomised so every run (CI, Docker, a reviewer's laptop) checks the same cases.
settings.register_profile(
    "default",
    max_examples=int(os.environ.get("HYPOTHESIS_EXAMPLES", "150")),
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("default")

SETTLE = date(2026, 12, 7)
DATA = ROOT / "data" / "sample"


def bonds_at(settle: date = SETTLE):
    """Strategy: random term sheets (every convention) that are live at ``settle``."""
    return (
        st.integers(min_value=0, max_value=2**32 - 1)
        .map(lambda seed: random_bond(random.Random(seed), settle, seed % 10_000_000))
        .filter(lambda b: b.issue_date <= settle < b.maturity)
    )
