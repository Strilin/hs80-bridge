"""The notification area icon, the hot key that brings the window back, and the signal a
second start sends to the running program."""

import threading

import win32event
import wx
import wx.adv

from .i18n import tr

SHOW_EVENT = "Local\\HS80Bridge-show"
HOTKEY_ID = 0x4853  # "HS"


def make_icon() -> wx.Icon:
    """A simple drawn headset symbol (no image files to ship)."""
    bmp = wx.Bitmap(32, 32)
    dc = wx.MemoryDC(bmp)
    dc.SetBackground(wx.Brush(wx.Colour(30, 30, 30)))
    dc.Clear()
    dc.SetPen(wx.Pen(wx.Colour(250, 200, 0), 4))
    dc.SetBrush(wx.TRANSPARENT_BRUSH)
    dc.DrawArc(26, 18, 6, 18, 16, 18)
    dc.SetBrush(wx.Brush(wx.Colour(250, 200, 0)))
    dc.DrawRoundedRectangle(3, 16, 8, 12, 2)
    dc.DrawRoundedRectangle(21, 16, 8, 12, 2)
    dc.SelectObject(wx.NullBitmap)
    icon = wx.Icon()
    icon.CopyFromBitmap(bmp)
    return icon


class Tray(wx.adv.TaskBarIcon):
    def __init__(self, frame):
        super().__init__()
        self.frame = frame
        icon = make_icon()
        frame.SetIcon(icon)
        self.SetIcon(icon, tr("app_title"))
        # mouse, and Enter / Space on the icon from the keyboard (Win+B, arrows)
        self.Bind(wx.adv.EVT_TASKBAR_LEFT_DCLICK, lambda e: frame.show_window())
        self.Bind(wx.adv.EVT_TASKBAR_LEFT_UP, lambda e: frame.show_window())
        # Ctrl+Alt+Shift+H anywhere brings the window up
        if frame.RegisterHotKey(HOTKEY_ID, wx.MOD_CONTROL | wx.MOD_ALT | wx.MOD_SHIFT, ord("H")):
            frame.Bind(wx.EVT_HOTKEY, lambda e: frame.show_window(), id=HOTKEY_ID)
        self._listen_for_second_start()

    def CreatePopupMenu(self):
        menu = wx.Menu()
        for key, action in (("tray.open", self.frame.show_window),
                            ("menu.speak_status", self.frame.speak_status),
                            ("menu.exit", self.frame.quit)):
            item = menu.Append(wx.ID_ANY, tr(key).split("\t")[0])
            self.Bind(wx.EVT_MENU, lambda e, a=action: a(), item)
        return menu

    def _listen_for_second_start(self):
        event = win32event.CreateEvent(None, False, False, SHOW_EVENT)

        def wait():
            while True:
                if win32event.WaitForSingleObject(event, win32event.INFINITE) == win32event.WAIT_OBJECT_0:
                    wx.CallAfter(self.frame.show_window)

        threading.Thread(target=wait, daemon=True).start()


def signal_running_instance() -> None:
    try:
        event = win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, SHOW_EVENT)
        win32event.SetEvent(event)
    except Exception:
        pass
