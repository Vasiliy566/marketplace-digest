"""Seed local Markdown prompts (prompts/*.md) into Langfuse Prompt Management."""

import os
from pathlib import Path
import httpx

LANGFUSE_HOST = os.environ.get("LANGFUSE_HOST", "http://localhost:3030").rstrip("/")
PUBLIC_KEY = os.environ.get("LANGFUSE_PUBLIC_KEY", "pk-lf-demo-public")
SECRET_KEY = os.environ.get("LANGFUSE_SECRET_KEY", "sk-lf-demo-secret")
PROMPTS_DIR = Path("prompts")

PROMPTS = (
    ("marketplace-digest-system", PROMPTS_DIR / "system.md"),
    ("marketplace-digest-user", PROMPTS_DIR / "user.md"),
)


def main() -> None:
    with httpx.Client(timeout=15.0) as client:
        for name, path in PROMPTS:
            content = path.read_text(encoding="utf-8").strip()
            resp = client.post(
                f"{LANGFUSE_HOST}/api/public/v2/prompts",
                auth=(PUBLIC_KEY, SECRET_KEY),
                json={
                    "type": "text",
                    "name": name,
                    "prompt": content,
                    "labels": ["production"],
                    "config": {"temperature": 0.1, "response_format": "json_object"},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            print(f"Seeded {name} -> v{data.get('version')} (labels={data.get('labels')})")


if __name__ == "__main__":
    main()
