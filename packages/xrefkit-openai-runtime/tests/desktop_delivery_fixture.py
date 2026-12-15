"""Durable fake host acceptance recorder for offline Desktop result handoff tests."""

import json
import os
from pathlib import Path
import sys

from xrefkit_openai_runtime.desktop_dispatch import DesktopDispatch, ProviderReceipt
from xrefkit_openai_runtime.desktop_handoff import handoff_result


class DeliveryRecorder:
    def __init__(self, directory):
        self.path = directory / "offers.jsonl"

    def accept(self, thread, turn, result):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps([thread, turn, result]) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return True

    @property
    def offers(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()] if self.path.exists() else []


if __name__ == "__main__":
    journal, execution, stage = sys.argv[1:]
    recorder = DeliveryRecorder(Path(journal).parent)

    if stage == "after_save":
        def no_io(*_):
            raise AssertionError("Unexpected provider submission")

        DesktopDispatch(no_io, no_io).record_retrieved_receipt(
            Path(journal), execution, ProviderReceipt("resp_original", "completed", 3, "saved"),
        )
        os._exit(73)

    def interrupt(thread, turn, result):
        if stage == "after_acceptance":
            recorder.accept(thread, turn, result)
        os._exit(73)

    handoff_result(Path(journal), execution, "chat", "turn", lambda: True, interrupt)
