"""
quick_push.py — Push extension schema directly (bypasses CLI entry point).

Usage:
    cd notes_app/
    python quick_push.py
"""

import os
import sys

from dotenv import load_dotenv

from askdiana.client import AskDianaClient
from askdiana.discovery import discover_models
from askdiana.models import register_all_models


def main() -> None:
    load_dotenv()
    api_key = os.environ.get("ASKDIANA_API_KEY", "")
    base_url = os.environ.get("ASKDIANA_BASE_URL", "https://app.askdiana.ai")
    install_id = os.environ.get("ASKDIANA_INSTALL_ID", "")

    if not api_key:
        sys.exit("Error: ASKDIANA_API_KEY not found in .env")
    if not install_id:
        sys.exit("Error: ASKDIANA_INSTALL_ID not found in .env")

    print(f"API key : {api_key[:12]}...")
    print(f"Base URL: {base_url}")
    print(f"Install : {install_id}")
    print()

    models = discover_models("models")
    if not models:
        sys.exit("No models found in models/ directory.")
    print(f"Found {len(models)} model(s): {[m.__name__ for m in models]}")

    client = AskDianaClient(api_key=api_key, base_url=base_url)
    print(f"Registered: {register_all_models(client, install_id, '1.0.0', *models)}")
    for model in models:
        print(f"Applied {model.__tablename__}: {model.apply(client, install_id)}")

    print()
    print("Done! Schema pushed successfully.")


if __name__ == "__main__":
    main()
