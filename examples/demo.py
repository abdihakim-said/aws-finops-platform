"""Offline walkthrough against mocked AWS, Azure and Google Cloud accounts.

    python examples/demo.py
    python examples/demo.py --cloud aws

Needs the dev extra for the AWS half (moto). Azure and GCP use in-memory clients.
No cloud credentials and no API keys.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from finops.demo import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
