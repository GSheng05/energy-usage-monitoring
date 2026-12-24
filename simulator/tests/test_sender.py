import contextlib
import io
import json
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from appliances import MALAYSIA_TIME
from reading import Reading
from sender import HISTORICAL, LIVE, ConsoleSender, NodeRedSender, ProgressSender, Sender


def reading(minute, watts=1200):
    return Reading("aircon", datetime(2026, 12, 22, 20, minute, tzinfo=MALAYSIA_TIME), watts, 0.04)


class FakeNodeRed:
    """A small local server that records what it receives and replies with a chosen status."""

    def __init__(self, port=0):
        self.received = []
        self.statuses = []  # replies to give first, then 200
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                status = fake.statuses.pop(0) if fake.statuses else 200
                fake.received.append((status, self.path, self.headers["Content-Type"],
                                      json.loads(body)))
                self.send_response(status)
                self.end_headers()

            def log_message(self, *args):
                pass

        self._server = HTTPServer(("127.0.0.1", port), Handler)
        self.port = self._server.server_port
        self.url = f"http://127.0.0.1:{self.port}/readings"
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    def accepted_times(self):
        return [body[0]["timestamp"][14:16] for status, _, _, body in self.received
                if status == 200]


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def start_server(self, port=0):
        server = FakeNodeRed(port)
        self.addCleanup(server.stop)
        return server

    def test_base_class_cannot_be_created(self):
        with self.assertRaises(TypeError):
            Sender()

    def test_console_sender_prints_one_line_per_reading(self):
        self.assertTrue(ConsoleSender().send([reading(0), reading(2)], LIVE))
        lines = [json.loads(line) for line in self.output.getvalue().splitlines()]
        self.assertEqual(lines, [reading(0).to_dict(), reading(2).to_dict()])

    def test_posts_one_json_list(self):
        server = self.start_server()
        self.assertTrue(NodeRedSender(server.url).send([reading(0), reading(2)], LIVE))
        self.assertEqual(server.received, [
            (200, "/readings?mode=live", "application/json", [reading(0).to_dict(), reading(2).to_dict()]),
        ])

    def test_keeps_readings_while_offline_then_sends_them_in_order(self):
        server = FakeNodeRed()
        port, url = server.port, server.url
        server.stop()
        sender = NodeRedSender(url, timeout_seconds=1)
        self.assertFalse(sender.send([reading(0)], LIVE))
        self.assertFalse(sender.send([reading(2)], LIVE))
        self.assertEqual(sender.waiting_count, 2)
        self.assertEqual(self.output.getvalue().count("not available"), 1)

        server = self.start_server(port)
        self.assertTrue(sender.send([reading(4)], LIVE))
        self.assertEqual(server.accepted_times(), ["00", "02", "04"])
        self.assertEqual(sender.waiting_count, 0)
        self.assertIn("available again", self.output.getvalue())

    def test_retries_when_node_red_is_still_starting(self):
        server = self.start_server()
        server.statuses = [404, 503]
        sender = NodeRedSender(server.url)
        self.assertFalse(sender.send([reading(0)], LIVE))
        self.assertFalse(sender.send([reading(2)], LIVE))
        self.assertTrue(sender.send([reading(4)], LIVE))
        self.assertEqual(server.accepted_times(), ["00", "02", "04"])

    def test_does_not_retry_rejected_readings(self):
        server = self.start_server()
        server.statuses = [400]
        sender = NodeRedSender(server.url)
        self.assertTrue(sender.send([reading(0)], LIVE))
        self.assertIn("rejected", self.output.getvalue())
        self.assertTrue(sender.send([reading(2)], LIVE))
        self.assertEqual([status for status, *_ in server.received], [400, 200])
        self.assertEqual(sender.rejected_count, 1)

    def test_labels_each_list_as_historical_or_live(self):
        server = self.start_server()
        sender = NodeRedSender(server.url)
        sender.send([reading(0), reading(2)], HISTORICAL)
        sender.send([reading(4)], LIVE)
        self.assertEqual([path for _, path, *_ in server.received],
                         ["/readings?mode=historical", "/readings?mode=live"])

    def test_waiting_lists_keep_their_label(self):
        server = self.start_server()
        server.statuses = [503]
        sender = NodeRedSender(server.url)
        sender.send([reading(0)], HISTORICAL)
        sender.send([reading(2)], LIVE)
        self.assertEqual([path[-10:] for _, path, *_ in server.received],
                         ["historical", "historical", "?mode=live"])

    def test_progress_sender_prints_a_summary_and_passes_readings_on(self):
        server = self.start_server()
        sender = ProgressSender(NodeRedSender(server.url))
        self.assertTrue(sender.send([reading(0), reading(2)], HISTORICAL))
        self.assertTrue(sender.send([reading(4)], LIVE))
        self.assertTrue(sender.send([reading(6, watts=0)], LIVE))
        self.assertEqual(self.output.getvalue().splitlines(), [
            "22 Dec  2 past readings",
            "22 Dec 20:04  total 1200 W  (aircon 1200 W)",
            "22 Dec 20:06  total 0 W  (all off)",
        ])
        self.assertEqual(len(server.received), 3)


if __name__ == "__main__":
    unittest.main()
