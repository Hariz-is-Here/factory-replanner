import contextlib
import io
import json
import runpy
import sys
import urllib.request
from unittest.mock import patch

from replanner.evaluation.simulator import LocalSimulator, simulator_dir


def play_baseline(scenario: dict) -> dict:
    simulator = LocalSimulator(scenario)

    def answer(request, *_, **__):
        path = request.full_url.split("8090", 1)[1].split("?")[0]
        if path == "/plan":
            result = simulator.submit(json.loads(request.data))
        else:
            result = {"/master": simulator.master, "/briefing": simulator.briefing, "/report": simulator.report}[path]()
        return io.StringIO(json.dumps(result))

    with patch.object(urllib.request, "urlopen", answer), patch.object(sys, "argv", ["baseline_client.py"]), contextlib.redirect_stdout(io.StringIO()):
        runpy.run_path(str(simulator_dir() / "baseline_client.py"))
    return simulator.report()
