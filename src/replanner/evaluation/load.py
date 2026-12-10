import re
import statistics
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

PATHS = ("/", "/orders", "/materials", "/stations", "/changes", "/messages", "/results")


def open_pages(client, times: int) -> list[float]:
    seconds = []
    for n in range(times):
        started = time.perf_counter()
        response = client.get(PATHS[n % len(PATHS)])
        seconds.append(time.perf_counter() - started if response.status_code == 200 else float("inf"))
    return seconds


def load_test(new_client: Callable, username: str, password: str, planners: int = 50, pages: int = 20) -> dict:
    first = new_client()
    page = first.post("/signin", data={"username": username, "password": password})
    if not re.search(r'name="csrf"', page.text):
        raise ValueError("sign in failed")
    cookies = dict(first.cookies)
    clients = [first]
    for _ in range(planners - 1):
        client = new_client()
        client.cookies.update(cookies)
        clients.append(client)
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=planners) as pool:
        seconds = sorted(s for part in pool.map(lambda c: open_pages(c, pages), clients) for s in part)
    good = [s for s in seconds if s != float("inf")]
    return {
        "planners": planners,
        "pages": len(seconds),
        "failed": len(seconds) - len(good),
        "pages_a_second": round(len(good) / (time.perf_counter() - started), 1),
        "typical_seconds": round(statistics.median(good), 3) if good else None,
        "slowest_5_percent_seconds": round(good[int(0.95 * (len(good) - 1))], 3) if good else None,
    }
