"""Films the tool that was found being used: the sample input is typed and the result is shown."""

from __future__ import annotations

import math
from typing import Any

from reels_bot.interfaces import ToolNotShown, ToolTrial
from reels_bot.record.actions import MOVE_S, PLACE_JS, Operator
from reels_bot.record.camera import FPS, HOLD_TICKS, SCROLL_MAX_S
from reels_bot.record.fields import (
    BUTTON_MARK,
    FIND_BUTTON_JS,
    FIND_FIELDS_JS,
    RESULT_MARK,
    leave_field,
    read_results,
    remember,
)

TYPE, RESULT = "type", "result"
ARRIVE_S = 0.4
MAIN_RESULT_S, RESULT_S = 2.0, 1.2
NEXT_RESULT_S = RESULT_S + MOVE_S + SCROLL_MAX_S  # needed to go on to another result
TYPE_S = 1.2  # long texts are typed several letters at a time to fit
FIELD_AT = 0.2  # how far down the screen the input and the result are put
VISIBLE = (0.08, 0.45)  # below this, captions cover the page


class ToolUser(Operator):
    def use(self, trial: ToolTrial, end: float) -> None:
        """Use the tool until `end`, or raise when it does not do what it did when it was tried."""
        remember(self.page)
        if not self.page.evaluate(FIND_FIELDS_JS, [trial.value, trial.label]):
            raise ToolNotShown(f"no input called {trial.label!r}")
        self._go_to(0)
        self.camera.hold(ARRIVE_S)
        self._click(0)
        self.page.keyboard.press("Control+A")
        started = self.camera.now
        self._type(trial.value)
        self._log(TYPE, started)
        leave_field(self.page)
        if trial.button:
            self._press(trial.button)
        self._whole_page()
        results = read_results(self.page, trial.value)  # not filmed; viewers need not wait for it
        if results != trial.results:
            raise ToolNotShown(f"expected {trial.results}, got {results}")
        self._show_results(len(results), end)
        self._whole_page()
        self.camera.hold(self._left(end))

    def _press(self, button: str) -> None:
        if self.page.evaluate(FIND_BUTTON_JS, [0, BUTTON_MARK]) != button:
            raise ToolNotShown(f"no button called {button!r}")
        self._go_to(BUTTON_MARK)
        self._click(BUTTON_MARK)

    def _show_results(self, count: int, end: float) -> None:
        """Point at each result, the most important one first and longest."""
        for n in range(count):
            shown_for = MAIN_RESULT_S if n == 0 else RESULT_S
            if n and self._left(end) < NEXT_RESULT_S:
                break
            self._show_result(RESULT_MARK + n, shown_for, end, last=n + 1 == count)

    def _show_result(self, mark: int, seconds: float, end: float, last: bool) -> None:
        self._go_to(mark)
        place = self.page.evaluate(PLACE_JS, mark)
        if not place:
            if mark == RESULT_MARK:
                raise ToolNotShown("the result is out of sight")
            return
        self._whole_page()
        self._close_up(place)
        self._move_to(place["x"], place["y"])
        started = self.camera.now
        self.page.evaluate(self.outline_js, mark)
        left = self._left(end)
        self.camera.hold(left if last or left - seconds < NEXT_RESULT_S else seconds)
        self._log(RESULT, started)

    def _go_to(self, mark: int) -> None:
        place = self.page.evaluate(PLACE_JS, mark)
        if place and not VISIBLE[0] < place["y"] / self._height < VISIBLE[1]:
            self.camera.scroll_to(max(0.0, place["top"] - self._height * FIELD_AT))

    def _click(self, mark: int) -> None:
        place: dict[str, Any] | None = self.page.evaluate(PLACE_JS, mark)
        if not place or not place["free"]:
            raise ToolNotShown("the tool's control is covered")
        self._close_up(place)
        self._move_to(place["x"], place["y"])
        if not self._still_there(mark, place):
            raise ToolNotShown("the tool's control moved away")
        self._tap(mark, place["x"], place["y"])

    def _type(self, text: str) -> None:
        shots = max(1, round(TYPE_S * FPS / HOLD_TICKS))
        size = max(1, math.ceil(len(text) / shots))
        ticks = max(HOLD_TICKS, round(TYPE_S * FPS / max(1, math.ceil(len(text) / size)) / 2))
        for at in range(0, len(text), size):
            self.page.keyboard.insert_text(text[at : at + size])
            self.camera.shoot(ticks)
