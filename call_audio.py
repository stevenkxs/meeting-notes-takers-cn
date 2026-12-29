"""Which devices the recorder listens to, and whether the user is muted in the call app.

DeviceWatch: Windows notifies (no polling) when a device is added, removed or changes state, when a
default device changes, and when an app opens an audio session. `changed` is then set; the recorder
calls refresh() and reads mic() and outputs() again.
MuteWatch: reads the call app's mute button label through UI Automation once a second (Zoom, Slack
and Teams, verified 2026-12-29). Import this module before anything else imports comtypes.
"""
import sys

sys.coinit_flags = 0  # COM multi-threaded: the notification callbacks need it (pycaw docs)

import ctypes
import threading
import time

import comtypes
import comtypes.client
from comtypes import CLSCTX_ALL
from pycaw.callbacks import AudioSessionNotification, MMNotificationClient
from pycaw.constants import CLSID_MMDeviceEnumerator
from pycaw.pycaw import IAudioSessionControl2, IAudioSessionManager2, IMMDeviceEnumerator
from pycaw.utils import AudioUtilities

CALL_APPS = {"zoom.exe": "Zoom", "slack.exe": "Slack", "ms-teams.exe": "Teams", "teams.exe": "Teams"}
BROWSERS = {"firefox.exe": "Firefox", "chrome.exe": "Chrome", "msedge.exe": "Edge"}  # browser calls
MUTE_KEEP = 5  # seconds the last mute state is kept while the label is missing (a Zoom share starting)

_k32 = ctypes.windll.kernel32
_k32.OpenProcess.restype = ctypes.c_void_p


def exe_name(pid):
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(520), ctypes.c_ulong(520)
        ok = _k32.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, buf, ctypes.byref(n))
        return buf.value.rsplit("\\", 1)[-1].lower() if ok else ""
    finally:
        _k32.CloseHandle(ctypes.c_void_p(h))


class _Devices(MMNotificationClient):
    def __init__(self, ev):
        super().__init__()
        self.ev = ev

    def on_default_device_changed(self, *a):
        self.ev.set()

    def on_device_added(self, *a):
        self.ev.set()

    def on_device_removed(self, *a):
        self.ev.set()

    def on_device_state_changed(self, *a):
        self.ev.set()


class _Sessions(AudioSessionNotification):
    def __init__(self, ev):
        super().__init__()
        self.ev = ev

    def on_session_created(self, s):
        self.ev.set()


class DeviceWatch:
    def __init__(self):
        self.changed = threading.Event()
        self.en = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        self._dev_cb = _Devices(self.changed)
        self.en.RegisterEndpointNotificationCallback(self._dev_cb)
        self._sess = []
        self.refresh()

    def _active(self, flow):  # 0 = speakers, 1 = microphones
        devs = self.en.EnumAudioEndpoints(flow, 1)  # DEVICE_STATE_ACTIVE
        return [devs.Item(i) for i in range(devs.GetCount())]

    @staticmethod
    def _name(dev):
        return AudioUtilities.CreateDevice(dev).FriendlyName

    def refresh(self):
        """Listen for new sessions on every microphone present now (after a device change too)."""
        for mgr, cb in self._sess:
            try:
                mgr.UnregisterSessionNotification(cb)
            except comtypes.COMError:
                pass
        self._sess = []
        for dev in self._active(1):
            try:
                mgr = dev.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                cb = _Sessions(self.changed)
                mgr.RegisterSessionNotification(cb)
                mgr.GetSessionEnumerator()  # notifications start only after a first enumeration
                self._sess.append((mgr, cb))
            except comtypes.COMError:
                pass

    def mic(self):
        """(microphone name, app name): the mic a call app has open, else the Windows default mic.
        An active session beats an inactive one, and a call app beats a browser."""
        best, rank = None, -1
        for dev in self._active(1):
            try:
                mgr = dev.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                ss = mgr.GetSessionEnumerator()
                for i in range(ss.GetCount()):
                    s = ss.GetSession(i).QueryInterface(IAudioSessionControl2)
                    exe, state = exe_name(s.GetProcessId()), s.GetState()  # 0 inactive, 1 active, 2 expired
                    app = CALL_APPS.get(exe) or BROWSERS.get(exe)
                    if app and state != 2:
                        r = (2 if exe in CALL_APPS else 0) + (1 if state == 1 else 0)
                        if r > rank:
                            best, rank = (self._name(dev), app), r
            except comtypes.COMError:
                continue
        if best:
            return best
        try:
            return self._name(self.en.GetDefaultAudioEndpoint(1, 0)), None
        except comtypes.COMError:
            return None, None

    def outputs(self):
        return sorted(self._name(d) for d in self._active(0))


