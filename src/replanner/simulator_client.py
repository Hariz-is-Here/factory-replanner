import json
import time
from collections.abc import Iterator

import httpx


class SimulatorError(Exception):
    pass


class SimulatorClient:
    def __init__(self, base_url: str, timeout: float = 8.0):
        self.http = httpx.Client(base_url=base_url, timeout=timeout)
        self.base_url = base_url

    def _get(self, path: str) -> dict:
        for attempt in range(3):
            try:
                response = self.http.get(path)
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPError, ValueError) as error:
                if attempt == 2:
                    raise SimulatorError(f"could not read {path} from the factory ({type(error).__name__})") from error
                time.sleep(0.3 * (attempt + 1))

    def _post(self, path: str, body: dict) -> dict:
        try:
            response = self.http.post(path, json=body)
        except httpx.HTTPError as error:
            raise SimulatorError(f"could not send to the factory ({type(error).__name__})") from error
        try:
            data = response.json()
        except ValueError as error:
            raise SimulatorError("the factory sent an unreadable answer") from error
        if response.status_code >= 400:
            raise SimulatorError(str(data.get("error", f"status {response.status_code}")))
        return data

    def master(self) -> dict:
        return self._get("/master")

    def briefing(self) -> dict:
        return self._get("/briefing")

    def clock(self) -> dict:
        return self._get("/clock")

    def report(self) -> dict:
        return self._get("/report")

    def dry_run(self, plan: dict) -> dict:
        return self._post("/plan?dry_run=1", plan)

    def send(self, plan: dict) -> dict:
        return self._post("/plan", plan)

    def events(self) -> Iterator[tuple[str, dict]]:
        with self.http.stream("GET", "/events/stream", timeout=httpx.Timeout(10, read=60)) as response:
            name = ""
            for line in response.iter_lines():
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    yield name, json.loads(line[5:].strip() or "{}")
