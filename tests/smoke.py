"""Integration smoke test. Use only a disposable test instance."""
import asyncio
import os
import secrets
from urllib.parse import urlparse

import httpx
import websockets

URL = os.environ.get("CHAT_URL", "http://127.0.0.1:8080").rstrip("/")
assert urlparse(URL).hostname in ("127.0.0.1", "localhost"), "Run locally against a test instance"
tag = secrets.token_hex(4)
password = secrets.token_urlsafe(16)


async def main():
    async with httpx.AsyncClient(base_url=URL, timeout=15, trust_env=False) as client:
        async def submit(path, **payload):
            response = await client.post(path, json=payload)
            response.raise_for_status()
            return response.json()

        async def account(prefix):
            creds = dict(username=prefix + tag, password=password)
            result = await submit("/api/register", **creds)
            assert result["token"]
            return (await submit("/api/login", **creds))["token"]

        first, second = await account("writer"), await account("reader")
        a, b = {"Authorization": f"Bearer {first}"}, {"Authorization": f"Bearer {second}"}
        response = await client.get("/api/channels")
        assert response.status_code == 401
        res = await client.patch("/api/me", headers=a, json={"display_name":"Автор", "bio":"Демо"})
        assert res.status_code == 200 and res.json()["bio"] == "Демо"
        res = await client.post("/api/channels", headers=a, json={"name":"Проверка " + tag})
        assert res.status_code == 201, res.text
        channel = res.json()["id"]
        path = f"/api/channels/{channel}/messages"
        socket = URL.replace("http://", "ws://", 1) + f"/api/ws/{channel}"
        async with websockets.connect(socket, origin=URL, proxy=None) as ws:
            await ws.send(second)
            assert '"ready"' in await asyncio.wait_for(ws.recv(), 5)
            res = await client.post(path, headers=a, json={"body":"Проверка доставки " + tag})
            assert res.status_code == 201 and res.json()["display_name"] == "Автор", res.text
            created = res.json()
            assert '"message"' in await asyncio.wait_for(ws.recv(), 5)
        res = await client.get(path, headers=b)
        assert any(m["id"] == created["id"] for m in res.json())
        res = await client.get(path, headers=b, params={"before": created["id"]})
        assert res.json() == []
        for _ in range(75 if os.getenv("REQUIRE_ELASTIC") else 1):
            res = await client.get("/api/search", headers=b, params={"q":tag, "channel_id":channel})
            result = res.json()
            if result.get("engine") == "elasticsearch" or not os.getenv("REQUIRE_ELASTIC"):
                break
            await asyncio.sleep(2)
        assert any(m["id"] == created["id"] for m in result["items"])
        if os.getenv("REQUIRE_ELASTIC"):
            assert result["engine"] == "elasticsearch", result
        if os.getenv("REQUIRE_VECTOR"):
            for _ in range(36):
                res = await client.get("/api/search", headers=b, params={"q":"доставка", "channel_id":channel,"mode":"semantic"}, timeout=40)
                if res.is_success and any(m["id"] == created["id"] for m in res.json()["items"]):
                    break
                await asyncio.sleep(5)
            else:
                raise AssertionError(f"Vector result unavailable: {res.status_code} {res.text}")
            assert res.json()["engine"] == "pgvector"
        assert (await client.post("/api/logout", headers=a)).status_code == 200
        assert (await client.get("/api/me", headers=a)).status_code == 401
    print("OK: login, profile, channels, WebSocket, persistence, history, search, logout")


if __name__ == "__main__":
    asyncio.run(main())
