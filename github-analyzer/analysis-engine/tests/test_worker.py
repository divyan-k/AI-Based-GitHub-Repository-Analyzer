from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.worker import dispatch_chunk_chord


class WorkerTests(unittest.TestCase):
    def test_dispatch_chunk_chord_builds_workflow(self) -> None:
        chunks = [{"id": "c1"}, {"id": "c2"}]
        fake_async_result = MagicMock()
        fake_async_result.then = MagicMock()
        fake_workflow = MagicMock(return_value=fake_async_result)

        with patch(
            "app.worker.process_chunk.s",
            side_effect=lambda job_id, c, _raw: f"sig:{job_id}:{c['id']}",
        ) as sig_mock, patch(
            "app.worker.aggregate_results.s", return_value="agg_sig"
        ) as agg_sig, patch("app.worker.generate_report.s", return_value="report_sig") as report_sig, patch(
            "app.worker.chain", return_value="chain_sig"
        ) as chain_mock, patch("app.worker.chord", return_value=fake_workflow) as chord_mock:
            dispatch_chunk_chord(job_id="job-1", chunks=chunks)

        self.assertEqual(sig_mock.call_count, 2)
        agg_sig.assert_called_once_with("job-1", {}, [], [], "")
        chain_mock.assert_called_once_with("agg_sig", "report_sig")
        chord_mock.assert_called_once()
        c_args, _ = chord_mock.call_args
        self.assertEqual(c_args[0], ["sig:job-1:c1", "sig:job-1:c2"])
        self.assertEqual(c_args[1], "chain_sig")
        report_sig.assert_called_once_with("job-1")
        fake_workflow.assert_called_once()


if __name__ == "__main__":
    unittest.main()
