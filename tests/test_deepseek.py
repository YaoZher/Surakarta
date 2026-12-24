"""Exercise the API boundary entirely offline, including in-flight reservations."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Event
import unittest
from unittest.mock import Mock, patch

from engine import BoardState, Color
from engine.deepseek import DeepSeekError, DeepSeekPlayer, PRICES, position
from engine.zobrist import hash_board
from tools.match_openings import notation


KEY = "not-a-real-credential"
BOARD = BoardState.initial()


def answer(content='{"move":1}', *, finish="stop"):
    return {"usage": {"prompt_tokens": 101, "completion_tokens": 9},
            "choices": [{"finish_reason": finish, "message": {"content": content}}]}


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        https = patch("engine.deepseek.http.client.HTTPSConnection")
        self.https = https.start()
        self.addCleanup(https.stop)

    def reject(self, code, function, *args, **kwargs):
        with self.assertRaises(DeepSeekError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(KEY, str(caught.exception))

    def test_no_credential_or_invalid_configuration_never_connects(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            self.reject("auth", DeepSeekPlayer.from_env)
        for key in ("", "abc def", "key\n", "密钥"):
            self.reject("auth", DeepSeekPlayer, key)
        for cap in (0, -1, "nan", "inf", 10001, "not-a-number"):
            self.reject("config", DeepSeekPlayer, KEY, budget_cny=cap)
        self.reject("config", DeepSeekPlayer, KEY, model="unknown")
        self.reject("config", DeepSeekPlayer, KEY, timeout=0)
        self.https.assert_not_called()

    def test_numbered_legal_choices_and_repetitions_without_private_history(self):
        board = BoardState.from_rows(["......", "......", "...RRB", "B.....", "......", "B....."],
                                     Color.BLACK)
        child = board.apply(board.legal_moves()[0])
        encoded, legal = position(board, quiet=9, history=[hash_board(child)] * 2)
        state = json.loads(encoded)
        self.assertEqual(set(state), {"rows", "turn", "steps", "captures", "quiet_plies",
                                      "quiet_limit", "repeats_on_move"})
        self.assertEqual(state["repeats_on_move"], {notation(board.legal_moves()[0]): 3})
        self.assertEqual(set(state["captures"]), {"F3D3", "A4D3"})
        choices = {**state["steps"], **state["captures"]}
        self.assertEqual(set(legal.values()), set(board.legal_moves()))
        self.assertEqual([choices[k] for k in sorted(choices)], list(range(1, len(legal) + 1)))
        for token, number in choices.items():
            self.assertEqual(notation(legal[number]), token)
            self.assertEqual(legal[number].is_capture, token in state["captures"])
        self.assertNotIn(str(hash_board(child)), encoded)

    def test_requests_are_independent_and_key_is_only_in_the_https_header(self):
        conn = self.https.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(answer()).encode()
        player = DeepSeekPlayer(KEY, timeout=12)
        move, stats = player.decide(BOARD)
        self.assertEqual(notation(move), "A2A3")
        child = BOARD.apply(move)
        player.choose(child, quiet=1, history=[hash_board(BOARD)])
        self.assertEqual(self.https.call_count, 2)
        self.https.assert_called_with("api.deepseek.com", timeout=12)
        self.assertEqual(conn.close.call_count, 2)
        for request, expected in zip(conn.request.call_args_list, [BOARD, child]):
            method, path, body = request.args
            self.assertEqual((method, path), ("POST", "/chat/completions"))
            self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer " + KEY)
            self.assertNotIn(KEY.encode(), body)
            payload = json.loads(body)
            messages = payload["messages"]
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertEqual(json.loads(messages[1]["content"])["rows"], expected.to_rows())
            self.assertEqual(payload["thinking"]["type"], "disabled")
            self.assertEqual(payload["response_format"]["type"], "json_object")
        self.assertNotIn(KEY, repr((player, player.usage(), stats)))
        inp, out = PRICES[player.model]
        self.assertAlmostEqual(player.spent_cny, 2 * (101 * inp + 9 * out) / 1_000_000)
        self.assertEqual(player.usage()["requests"], 2)

    def test_terminal_positions_and_precancelled_turns_do_not_spend(self):
        send = Mock(return_value=answer())
        player = DeepSeekPlayer(KEY, transport=send)
        cancel = Event()
        cancel.set()
        self.reject("cancelled", player.choose, BOARD, cancel=cancel)
        self.reject("invalid_move", player.choose, BOARD, quiet=80)
        self.reject("invalid_move", player.choose, BOARD, history=[hash_board(BOARD)] * 2)
        self.assertEqual(player.spent_cny, 0)
        send.assert_not_called()
        player.choose(BOARD, quiet=80, quiet_limit=0)
        state = json.loads(json.loads(send.call_args.args[1])["messages"][1]["content"])
        self.assertEqual(state["quiet_limit"], 0)

    def test_rejects_illegal_ids_non_json_and_ambiguous_or_truncated_output(self):
        send = Mock()
        player = DeepSeekPlayer(KEY, transport=send)
        for token in (0, 17, -1, 1.0, True, "1", "A2A3", None, []):
            with self.subTest(token=token):
                send.return_value = answer(json.dumps({"move": token}))
                self.reject("invalid_move", player.choose, BOARD)
        for response in (None, {}, answer("bad json"), answer("[]"), answer("{}"), answer('{"move":{}}'),
                         answer('{"move":1,"extra":3}'), answer('{"move":1,"move":2}'),
                         answer(finish="length"), {"usage": answer()["usage"], "choices": []}):
            with self.subTest(response=response):
                send.return_value = response
                self.reject("invalid_response", player.choose, BOARD)

    def test_http_failures_do_not_forward_server_body_or_retry(self):
        conn = self.https.return_value
        response = conn.getresponse.return_value
        response.read.return_value = KEY.encode()
        player = DeepSeekPlayer(KEY)
        for status, code in ((302, "network"), (400, "config"), (401, "auth"), (402, "budget"),
                             (403, "auth"), (429, "rate_limit"), (503, "network")):
            response.status = status
            self.reject(code, player.choose, BOARD)
        response.read.assert_not_called()
        response.status = 200
        self.reject("invalid_response", player.choose, BOARD)
        conn.request.side_effect = TimeoutError(KEY)
        self.reject("network", player.choose, BOARD)
        self.assertEqual(conn.request.call_count, 9)
        self.assertEqual(conn.close.call_count, 9)

    def test_unknown_cost_reserves_full_amount_and_prevents_overspending(self):
        send = Mock(side_effect=DeepSeekError("network"))
        probe = DeepSeekPlayer(KEY, transport=send)
        self.reject("network", probe.choose, BOARD)
        cap = probe.spent_cny
        self.assertGreater(cap, 0)
        for bad in ({}, {"prompt_tokens": 0, "completion_tokens": 1},
                    {"prompt_tokens": True, "completion_tokens": 1},
                    {"prompt_tokens": 1, "completion_tokens": -1}):
            with self.subTest(usage=bad):
                send = Mock(return_value={**answer(), "usage": bad})
                player = DeepSeekPlayer(KEY, budget_cny=cap, transport=send)
                self.reject("invalid_response", player.choose, BOARD)
                self.assertEqual(player.spent_cny, cap)
                self.reject("budget", player.choose, BOARD)
                send.assert_called_once()

    def test_concurrent_calls_share_a_reservation_and_cancelled_response_is_charged(self):
        entered, release, cancel = Event(), Event(), Event()

        def blocked(*args):
            entered.set()
            release.wait(timeout=3)
            return answer()

        probe = DeepSeekPlayer(KEY, transport=Mock(side_effect=DeepSeekError("network")))
        self.reject("network", probe.choose, BOARD)
        send = Mock(side_effect=blocked)
        player = DeepSeekPlayer(KEY, budget_cny=probe.spent_cny, transport=send)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(player.choose, BOARD, cancel=cancel)
            try:
                self.assertTrue(entered.wait(timeout=2))
                self.assertEqual(player.spent_cny, player.budget_cny)
                self.reject("budget", player.choose, BOARD)
                cancel.set()
            finally:
                release.set()
            self.reject("cancelled", future.result, timeout=2)
        send.assert_called_once()
        self.assertGreater(player.spent_cny, 0)
        self.assertLess(player.spent_cny, player.budget_cny)
        self.assertEqual(player.usage()["completion_tokens"], 9)
