"""Progress geometry and connection-slot regressions (no Tk required)."""

import unittest

from app.progress import ConnectionSlots, segment_spans


def segment(index, start, end, current, status):
    return {"index": index, "start": start, "end": end,
            "current": current, "status": status}


class ProgressTests(unittest.TestCase):
    def test_absolute_offsets_and_unfilled_segments(self):
        parts = [segment(0, 0, 49, 25, "active"),
                 segment(1, 50, 99, 75, "active"),
                 segment(2, 100, 199, 100, "pending")]
        self.assertEqual(segment_spans(parts, 200, 200),
                         [(0, 25, "active"), (50, 75, "active")])
        self.assertEqual(segment_spans(parts, 0, 200), [])

    def test_fixed_slots_reuse_without_double_counting(self):
        slots = ConnectionSlots(2)
        first = [segment(0, 0, 49, 50, "done"),
                 segment(1, 50, 99, 60, "active")]
        self.assertEqual(slots.update(first), [(10, "active"), (50, "done")])
        split = first + [segment(2, 100, 149, 125, "active")]
        self.assertEqual(slots.update(split), [(10, "active"), (75, "active")])
        self.assertEqual(slots.update(split), [(10, "active"), (75, "active")])
        self.assertEqual(len(slots.slots), 2)

    def test_status_change_refreshes_even_with_same_byte_count(self):
        slots = ConnectionSlots(1)
        self.assertEqual(slots.update([segment(0, 0, 9, 5, "active")]),
                         [(5, "active")])
        self.assertEqual(slots.update([segment(0, 0, 9, 5, "pending")]),
                         [(5, "pending")])
