"""Editing the equalizer presets: list, new, copy, rename, delete and the ten bands.

Changes stay in this window until the user saves; saving restarts iCUE once (see icue.restart_with).
"""

import uuid

import wx

from .i18n import tr
from .icue import BANDS

GAIN_MIN, GAIN_MAX = -12, 12


class PresetsDialog(wx.Dialog):
    def __init__(self, parent, presets, selected_id=None):
        super().__init__(parent, title=tr("presets.title"),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.presets = [dict(p, stages=list(p["stages"])) for p in presets]
        self.changed = False
        panel = self
        sizer = wx.BoxSizer(wx.VERTICAL)

        # labels are created before their controls, so screen readers pair them correctly
        sizer.Add(wx.StaticText(panel, label=tr("presets.list")), 0, wx.LEFT | wx.TOP, 8)
        self.listbox = wx.ListBox(panel, size=(-1, 150))
        self.listbox.SetName(tr("presets.list"))
        self.listbox.Bind(wx.EVT_LISTBOX, lambda e: self.show_selected())
        sizer.Add(self.listbox, 0, wx.EXPAND | wx.ALL, 8)

        buttons = wx.BoxSizer(wx.HORIZONTAL)
        for key, handler in (("presets.new", self.on_new), ("presets.copy", self.on_copy),
                             ("presets.rename", self.on_rename), ("presets.delete", self.on_delete)):
            button = wx.Button(panel, label=tr(key))
            button.Bind(wx.EVT_BUTTON, handler)
            buttons.Add(button, 0, wx.RIGHT, 6)
            setattr(self, key.split(".")[1] + "_button", button)
        sizer.Add(buttons, 0, wx.ALL, 8)

        self.builtin_note = wx.StaticText(panel, label="")
        sizer.Add(self.builtin_note, 0, wx.ALL, 8)
        grid = wx.FlexGridSizer(cols=2, vgap=4, hgap=8)
        self.sliders = []
        for band in BANDS:
            label = tr("presets.band", band=band)
            grid.Add(wx.StaticText(panel, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            slider = wx.Slider(panel, minValue=GAIN_MIN, maxValue=GAIN_MAX, size=(260, -1))
            slider.SetName(label)
            slider.SetPageSize(3)
            slider.Bind(wx.EVT_SLIDER, self.on_band)
            grid.Add(slider, 1, wx.EXPAND)
            self.sliders.append(slider)
        sizer.Add(grid, 0, wx.EXPAND | wx.ALL, 8)

        bottom = wx.BoxSizer(wx.HORIZONTAL)
        save = wx.Button(panel, wx.ID_OK, label=tr("presets.save"))
        cancel = wx.Button(panel, wx.ID_CANCEL, label=tr("presets.close"))
        bottom.Add(save, 0, wx.RIGHT, 6)
        bottom.Add(cancel, 0)
        sizer.Add(bottom, 0, wx.ALL, 8)
        self.Bind(wx.EVT_BUTTON, self.on_cancel, id=wx.ID_CANCEL)
        self.SetSizerAndFit(sizer)

        self.fill_list(selected_id)
        self.listbox.SetFocus()

    # --- list ---------------------------------------------------------------------------------
    def fill_list(self, selected_id=None):
        self.listbox.Set([self.display_name(p) for p in self.presets])
        ids = [p["id"] for p in self.presets]
        index = ids.index(selected_id) if selected_id in ids else 0
        if self.presets:
            self.listbox.SetSelection(index)
        self.show_selected()

    @staticmethod
    def display_name(preset):
        return tr("presets.builtin_name", name=preset["name"]) if preset["builtin"] else preset["name"]

    def selected(self):
        index = self.listbox.GetSelection()
        return self.presets[index] if 0 <= index < len(self.presets) else None

    def show_selected(self):
        preset = self.selected()
        editable = preset is not None and not preset["builtin"]
        for slider, gain in zip(self.sliders, preset["stages"] if preset else [0] * 10):
            slider.SetValue(int(round(gain)))
            slider.Enable(editable)
        self.rename_button.Enable(editable)
        self.delete_button.Enable(editable)
        self.builtin_note.SetLabel(tr("presets.builtin_note") if preset and preset["builtin"] else "")
        self.Layout()

    # --- actions -----------------------------------------------------------------------------
    def ask_name(self, title_key, value=""):
        while True:
            with wx.TextEntryDialog(self, tr("presets.name_prompt"), tr(title_key), value) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return None
                name = dlg.GetValue().strip()
            if not name:
                continue
            exclude = self.selected() if title_key == "presets.rename" else None
            if any(p is not exclude and p["name"].lower() == name.lower() for p in self.presets):
                wx.MessageBox(tr("presets.name_taken"), tr("presets.title"), wx.ICON_WARNING, self)
                value = name
                continue
            return name

    def add(self, name, stages):
        preset = {"id": "{" + str(uuid.uuid4()) + "}", "name": name, "stages": stages, "builtin": False}
        self.presets.append(preset)
        self.changed = True
        self.fill_list(preset["id"])
        self.listbox.SetFocus()

    def on_new(self, _event):
        name = self.ask_name("presets.new")
        if name:
            self.add(name, [0.0] * 10)

    def on_copy(self, _event):
        source = self.selected()
        if not source:
            return
        name = self.ask_name("presets.copy", tr("presets.copy_name", name=source["name"]))
        if name:
            self.add(name, list(source["stages"]))

    def on_rename(self, _event):
        preset = self.selected()
        if not preset or preset["builtin"]:
            return
        name = self.ask_name("presets.rename", preset["name"])
        if name and name != preset["name"]:
            preset["name"] = name
            self.changed = True
            self.fill_list(preset["id"])
            self.listbox.SetFocus()

    def on_delete(self, _event):
        preset = self.selected()
        if not preset or preset["builtin"]:
            return
        if wx.MessageBox(tr("presets.delete_ask", name=preset["name"]), tr("presets.title"),
                         wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION, self) != wx.YES:
            return
        index = self.presets.index(preset)
        self.presets.remove(preset)
        self.changed = True
        neighbour = self.presets[min(index, len(self.presets) - 1)]["id"] if self.presets else None
        self.fill_list(neighbour)
        self.listbox.SetFocus()

    def on_band(self, event):
        preset = self.selected()
        if not preset or preset["builtin"]:
            return
        index = self.sliders.index(event.GetEventObject())
        preset["stages"][index] = float(self.sliders[index].GetValue())
        self.changed = True

    def on_cancel(self, _event):
        if self.changed and wx.MessageBox(tr("presets.discard_ask"), tr("presets.title"),
                                          wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION, self) != wx.YES:
            return
        self.EndModal(wx.ID_CANCEL)

    def result(self):
        """(presets to save, id of the preset to make active)."""
        preset = self.selected()
        return self.presets, preset["id"] if preset else None
