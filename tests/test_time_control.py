import unittest

from engine import Color, TotalClock


class ClockBudgetTests(unittest.TestCase):
    def test_default_reserve_tracks_live_balance(self):
        for minutes in (1, 5, 15):
            clock = TotalClock(initial_ms=minutes * 60_000)
            for turns in (88, 20):
                budget = clock.allocate_turn_ms(
                    Color.BLACK, expected_remaining_turns=turns, max_turn_ms=5_000)
                self.assertEqual(budget, min(5000, int((clock.initial_ms - 25) * .9 / turns)))

    def test_explicit_reserve_and_near_timeout(self):
        now = [0.]
        clock = TotalClock(initial_ms=60_000, now=lambda: now[0])
        clock.start_turn(Color.BLACK)
        self.assertEqual(clock.allocate_turn_ms(
            Color.BLACK, expected_remaining_turns=20, reserve_ms=90_000), 50)
        now[0] = 59.96
        budget = clock.allocate_turn_ms(Color.BLACK, expected_remaining_turns=20)
        self.assertTrue(0 < budget <= clock.remaining_ms(Color.BLACK) - clock.safety_ms)
        now[0] = 59.99
        self.assertEqual(clock.allocate_turn_ms(Color.BLACK, expected_remaining_turns=20), 0)
