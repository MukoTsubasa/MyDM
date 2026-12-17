"""Pure progress-view calculations, independent of Tk widgets."""


def segment_spans(segments: list[dict], total: int, width: int) -> list[tuple[int, int, str]]:
    """Return filled absolute-offset spans for a bar of *width* pixels."""
    if total <= 0 or width <= 0:
        return []
    spans = []
    for segment in sorted(segments, key=lambda item: item["start"]):
        start = max(0, min(total, segment["start"]))
        current = max(start, min(total, segment["current"]))
        if current > start:
            x0 = round(start * width / total)
            x1 = round(current * width / total)
            if x1 > x0:
                spans.append((x0, x1, segment["status"]))
    return spans


class ConnectionSlots:
    """A stable, bounded set of rows; completed pieces yield their slot."""

    def __init__(self, count: int):
        self.count = max(1, count)
        self.slots = [{"index": None, "carried": 0, "bytes": 0, "status": "idle"}
                      for _ in range(self.count)]
        self.assigned: dict[int, int] = {}
        self.consumed: set[int] = set()

    def update(self, segments: list[dict]) -> list[tuple[int, str]]:
        by_index = {s["index"]: s for s in segments}
        for index, slot_id in list(self.assigned.items()):
            if index not in by_index:
                self.slots[slot_id]["carried"] += self.slots[slot_id]["bytes"]
                self.slots[slot_id].update(index=None, bytes=0, status="idle")
                del self.assigned[index]
        priority = {"active": 0, "done": 1, "error": 2, "pending": 3}
        for segment in sorted(segments, key=lambda s: priority.get(s["status"], 4)):
            index = segment["index"]
            if index in self.assigned:
                slot = self.slots[self.assigned[index]]
                slot["bytes"] = max(0, segment["current"] - segment["start"])
                slot["status"] = segment["status"]
                continue
            if index in self.consumed:
                continue
            free = next((i for i, slot in enumerate(self.slots)
                         if slot["index"] is None), None)
            if free is None:
                free = next((i for i, slot in enumerate(self.slots)
                             if slot["status"] not in ("active", "pending")), None)
            if free is None:
                continue
            slot = self.slots[free]
            if slot["index"] is not None:
                slot["carried"] += slot["bytes"]
                del self.assigned[slot["index"]]
            slot.update(index=index, bytes=max(0, segment["current"] - segment["start"]),
                        status=segment["status"])
            self.assigned[index] = free
            self.consumed.add(index)
        return [(s["carried"] + s["bytes"], s["status"]) for s in self.slots]
