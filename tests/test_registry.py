"""Registry writes must not lose concurrent updates (seed processes race the sync run)."""
import importlib.util
import sys
import threading
from pathlib import Path

_spec = importlib.util.spec_from_file_location("pin_agents_core_reg", Path(__file__).parents[1] / "pin_agents_core.py")
core = importlib.util.module_from_spec(_spec)
sys.modules["pin_agents_core_reg"] = core
_spec.loader.exec_module(core)


def test_registry_txn_no_lost_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "data_dir", lambda: tmp_path)

    def bump(i):
        with core.registry_txn() as reg:
            reg["agents"][f"s{i}"] = {"session_id": f"s{i}", "profile": f"p{i}", "title": str(i)}

    threads = [threading.Thread(target=bump, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(core.load_registry()["agents"]) == 20
