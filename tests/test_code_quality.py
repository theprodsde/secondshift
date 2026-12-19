"""Exception-path and boundary tests from the code-quality audit.

Standard: codingharnes-kg clean-code ("surface specific errors instead
of swallowing them", "validate external input at system boundaries")
and observability-recovery (actionable logs, no secrets in logs).
"""

import importlib.util
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from secondshift.faultgraph import SignalCheck
from secondshift.gate import verify, verify_candidates
from secondshift.meko import MekoClient, MekoError
from secondshift.memory import MekoStore
from secondshift.models import Environment, Incident, MemoryRecord
from secondshift.rcaeval import investigate, load_cases, series_signals
from secondshift.seedpack import load_seedpack
from secondshift.serialization import KIND, record_from_metadata
from secondshift.simulator import scenario_a


def _client(transport):
    return MekoClient(endpoint="http://127.0.0.1:7777/mcp", transport=transport)


class MekoErrorPathsTest(unittest.TestCase):
    def test_transport_failure_becomes_meko_error(self):
        def boom(url, headers, body):
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(MekoError) as ctx:
            _client(boom).list_datapacks("conv-1")
        self.assertIn("connection refused", str(ctx.exception))

    def test_invalid_json_becomes_meko_error(self):
        client = _client(lambda u, h, b: b"<html>not json</html>")
        with self.assertRaises(MekoError):
            client.list_datapacks("conv-1")

    def test_non_dict_reply_becomes_meko_error(self):
        client = _client(lambda u, h, b: b"[1, 2, 3]")
        with self.assertRaises(MekoError):
            client.list_datapacks("conv-1")

    def test_malformed_search_result_is_not_silent_empty(self):
        # A reply shape we do not understand must not read as "no memory":
        # that would silently fake a cold start.
        replies = iter([
            json.dumps({"result": {}}).encode(),          # initialize
            b"",                                            # notification
            json.dumps({"result": {"content": [
                {"type": "text", "text": json.dumps({"unexpected": True})}
            ]}}).encode(),
        ])
        client = _client(lambda u, h, b: next(replies))
        with self.assertRaises(MekoError):
            client.search_memories("q", agent_id="a", conversation_id="c")

    def test_api_key_never_logged(self):
        def boom(url, headers, body):
            raise urllib.error.URLError("down")

        client = MekoClient(
            endpoint="https://mcp.example.test/mcp",
            api_key="mko_tkn_secretvalue",
            transport=boom,
        )
        with self.assertLogs("secondshift.meko", level="DEBUG") as logs, \
                self.assertRaises(MekoError):
            client.list_datapacks("conv-1")
        self.assertNotIn("mko_tkn_secretvalue", "\n".join(logs.output))

    def test_non_http_endpoint_rejected_at_boundary(self):
        with self.assertRaises(ValueError):
            MekoClient(endpoint="ftp://example.test/mcp")


