from concurrent.futures import ThreadPoolExecutor
import threading
import unittest

from hardware_free_support import AqsState


class SharedAqsStateTests(unittest.TestCase):
    def test_publication_and_reading_do_not_leak_mutable_references(self):
        state = AqsState()
        data = {"gas_estimates": {"channels": {"reducing": {"estimated_ppm": 12.0}}}}
        state.publish(data)
        data["gas_estimates"]["channels"]["reducing"]["estimated_ppm"] = 999
        snapshot = state.latest()
        self.assertEqual(snapshot["gas_estimates"]["channels"]["reducing"]["estimated_ppm"], 12)
        snapshot["gas_estimates"]["channels"].clear()
        self.assertIn("reducing", state.latest()["gas_estimates"]["channels"])

    def test_concurrent_publication_reading_and_page_requests(self):
        state = AqsState()
        state.publish({"sequence": 0, "nested": {"sequence": 0}})
        barrier = threading.Barrier(5, timeout=5)

        def publish():
            barrier.wait()
            for sequence in range(1, 1001):
                state.publish({"sequence": sequence, "nested": {"sequence": sequence}})
                state.set_page("camera" if sequence % 2 else "ip")

        def read():
            barrier.wait()
            for _ in range(1000):
                snapshot = state.latest()
                self.assertEqual(snapshot["sequence"], snapshot["nested"]["sequence"])
                snapshot["nested"]["sequence"] = -1
                self.assertIn(state.consume_page_request(), (None, "camera", "ip"))

        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = [executor.submit(publish), *(executor.submit(read) for _ in range(4))]
            for future in futures:
                future.result(timeout=10)
        self.assertEqual(state.latest(), {"sequence": 1000, "nested": {"sequence": 1000}})

    def test_latest_page_request_is_consumed_once(self):
        state = AqsState()
        self.assertIsNone(state.consume_page_request())
        state.set_page("camera")
        state.set_page("ip")
        self.assertEqual(state.consume_page_request(), "ip")
        self.assertIsNone(state.consume_page_request())


if __name__ == "__main__":
    unittest.main()
