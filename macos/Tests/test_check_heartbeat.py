#!/usr/bin/env python3
"""Exercise heartbeat evidence checks offline, without changing a recorded run."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from check_heartbeat import DEFAULT, check


def event(report, name):
    return next(item for item in report["timeline"] if item["event"] == name)


class RecoveryChecks(unittest.TestCase):
    def exercise(self, source, active, cases):
        original = json.loads(source.read_bytes())
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            path = Path(folder) / "trial.json"
            path.write_text(json.dumps(original))
            check(path, active, 5.0, set())
            for name, change, expected in cases:
                with self.subTest(case=name):
                    report = copy.deepcopy(original)
                    change(report)
                    path.write_text(json.dumps(report))
                    with self.assertRaisesRegex(ValueError, expected):
                        check(path, active, 5.0, set())

    def test_active(self):
        def repeat_hash(report):
            first, second, *_ = (e for e in report["timeline"] if e["event"] == "read")
            second["sha256"] = first["sha256"]

        self.exercise(DEFAULT.with_name(DEFAULT.stem + "-active.json"), True, [
            ("exclusion at the limit", lambda r: event(r, "active_excluded").update(seconds=5.0),
             "late exclusion"),
            ("wrong total", lambda r: event(r, "totals").update(peerRead=42), "incorrect peerRead total"),
            ("wrong worker", lambda r: event(r, "provider_started").update(pid=1), "replacement process differs"),
            ("duplicate content", repeat_hash, "file hash missing or repeated"),
            ("different mount", lambda r: event(r, "mounted").update(device=0), "Mac restarted"),
            ("different peer", lambda r: event(r, "verified").update(sameWindowsID=False), "pairing changed"),
            ("early file", lambda r: event(r, "active_verified").update(firstFileSeconds=0.001),
             "file timer disagrees"),
            ("early pool", lambda r: event(r, "active_verified").update(fullPoolSeconds=0.001),
             "pool timer disagrees"),
            ("failed provider", lambda r: r["providers"][1].update(exitCode=1), "wrong Windows exit sequence"),
            ("no reverse read", lambda r: r["providers"][1].update(reverseVerified=False), "missing transfer"),
            ("no silence", lambda r: r["providers"][2].update(withheld=0), "silent peer test missing"),
        ])

    def test_interrupted_idle(self):
        self.exercise(DEFAULT.with_name("bonjour-recovery-0.4.1-fault.json"), False, [
            ("no payload interruption", lambda r: r["providers"][2].update(dropped=False),
             "unexpected interruption state"),
            ("pool at the limit", lambda r: event(r, "fault_recovered").update(secondsFromCommand=5.0),
             "replacement pool missed budget"),
            ("no heartbeat", lambda r: r["providers"][0].update(replySpanMs=0), "idle heartbeat interval"),
            ("short outage", lambda r: event(r, "offline_verified").update(seconds=50), "short outage"),
        ])


if __name__ == "__main__":
    unittest.main()
