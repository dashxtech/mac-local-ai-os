from pathlib import Path

import httpx

from app.core.config import SPLASH_URL as BASE_URL
from app.core.config import CONFIG_DIR

KEY_FILE = CONFIG_DIR / "splash-api-key"


class SplashProvider:
    id = "splash"
    name = "Splash"
    local = True

    def client(self):
        try:
            key = KEY_FILE.read_text().strip()
        except FileNotFoundError:
            key = ""        # Splash asks for no key by default

        return httpx.AsyncClient(
            base_url=BASE_URL,
            headers={
                **({"Authorization": f"Bearer {key}"} if key else {}),
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(
                connect=5.0,
                read=600.0,
                write=30.0,
                pool=5.0,
            ),
            trust_env=False,
            follow_redirects=False,
        )

    async def models(self):
        async with self.client() as client:
            response = await client.get(
                "/v1/models",
                timeout=10.0,
            )
            response.raise_for_status()
            return response.json()["data"]

    async def completion(self, payload):
        async with self.client() as client:
            response = await client.post(
                "/v1/chat/completions",
                json=payload,
            )
            response.raise_for_status()
            return response.json()


splash = SplashProvider()