def mute_from_labels(app, names):
    """True (muted), False (unmuted) or None from an app's button names (see module docstring)."""
    low = [n.strip().lower() for n in names]
    if app == "Zoom":  # 'Muted' alone appears on the screen-share toolbar; the 'currently' labels win
        for l in low:
            if "currently muted" in l:
                return True
            if "currently unmuted" in l:
                return False
        return True if "muted" in low else None
    if app == "Slack":
        for l in low:
            if l.startswith("unmute microphone") or "audio is off" in l:
                return True
            if l.startswith("mute microphone") or "audio is on" in l:
                return False
    if app == "Teams":
        for l in low:
            if l.startswith("unmute mic"):
                return True
            if l.startswith("mute mic"):
                return False
    return None


class MuteWatch(threading.Thread):
    """muted: True, False, or None when no call app shows a mute button. app: whose button it was."""
    def __init__(self, hint=lambda: None):
        super().__init__(daemon=True)
        self.hint, self.muted, self.app, self.stopped = hint, None, None, False
        self._seen = 0.0

    def run(self):
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        UIA = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.CoCreateInstance(UIA.CUIAutomation._reg_clsid_, interface=UIA.IUIAutomation,
                                        clsctx=CLSCTX_ALL)
        buttons = uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_ButtonControlTypeId)
        exes = {}
        while not self.stopped:
            t = time.time()
            try:
                state, app = self._read(uia, UIA, buttons, exes)
            except Exception:  # an app closing mid-read; try again next second
                state, app = None, None
            if state is not None:
                self.muted, self.app, self._seen = state, app, t
            elif t - self._seen > MUTE_KEEP:
                self.muted, self.app = None, None
            time.sleep(max(0.0, 1.0 - (time.time() - t)))

    def _names(self, w, UIA, buttons):
        bs = w.FindAll(UIA.TreeScope_Descendants, buttons)
        return [bs.GetElement(j).CurrentName or "" for j in range(bs.Length)]

    def _read(self, uia, UIA, buttons, exes):
        # A full scan of every call-app window takes about 1.7 s, so the window that last showed the
        # mute button is read first (about 0.1 s). A share toolbar or a new window falls back to the scan.
        if getattr(self, "_win", None) is not None:
            try:
                state = mute_from_labels(self._win_app, self._names(self._win, UIA, buttons))
                if state is not None:
                    return state, self._win_app
            except comtypes.COMError:
                pass
            self._win = None
        wins = uia.GetRootElement().FindAll(UIA.TreeScope_Children, uia.CreateTrueCondition())
        by_app = {}
        for i in range(wins.Length):
            w = wins.GetElement(i)
            pid = w.CurrentProcessId
            if pid not in exes:
                exes[pid] = CALL_APPS.get(exe_name(pid))
            if exes[pid]:
                by_app.setdefault(exes[pid], []).append(w)
        hint = self.hint()
        for app in sorted(by_app, key=lambda a: a != hint):  # the app holding the mic first
            for w in by_app[app]:
                state = mute_from_labels(app, self._names(w, UIA, buttons))
                if state is not None:
                    self._win, self._win_app = w, app
                    return state, app
        return None, None