class SerializationBoundaryTest(unittest.TestCase):
    def test_malformed_metadata_returns_none_not_crash(self):
        bad_payloads = [
            {"kind": KIND, "record": ["not", "a", "dict"]},
            {"kind": KIND, "record": {"symptoms": "a string, not a list"}},
            {"kind": KIND, "record": {"environment": "not-a-dict"}},
            {"kind": KIND, "record": {"recorded_at": "yesterday"}},
            {"kind": KIND, "record": {"dead_ends": "not-a-list"}},
            {"kind": KIND, "record": {"incident_id": 42}},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assertIsNone(record_from_metadata(payload))

    def test_search_skips_non_dict_hits_with_warning(self):
        class FakeClient:
            def create_conversation(self, **kwargs):
                return "conv-1"

            def search_memories(self, query, **kwargs):
                return ["garbage", None, {"metadata": None}]

        store = MekoStore(client=FakeClient(), agent_id="triage")
        with self.assertLogs("secondshift.memory", level="WARNING"):
            self.assertEqual(store.search(scenario_a()), [])


class SeedpackBoundaryTest(unittest.TestCase):
    def _write(self, doc) -> Path:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as tmp:
            json.dump(doc, tmp)
        self.addCleanup(os.unlink, tmp.name)
        return Path(tmp.name)

    def test_missing_field_names_the_entry(self):
        path = self._write({
            "schema": "secondshift.seedpack.v1",
            "entries": [{"id": "pm-1", "title": "x"}],
        })
        with self.assertRaises(ValueError) as ctx:
            load_seedpack(path)
        self.assertIn("pm-1", str(ctx.exception))

    def test_symptoms_string_rejected(self):
        entry = {
            "id": "pm-1", "title": "t", "org": "o", "year": 2020,
            "category": "c", "service": "s", "symptoms": "one string",
            "root_cause": "r", "fix": "f", "source_url": "https://x.test",
            "license_note": "n",
        }
        path = self._write({"schema": "secondshift.seedpack.v1", "entries": [entry]})
        with self.assertRaises(ValueError):
            load_seedpack(path)

    def test_non_dict_document_rejected(self):
        path = self._write(["not", "a", "dict"])
        with self.assertRaises(ValueError):
            load_seedpack(path)


class GateBoundaryTest(unittest.TestCase):
    def _record(self, **overrides):
        incident = scenario_a()
        base = {
            "incident_id": "INC-A", "service": incident.service,
            "symptoms": incident.symptoms, "root_cause": incident.root_cause,
            "verified_fix": incident.verified_fix,
            "environment": incident.environment, "recorded_at": time.time(),
        }
        return MemoryRecord(**{**base, **overrides})

    def test_recall_scores_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            verify_candidates(
                scenario_a(), [self._record()], recall_scores=[0.9, 0.8]
            )

    def test_future_recorded_at_does_not_read_as_negative_age(self):
        record = self._record(recorded_at=time.time() + 86400)
        decision = verify(scenario_a(), record)
        self.assertNotIn("-1", " ".join(decision.reasons))
        self.assertTrue(any("future" in r for r in decision.reasons))


class FaultGraphBoundaryTest(unittest.TestCase):
    def test_invalid_signal_op_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            SignalCheck("pool_wait_queue", "==", 10, "why")


class RcaEvalBoundaryTest(unittest.TestCase):
    def test_investigate_empty_telemetry_raises_clear_error(self):
        incident = Incident(
            id="re2ob_x_cpu_1", service="frontend", symptoms=("slow",),
            environment=Environment({}, {}), telemetry={},
        )
        with self.assertRaises(RuntimeError) as ctx:
            investigate(incident)
        self.assertIn("no telemetry", str(ctx.exception))

    def test_negative_limit_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, \
                self.assertRaises(ValueError):
            load_cases(Path(tmp), limit=-1)

    def test_ragged_columns_rejected(self):
        columns = {"time": [1.0, 2.0, 3.0], "svc_cpu": [1.0]}
        with self.assertRaises(ValueError):
            series_signals(columns, inject_time=2.0)


class CliBoundaryTest(unittest.TestCase):
    def test_unconfigured_meko_is_clean_error_not_traceback(self):
        from secondshift.cli import main

        with mock.patch.dict(os.environ, {}, clear=True):
            code = main(["demo", "--store", "meko"])
        self.assertEqual(code, 2)

    def test_negative_rcaeval_limit_rejected_by_argparse(self):
        from secondshift.cli import main

        with self.assertRaises(SystemExit):
            main(["rcaeval", "--limit", "-3"])

    def test_invalid_port_rejected_by_argparse(self):
        from secondshift.cli import main

        with self.assertRaises(SystemExit):
            main(["dashboard", "--port", "99999"])


class DownloadScriptTest(unittest.TestCase):
    def _load_script(self):
        path = Path(__file__).parent.parent / "scripts" / "download_rcaeval.py"
        spec = importlib.util.spec_from_file_location("download_rcaeval", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_failed_fetch_leaves_no_partial_file(self):
        module = self._load_script()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)

            class FlakyResponse:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def read(self, size=-1):
                    raise urllib.error.URLError("dropped mid-stream")

            with mock.patch.object(
                module.urllib.request, "urlopen",
                lambda url, timeout=None: FlakyResponse(),
            ), self.assertRaises(urllib.error.URLError):
                module.fetch("re2ob_x_cpu_1", out)
            leftovers = list(out.rglob("*"))
            self.assertEqual([p for p in leftovers if p.is_file()], [])


if __name__ == "__main__":
    unittest.main()
