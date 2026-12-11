"""Parse and serialize the projector's HTML forms the way a browser would.

The firmware has no API of its own: commands are the form posts its web UI
makes. Successful controls follow the HTML rules (disabled controls omitted,
only the clicked submit button, a radio group only when one is checked, a
select with nothing selected submits its first option). Field order is the
document order, which this firmware string-matches.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from html.parser import HTMLParser

_SUBMIT_KINDS = frozenset({"submit", "image"})
_TEXT_KINDS = frozenset({"text", "hidden", "password", "number", ""})
_LABEL_WHITESPACE = re.compile(r"\s+")


def _attrs(raw: list[tuple[str, str | None]]) -> dict[str, str]:
    return {key.lower(): ("" if value is None else value) for key, value in raw}


def _label(text: str) -> str:
    return _LABEL_WHITESPACE.sub(" ", text).strip()


class _Control:
    __slots__ = ("checked", "disabled", "kind", "name", "options", "value")

    def __init__(
        self,
        name: str,
        kind: str,
        value: str = "",
        *,
        checked: bool = False,
        disabled: bool = False,
        options: list[tuple[str, str, bool]] | None = None,
    ) -> None:
        self.name = name
        self.kind = kind
        self.value = value
        self.checked = checked
        self.disabled = disabled
        self.options = options


class _FormParser(HTMLParser):
    """Collect every control in document order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.controls: list[_Control] = []
        self._select_name: str | None = None
        self._select_disabled = False
        self._select_options: list[tuple[str, str, bool]] = []
        self._option: tuple[str | None, bool] | None = None
        self._option_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = _attrs(attrs)
        if tag == "input":
            name = attr.get("name")
            if name:
                self.controls.append(
                    _Control(
                        name,
                        attr.get("type", "text").lower(),
                        attr.get("value", ""),
                        checked="checked" in attr,
                        disabled="disabled" in attr,
                    )
                )
            return
        if tag == "select":
            self._close_select()
            self._select_name = attr.get("name")
            self._select_disabled = "disabled" in attr
            self._select_options = []
            return
        if tag == "option" and self._select_name is not None:
            self._close_option()
            value = attr.get("value")
            self._option = (value, "selected" in attr)
            self._option_text = []
            return
        if tag == "textarea":
            name = attr.get("name")
            if name:
                self.controls.append(
                    _Control(
                        name,
                        "text",
                        "",
                        disabled="disabled" in attr,
                    )
                )

    def handle_endtag(self, tag: str) -> None:
        if tag == "option":
            self._close_option()
        elif tag == "select":
            self._close_select()

    def handle_data(self, data: str) -> None:
        if self._option is not None:
            self._option_text.append(data)

    def close(self) -> None:
        super().close()
        self._close_select()

    def _close_option(self) -> None:
        if self._option is None:
            return
        raw_value, selected = self._option
        text = _label("".join(self._option_text))
        value = text if raw_value is None else raw_value
        self._select_options.append((value, text, selected))
        self._option = None
        self._option_text = []

    def _close_select(self) -> None:
        self._close_option()
        if self._select_name:
            self.controls.append(
                _Control(
                    self._select_name,
                    "select",
                    disabled=self._select_disabled,
                    options=self._select_options,
                )
            )
        self._select_name = None
        self._select_options = []
        self._select_disabled = False


class HtmlForm:
    """One parsed HTML document's controls."""

    def __init__(self, html: str) -> None:
        parser = _FormParser()
        parser.feed(html)
        parser.close()
        self._controls = parser.controls

    def value(self, name: str) -> str | None:
        """Value of the first text, hidden, or password control with this name.

        Returns ``None`` when the control is absent. An empty string is a
        present control with an empty value.
        """
        for control in self._controls:
            if control.name == name and control.kind in _TEXT_KINDS:
                return control.value
        return None

    def checked(self, name: str) -> str | None:
        """Value of the checked radio in this group, or ``None`` if none is."""
        for control in self._controls:
            if control.name == name and control.kind == "radio" and control.checked:
                return control.value
        return None

    def selected(self, name: str) -> str | None:
        """Value of the selected option, or ``None`` if nothing is selected.

        Unlike serialization, this does not substitute the first option. The
        standby page uses an unselected placeholder, and callers need to tell
        that apart from a real choice.
        """
        for control in self._controls:
            if control.name == name and control.kind == "select" and control.options:
                for value, _text, is_selected in control.options:
                    if is_selected:
                        return value
                return None
        return None

    def options(self, name: str) -> list[tuple[str, str]]:
        """``(value, label)`` pairs for a select, in document order."""
        for control in self._controls:
            if control.name == name and control.kind == "select" and control.options:
                return [(value, text) for value, text, _selected in control.options]
        return []

    def serialize(
        self,
        submitter: str,
        overrides: Mapping[str, str] | None = None,
    ) -> list[tuple[str, str]]:
        """Successful controls, in document order, for one clicked button.

        ``overrides`` replaces the value of a text, radio, or select control
        before the HTML rules are applied. A radio override is emitted at the
        position of the radio with that value.
        """
        pending = dict(overrides or {})
        if not any(
            control.name == submitter and control.kind in _SUBMIT_KINDS
            for control in self._controls
        ):
            raise ValueError(f"Unknown submit button: {submitter}")

        radios: dict[str, list[_Control]] = {}
        for control in self._controls:
            if control.kind == "radio" and not control.disabled:
                radios.setdefault(control.name, []).append(control)

        radio_choice: dict[str, str | None] = {}
        for name, group in radios.items():
            if name in pending:
                radio_choice[name] = pending.pop(name)
            else:
                checked = [control.value for control in group if control.checked]
                radio_choice[name] = checked[0] if checked else None

        select_choice: dict[str, str] = {}
        for control in self._controls:
            if control.kind != "select" or control.disabled or not control.options:
                continue
            if control.name in pending:
                select_choice[control.name] = pending.pop(control.name)
            else:
                selected = [
                    value
                    for value, _text, is_selected in control.options
                    if is_selected
                ]
                select_choice[control.name] = (
                    selected[0] if selected else control.options[0][0]
                )

        pairs: list[tuple[str, str]] = []
        radio_done: set[str] = set()
        for control in self._controls:
            if control.disabled:
                continue
            if control.kind in _SUBMIT_KINDS or control.kind in ("button", "reset"):
                if control.name == submitter and control.kind in _SUBMIT_KINDS:
                    pairs.append((control.name, control.value))
                continue
            if control.kind == "radio":
                if control.name in radio_done:
                    continue
                chosen = radio_choice.get(control.name)
                if chosen is None:
                    radio_done.add(control.name)
                    continue
                group = radios[control.name]
                match = next((item for item in group if item.value == chosen), None)
                if control is (match or group[0]):
                    pairs.append((control.name, chosen))
                    radio_done.add(control.name)
                continue
            if control.kind == "select":
                if control.name in select_choice:
                    pairs.append((control.name, select_choice[control.name]))
                continue
            if control.kind in _TEXT_KINDS:
                pairs.append((control.name, pending.get(control.name, control.value)))
                continue
            if control.kind == "checkbox" and control.checked:
                pairs.append((control.name, pending.get(control.name, control.value)))
        return pairs
