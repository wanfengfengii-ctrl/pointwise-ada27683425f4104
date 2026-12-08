import http.client
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.fixtures import DISCONNECTED, DeskTestCase
from tests.http_client import Request, finish_request, mark_request, receipt_request


class JsonRelay:
    "A loopback relay with optional callbacks before delivery and after a complete reply."

    def __init__(self, target_port, *, before=None, after=None):
        self.target_port = target_port
        self.before = before
        self.after = after

    def __enter__(self):
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.forward()

            def do_POST(self):
                self.forward()

            def forward(self):
                self.close_connection = True
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if relay.before and relay.before(self.command, self.path, body):
                    return
                target = relay.target_port()
                if target is None:
                    return
                connection = http.client.HTTPConnection("127.0.0.1", target, timeout=10)
                headers = {
                    name: value for name, value in self.headers.items()
                    if name.lower() not in {"host", "connection", "content-length"}
                }
                try:
                    connection.request(self.command, self.path, body=body or None, headers=headers)
                    with connection.getresponse() as response:
                        status = response.status
                        content_type = response.getheader("Content-Type", "application/json")
                        data = response.read()
                except (OSError, http.client.HTTPException):
                    return
                finally:
                    connection.close()
                if relay.after and relay.after(self.command, self.path, status, data):
                    return
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class OrdinaryDeskComparison(DeskTestCase):
    def test_two_frames_and_lost_reply(self):
        sample_path = Path(__file__).resolve().parent / "samples" / "reassignment.json"
        inputs = json.loads(sample_path.read_text(encoding="utf-8"))
        back = self.start_desk("back")
        p_release = self.publish(**inputs["source"]["lesson"])
        q_release = self.publish(desk=back, **inputs["target"]["lesson"])
        p = self.claim(p_release["release_id"], "P", inputs["source"]["face"])["frame_id"]
        q = self.claim(q_release["release_id"], "Q", inputs["target"]["face"], desk=back)["frame_id"]
        m = self.mark(p, "M", inputs["source"]["desk_cell"])
        local = mark_request(q, "L", "back", inputs["target"]["other_desk_cell"])
        target_cell = inputs["target"]["canonical_cell"]
        p_finish = finish_request(p, "sign-P")
        q_finish = finish_request(q, "sign-Q")

        parked = threading.Event()
        release = threading.Event()
        replies = []

        def hold_post(method, path, body):
            if (method, path) == (local.method, local.path):
                parked.set()
                if not release.wait(5):
                    raise TimeoutError("the paused HTTP request was not released")
            return False

        def drop_post_reply(method, path, status, data):
            if (method, path) != (local.method, local.path):
                return False
            replies.append((status, json.loads(data)))
            return True

        with JsonRelay(lambda: back.port, before=hold_post, after=drop_post_reply) as link:
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(local.send, link.port)
                try:
                    self.assertTrue(parked.wait(5), "relay did not pause the POST")
                    status, _ = receipt_request(q, "L").send(link.port)
                    self.assertEqual(status, 404)
                finally:
                    release.set()
                with self.assertRaises(DISCONNECTED):
                    pending.result(timeout=10)
            accepted = self.expect(receipt_request(q, "L"), 200, desk=back)
            self.assertEqual(replies, [(200, accepted)])
            self.assertEqual(accepted["actual_sequence"], 1)
            self.assertEqual(back.deliver(local), (200, accepted))

        missing = self.expect(q_finish, 409, desk=back)["missing"]
        self.assertEqual(missing, [target_cell])
        p_piece = self.expect(p_finish, 200)
        self.assertEqual([row["receipt"] for row in p_piece["sources"]], [m])
        n = self.expect(mark_request(q, "N", "back", inputs["target"]["desk_cell"]), 200, desk=back)
        self.assertEqual((n["canonical_cell"], n["actual_sequence"]), (target_cell, 2))
        q_piece = self.expect(q_finish, 200, desk=back)
        self.assertEqual([row["receipt"] for row in q_piece["sources"]], [accepted, n])
        for desk, frame, original, piece in ((self.desk, p, m, p_piece), (back, q, n, q_piece)):
            desk.restart()
            self.assertEqual(self.expect(receipt_request(frame, original["request_id"]), 200, desk=desk), original)
            piece_id = piece["piece_id"]
            self.assertEqual(self.expect(Request("GET", f"/pieces/{piece_id}"), 200, desk=desk), piece)
        print("V1_COMPARISON " + json.dumps({
            "front_sources": [row["receipt"]["request_id"] for row in p_piece["sources"]],
            "missing_at_back_before_N": missing,
            "back_sources_after_N": [row["receipt"]["request_id"] for row in q_piece["sources"]],
            "lost_reply_recovered": accepted,
        }, sort_keys=True), flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
