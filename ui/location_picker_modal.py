from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets._option_list import Option

from ui.editor_bridge import Location


class LocationPickerModal(ModalScreen):
    """Pick one failure location; dismisses with the Location or None."""

    BINDINGS = [Binding("escape", "dismiss_modal", "Cancel")]

    def __init__(self, locations: list[Location], **kwargs):
        super().__init__(**kwargs)
        self.locations = locations

    def compose(self) -> ComposeResult:
        options = [
            Option(escape(f"{loc.short}  {loc.label}".strip()), id=str(i))
            for i, loc in enumerate(self.locations)
        ]
        yield Vertical(
            Static("Open location", classes="modal-title"),
            OptionList(*options, id="location-list"),
            Static("[dim]Enter open · Esc cancel[/dim]", classes="modal-message"),
            classes="location-picker-modal",
        )

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.locations[int(event.option.id)])

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)
