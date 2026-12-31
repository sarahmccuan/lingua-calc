from __future__ import annotations

import os
import threading
import webbrowser

import uvicorn

from lingua_calc.config import get_settings, is_unset as _missing


def _check_credentials(s) -> None:
    """Friendly heads-up if the chosen service's credentials look unconfigured,
    so a non-technical user gets a clear pointer to .env instead of a cryptic
    error mid-run. Only the provider in use is checked: someone on the Claude
    API has no AWS keys, and warning about them would send them the wrong way."""
    if s.provider == "anthropic":
        # Without a key in .env the SDK can still find one in the environment
        # or an `ant auth login` sign-in, so a missing key is only a warning.
        if _missing(s.anthropic_api_key) and not os.environ.get("ANTHROPIC_API_KEY"):
            lines = [
                "Claude API key is not set in .env.",
                "1. Create a key at platform.claude.com",
                "2. Add the line  ANTHROPIC_API_KEY=...your key...  to .env",
                "3. Save and run this again.",
                "(If you signed in with `ant auth login`, you can ignore this.)",
            ]
        else:
            return
    elif _missing(s.aws_access_key_id):
        lines = [
            "AWS credentials are not set yet.",
            "1. Copy '.env.template' to '.env'",
            "2. Paste your AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY",
            "3. Save and run this again.",
            "(The app will still start, but analysis will fail until this is done.)",
        ]
    else:
        return
    print("=" * 70)
    for line in lines:
        print(f"  {line}")
    print("=" * 70)


def main() -> None:
    s = get_settings()
    service = "Claude API" if s.provider == "anthropic" else "Amazon Bedrock"
    print(f"Lingua Calc: parsing with {s.model_id} via {service}")
    _check_credentials(s)
    url = f"http://{s.host}:{s.port}/"

    if s.open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    uvicorn.run(
        "lingua_calc.app:app",
        host=s.host,
        port=s.port,
        reload=False,
        factory=False,
    )


if __name__ == "__main__":
    main()
