"""不调用桥接进程、系统时钟、网络或设备。"""
import unittest
from itertools import permutations

from .replay import (
    BURST, MIXED, POLICIES, REFRESH, RTT, SPACED, answer, baseline, ready, simulate,
)
from .scheduler import (
    ACK, BATTERY, EQ, EQ_RX, EQ_TX, FW, GAP_MS, MODE, MODEL, OP_MS, POLL,
    Intent, Scheduler,
)


def drain(s, device):
    requests = []
    while s.wake_at is not None:
        req = s.tick(s.wake_at)
        if req:
            requests.append(req)
            answer(s, device, req, s.now + 56)
    return requests


class ProtocolTests(unittest.TestCase):
    def test_battery_report_00_needs_current_session_and_separate_ack(self):
        s,values=ready()
        s.submit(s.now,"poll")
        for _ in range(2):
            req=s.tick(s.wake_at)
            answer(s,values,req,s.now+40)
        q=s.tick(s.wake_at)
        self.assertEqual(q.body,b"\xfa\x0c")
        self.assertNotEqual(q.seq,0)
        s.att(s.now,q.session,q.seq,True)
        s.notify(s.now,q.session-1,0,b"\x0c\x1e\x00\x00")
        s.notify(s.now,q.session,0,b"\xfe")
        s.notify(s.now,q.session,0,values[BATTERY])
        self.assertIs(s.request,q)
        s.notify(s.now,q.session,q.seq,ACK)
        self.assertIsNone(s.request)
        self.assertTrue(s.online)

    def test_only_whitelisted_inputs_and_fresh_complete_state(self):
        s = Scheduler()
        self.assertEqual(s.submit(0, "eq", 1), "unavailable")
        s.start(0)
        self.assertIsNone(s.tick(449))
        self.assertEqual(s.submit(449, "mode", 1, 2), "unavailable")
        requests = drain(s, baseline())
        self.assertEqual([r.body.hex() for r in requests],
                         ["fa09", "fa02", "fa0c", "fa0d", "fa27", "fa0e", "fa3e", "fa4d"])
        self.assertEqual(s.state, baseline())
        for args in (("mode", 1, 3), ("mode", 2, 0), ("mode", 0), ("mode", 1),
                     ("eq", 0), ("eq", 5), ("eq", True), ("eq", 1.0), ("read", 0),
                     ("game", 1), ("hd", 0), ("dual", 1), ("raw", b"\x09")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                s.submit(s.now, *args)
        self.assertIsNone(s.tick(s.now))

    def test_identity_and_invalid_states_stop_before_write(self):
        for code, data in ((FW, bytes.fromhex("0D 01 00 0A")), (MODEL, b"\x27SIMGOT EH501"),
                           (BATTERY, bytes([12, 101, 0, 0])), (MODE, b"\x09\x01\x03"),
                           (0x0E, b"\x0e\x02"), (EQ, EQ_TX[3])):
            with self.subTest(code=code):
                s = Scheduler()
                s.start(0)
                trace = drain(s, {**baseline(), code: data})
                self.assertTrue(all(req.query for req in trace))
                self.assertFalse(s.online)
                self.assertIsNone(s.state)

    def test_every_query_requires_all_three_events_in_any_order(self):
        for order in permutations(("att", "ack", "data")):
            s = Scheduler()
            g = s.start(0)
            r = s.tick(450)
            s.notify(451, g, r.seq, baseline()[BATTERY])  # 周期通知序号也可能为 00
            s.notify(452, g, r.seq, b"\x09\x02")  # 长度不符
            s.notify(453, g, r.seq + 1, ACK)
            for i, event in enumerate(order):
                t = 455 + i
                if event == "att":
                    s.att(t, g, r.seq, True)
                else:
                    s.notify(t, g, r.seq, ACK if event == "ack" else baseline()[MODE])
                self.assertIsNone(s.tick(t))
                self.assertEqual(s.request is None, i == 2, order)
            self.assertIsNone(s.tick(t + GAP_MS - 1))
            self.assertEqual(s.tick(t + GAP_MS).seq, r.seq + 1)

    def test_write_ack_cannot_complete_readback_or_other_command(self):
        s, device = ready()
        s.submit(s.now, "eq", 4)
        w = s.tick(s.now)
        self.assertEqual(w.body, bytes.fromhex("02 04 01 04 04 FD 02 01 04 00 FE 01"))
        s.submit(s.now, "mode", 1, 2)
        s.notify(s.now, w.session, w.seq, ACK)
        s.notify(s.now, w.session, w.seq, EQ_RX[4])
        self.assertIs(s.request, w)
        s.att(s.now, w.session, w.seq, True)
        q = s.tick(s.wake_at)
        self.assertEqual((q.body, q.seq), (b"\xfa\x02", w.seq + 1))
        s.att(s.now, q.session, q.seq, True)
        s.notify(s.now, w.session, w.seq, ACK)
        s.notify(s.now, q.session, q.seq, EQ_RX[4])
        self.assertIs(s.request, q)
        self.assertEqual(s.state, device)
        s.notify(q.deadline - 1, q.session, q.seq, ACK)
        self.assertIsNone(s.tick(s.now + 99))
        self.assertEqual(s.tick(s.now + 1).body, b"\x09\x01\x02")
        self.assertEqual(s.state[EQ], bytes.fromhex("02 04 02 01 01 00 F7 F7 F7 F7 F7 F7"))

    def test_wrong_preset_parameter_or_mode_level_discards_all(self):
        for args, wrong in ((("eq", 4), EQ_TX[4]), (("eq", 4), EQ_RX[3]),
                            (("mode", 1, 2), b"\x09\x01\x01")):
            s, device = ready()
            s.submit(s.now, *args)
            write = s.tick(s.now)
            answer(s, device, write, s.now + 50)
            s.submit(s.now, "eq", 1)
            q = s.tick(s.wake_at)
            s.notify(s.now, q.session, q.seq, wrong)
            self.assertFalse(s.online)
            self.assertIsNone(s.state)
            self.assertEqual(s.pending, ())
            self.assertEqual(s.uncertain, Intent(*args))

    def test_same_target_still_requires_query(self):
        for args, query in ((("eq", 3), "fa02"), (("mode", 2), "fa09")):
            run = simulate([(0, *args)])
            self.assertEqual([r.body.hex() for _, r in run.trace], [query])


class SchedulingTests(unittest.TestCase):
    def test_busy_drops_latest_fifo_and_latest_both_confirm(self):
        busy, fifo, latest = [simulate(BURST, p) for p in POLICIES]
        self.assertEqual((busy.admissions["busy"], busy.final), (4, (2, 0, 1)))
        self.assertEqual(fifo.final, latest.final)
        self.assertEqual(latest.final, (2, 0, 4))
        self.assertEqual((fifo.writes, latest.writes), (5, 2))
        self.assertEqual((fifo.tail_ms, latest.tail_ms), (1400, 464))
        self.assertEqual([r.body for _, r in latest.trace],
                         [EQ_TX[1], b"\xfa\x02", EQ_TX[4], b"\xfa\x02"])

    def test_steady_and_interleaved_no_starvation(self):
        for policy in POLICIES:
            run = simulate(SPACED, policy)
            self.assertEqual((run.writes, len(run.trace), run.final), (10, 20, (2, 0, 3)))
        run = simulate(MIXED)
        self.assertEqual((run.writes, run.final), (3, (1, 0, 4)))
        self.assertEqual([r.body[0] for _, r in run.trace if not r.query], [MODE, EQ, MODE])

    def test_return_to_inflight_cancels_queued_other_target(self):
        run = simulate([(0, "eq", 1), (50, "eq", 2), (220, "eq", 1)])
        self.assertEqual((run.writes, run.final), (1, (2, 0, 1)))
        self.assertEqual(len(run.trace), 2)

    def test_normal_and_transparency_keep_last_confirmed_level(self):
        for mode in (2, 3):
            run = simulate([(0, "mode", 1, 2), (15, "mode", 1, 1), (30, "mode", mode)])
            self.assertEqual(run.trace[2][1].body, bytes((MODE, mode, 2)))
            self.assertEqual(run.final, (mode, 2, 3))

    def test_refresh_join_and_upgrade_keep_stronger_read(self):
        run = simulate(REFRESH)
        self.assertEqual((run.writes, len(run.trace)), (0, len(POLL) + 8))
        events = [(0, "eq", 1), (40, "poll"), (50, "read"), (55, "poll")]
        run = simulate(events)
        self.assertEqual(len(run.trace), 2 + 8)
        self.assertEqual(run.trace[1][1].body, b"\xfa\x02")
        self.assertEqual(len(simulate([(0, "read"), (10, "poll"), (20, "read")]).trace), 8)

    def test_observed_delays_and_every_write_followed_by_new_query(self):
        for i in range(len(RTT) - 9):
            run = simulate(BURST, "latest", RTT[i:i+10])
            self.assertEqual(run.final, (2, 0, 4))
            for j, (t, req) in enumerate(run.trace):
                if not req.query:
                    t2, next_req = run.trace[j + 1]
                    self.assertGreaterEqual(t2 - t, RTT[i + j] + GAP_MS)
                    self.assertEqual(next_req.body, bytes((0xFA, req.body[0])))
                    self.assertEqual(next_req.seq, req.seq + 1)


class FailureTests(unittest.TestCase):
    def test_timeout_att_failure_and_disconnect_no_replay(self):
        for cause in ("timeout", "att", "disconnect", "readback timeout"):
            with self.subTest(cause=cause):
                s, device = ready()
                s.submit(s.now, "eq", 4)
                r = s.tick(s.now)
                s.submit(s.now, "mode", 1, 1)
                if cause == "timeout":
                    s.notify(r.deadline, r.session, r.seq, ACK)
                elif cause == "att":
                    s.att(s.now, r.session, r.seq, False)
                elif cause == "disconnect":
                    s.disconnect(s.now, r.session)
                else:
                    answer(s, device, r, s.now + 60)
                    q = s.tick(s.wake_at)
                    s.notify(q.deadline - 1, q.session, q.seq, ACK)
                    s.tick(q.deadline)
                self.assertIsNone(s.state)
                self.assertIsNone(s.wake_at)
                self.assertEqual(s.uncertain, Intent("eq", 4))
                self.assertEqual(s.submit(s.now, "eq", 2), "unavailable")
                s.start(s.now)
                trace = drain(s, device)
                self.assertEqual(len(trace), 8)
                self.assertTrue(all(x.query for x in trace))
                self.assertEqual(s.state, device)
                self.assertIsNone(s.uncertain)
                self.assertIsNone(s.tick(s.now + 20000))

    def test_previous_session_same_serial_is_ignored(self):
        s = Scheduler()
        old = s.start(0)
        first = s.tick(450)
        s.disconnect(451, old)
        new = s.start(452)
        r = s.tick(s.wake_at)
        self.assertEqual(first.seq, r.seq)
        s.disconnect(s.now, old)
        answer(s, baseline(), first, s.now + 30)
        s.notify(s.now, new, r.seq, ACK)
        self.assertIs(s.request, r)
        s.tick(r.deadline)
        self.assertEqual(s.reason, "exchange timeout")

    def test_conflicting_or_partial_refresh_never_published(self):
        s, device = ready()
        previous = s.state
        s.submit(s.now, "poll")
        r = s.tick(s.now)
        device[MODE] = b"\x09\x01\x02"
        answer(s, device, r, s.now + 30)
        r = s.tick(s.wake_at)
        self.assertIs(s.state, previous)
        s.notify(s.now, r.session, r.seq, EQ_RX[1])
        s.notify(s.now, r.session, r.seq, EQ_RX[2])
        self.assertFalse(s.online)
        self.assertIsNone(s.state)

    def test_expired_queue_and_operation_do_not_dispatch(self):
        s, _ = ready()
        s.submit(s.now, "eq", 1)
        self.assertIsNone(s.tick(s.now + OP_MS))
        self.assertEqual(s.reason, "queue timeout")
        s, device = ready()
        s.submit(s.now, "read")
        req = s.tick(s.now)
        answer(s, device, req, s.now + 10)
        self.assertIsNone(s.tick(s.now + OP_MS))
        self.assertEqual(s.reason, "operation timeout")

    def test_no_sequence_wrap_or_write_without_readback_slot(self):
        s, device = ready()
        # 8 + 30*8 + 2*3 + 1 = 255，只剩一个序号。
        for args in [("read",)] * 30 + [("poll",)] * 2 + [("eq", 3)]:
            s.submit(s.now, *args)
            trace = drain(s, device)
        self.assertEqual(trace[-1].seq, 254)
        s.submit(s.now, "eq", 4)
        self.assertIsNone(s.tick(s.now))
        self.assertEqual(s.reason, "sequence exhausted")
        self.assertIsNone(s.uncertain)


if __name__ == "__main__":
    unittest.main()
