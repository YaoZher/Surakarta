"""Live loopback checks for room cancellation, settlement and cleanup."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame

from Class.GameManager import GameManage
from Class.Globals import Globals
from networking.client import NetworkClient
from networking.server import EmbeddedServer


class RoomLifecycleTests(unittest.TestCase):
    def setUp(self):
        records = tempfile.TemporaryDirectory()
        self.addCleanup(records.cleanup)
        self.folder = Path(records.name)
        record_patch = patch("Class.GameManager.RECORDS_DIR", self.folder)
        record_patch.start()
        self.addCleanup(record_patch.stop)
        self.addCleanup(pygame.quit)
        Globals.reset()
        self.game = GameManage()
        self.session = self.game.network
        self.peer = None
        self.peer_state = None

    def wait_for(self, condition):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            self.game.network.poll()
            if self.peer:
                for event in self.peer.poll():
                    if event["type"] == "state":
                        self.peer_state = event
            if condition():
                return
            time.sleep(0.01)
        self.fail(f"Room did not reach expected state: {self.session.panel.message}")

    def pair(self, **options):
        server = EmbeddedServer("127.0.0.1", 0, cleanup_interval=0.02, **options).start()
        self.addCleanup(server.stop)
        self.addCleanup(self.session.shutdown)
        self.url = f"ws://127.0.0.1:{server.port}"
        self.session.panel.mode = "online"
        self.session.perform({"action": "connect", "name": "房主", "url": self.url, "mode": "create"})
        self.wait_for(lambda: self.session.state is not None)
        self.join_guest()

    def join_guest(self):
        self.peer_state = None
        self.peer = NetworkClient(self.url, name="来宾")
        self.addCleanup(self.peer.close)
        self.assertTrue(self.peer.start(mode="join", room=self.session.client.room))
        self.wait_for(lambda: self.peer_state and self.session.state["players"]["red"])

    def check_guest_released(self):
        self.wait_for(lambda: self.session.state["players"]["red"] is None)
        self.assertEqual(self.session.state["status"], "waiting")
        self.assertIsNone(self.session.state["result"])
        self.assertFalse(self.session.state["players"]["black"]["ready"])
        self.assertIsNone(self.game.recorder)
        self.join_guest()
        self.assertEqual(self.peer_state["status"], "waiting")

    def test_leaving_before_start_releases_guest_and_clears_ready(self):
        self.pair()
        self.session.perform({"action": "ready"})
        self.wait_for(lambda: self.peer_state["players"]["black"]["ready"])
        self.assertTrue(self.peer.send("leave"))
        self.check_guest_released()

    def test_guest_expiry_before_start_does_not_award_win(self):
        self.pair(reconnect_seconds=0.15)
        self.peer.close()
        self.check_guest_released()

    def test_host_exit_before_start_cancels_without_recording_a_draw(self):
        self.pair()
        self.assertTrue(self.session.client.send("leave"))
        self.wait_for(lambda: self.session.state["status"] == "finished")
        self.assertEqual(self.session.state["result"], {"winner": None, "reason": "cancelled"})
        self.assertIsNone(self.game.recorder)
        self.assertFalse(list(self.folder.iterdir()))

    def test_resign_rejected_before_start(self):
        self.pair()
        self.session.perform({"action": "resign"})
        self.wait_for(lambda: "双方就绪" in self.session.panel.message)
        self.assertEqual(self.session.state["status"], "waiting")
        self.assertIsNone(self.game.recorder)

    def test_host_disconnect_timeout_cancels_before_start(self):
        self.pair(reconnect_seconds=0.15)
        self.session.client.close()
        self.wait_for(lambda: self.peer_state["status"] == "finished")
        self.assertEqual(self.peer_state["result"], {"winner": None, "reason": "cancelled"})

    def test_idle_waiting_room_does_not_create_a_record(self):
        self.pair(idle_seconds=0.6)
        self.wait_for(lambda: self.session.state["status"] == "finished")
        self.assertEqual(self.session.state["result"]["reason"], "idle_timeout")
        self.assertIsNone(self.game.recorder)
        self.assertFalse(list(self.folder.iterdir()))

    def ready(self):
        self.session.perform({"action": "ready"})
        self.assertTrue(self.peer.send("ready"))
        self.wait_for(lambda: self.session.state["status"] == self.peer_state["status"] == "playing")

    def test_room_cleanup_preserves_result_and_export_without_reconnect(self):
        self.pair(finished_seconds=0.15)
        self.ready()
        self.assertTrue(self.peer.send("resign"))
        self.wait_for(lambda: self.session.finished)
        revision = self.game.recorder.revision
        self.wait_for(lambda: not self.session.client.connected)
        self.session.poll()
        self.session.open()
        self.assertEqual(self.session.panel.status, "finished")
        self.assertIn("黑方获胜", self.session.panel.message)
        self.assertFalse(self.session.panel._enabled("reconnect"))
        with patch.object(self.session.client, "reconnect") as reconnect:
            self.session.perform({"action": "reconnect"})
            reconnect.assert_not_called()
        self.assertEqual(self.game.recorder.revision, revision)
        self.assertTrue(self.game.export_record().is_file())

    def play_one_move(self):
        self.ready()
        self.assertTrue(self.session.client.send(
            "move", revision=self.session.state["revision"], start=[1, 0], end=[2, 0]))
        self.wait_for(lambda: self.session.state["ply"] == self.peer_state["ply"] == 1)

    def check_host_departure(self):
        self.wait_for(lambda: self.peer_state["status"] == "finished" and not self.game.network.active)
        self.assertEqual(self.peer_state["result"], {"winner": "red", "reason": "leave"})
        self.assertEqual(self.peer_state["ply"], 1)
        history = next(self.folder.glob("*/*.jsonl")).read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in history]
        self.assertFalse(any(record["status"] == "interrupted" for record in records))
        self.assertEqual(sum(record["status"] == "finished" for record in records), 1)
        self.assertEqual(records[-1]["program_result"], "# 红方获胜（离开房间）")
        self.assertEqual(len(records[-1]["moves"]), 1)

    def test_lan_host_waits_for_result_before_stopping_embedded_server(self):
        self.addCleanup(self.session.shutdown)
        self.session.perform({"action": "host", "name": "房主", "port": 0})
        self.wait_for(lambda: self.session.state is not None)
        self.url = f"ws://127.0.0.1:{self.session.server.port}"
        self.join_guest()
        self.play_one_move()
        self.session.perform({"action": "leave"})
        self.assertTrue(self.session.active)
        self.session.perform({"action": "leave"})
        self.check_host_departure()

    def test_online_leave_records_final_result_on_departing_side(self):
        self.pair()
        self.play_one_move()
        self.session.perform({"action": "leave"})
        self.check_host_departure()

    def test_shutdown_without_more_game_ticks_waits_for_settlement(self):
        self.pair()
        self.play_one_move()
        self.session.shutdown()
        self.check_host_departure()

    def test_unacknowledged_leave_times_out_as_interrupted(self):
        self.pair()
        self.play_one_move()
        with patch("Class.NetworkSession.LEAVE_TIMEOUT", 0.05):
            with patch.object(self.session.client, "send", return_value=True):
                self.session.perform({"action": "leave"})
                self.wait_for(lambda: not self.game.network.active)
        record = json.loads(next(self.folder.glob("*/*.json")).read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "interrupted")
        self.assertIsNone(record["program_result"])
