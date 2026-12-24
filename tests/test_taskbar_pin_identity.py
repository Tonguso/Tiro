"""Windows taskbar pinning properties on Tiro's HWND prevent Tiro.exe (renamed pythonw.exe) from pinning as Python."""
import ctypes
from ctypes import wintypes
import os
import threading
import unittest
from tiro_subs import paths, webui


class _GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', ctypes.c_uint32),
        ('Data2', ctypes.c_uint16),
        ('Data3', ctypes.c_uint16),
        ('Data4', ctypes.c_ubyte * 8),
    ]


class _PROPERTYKEY(ctypes.Structure):
    _pack_ = 4
    _fields_ = [('fmtid', _GUID), ('pid', ctypes.c_uint32)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ('vt', ctypes.c_ushort),
        ('r1', ctypes.c_ushort),
        ('r2', ctypes.c_ushort),
        ('r3', ctypes.c_ushort),
        ('val', ctypes.c_void_p),
        ('pad', ctypes.c_void_p),
    ]


_PKEY_FMTID = _GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_ubyte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3))
_IID_STORE = _GUID(0x886D8EEB, 0x8CF2, 0x4446, (ctypes.c_ubyte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))


def _read_window_prop(hwnd, pid):
    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 2)
    store = ctypes.c_void_p()
    hr = shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(_IID_STORE), ctypes.byref(store))
    if hr != 0 or not store.value:
        return None
    vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    get_val = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(vtbl[5])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    pv = _PROPVARIANT()
    key = _PROPERTYKEY(_PKEY_FMTID, pid)
    try:
        if get_val(store, ctypes.byref(key), ctypes.byref(pv)) != 0 or pv.vt != 31 or not pv.val:
            return None
        return ctypes.wstring_at(pv.val)
    finally:
        ole32.PropVariantClear(ctypes.byref(pv))
        release(store)


@unittest.skipUnless(os.name == 'nt', 'Windows HWND property store only')
class TaskbarPinIdentity(unittest.TestCase):
    def test_pin_identity_stamps_aumid_icon_name_and_relaunch_from_worker_thread(self):
        user32 = ctypes.windll.user32
        user32.CreateWindowExW.restype = wintypes.HWND
        hwnd = user32.CreateWindowExW(0, 'STATIC', 'TiroTest', 0, 0, 0, 10, 10, None, None, None, None)
        self.assertTrue(hwnd)
        try:
            err = []
            t = threading.Thread(target=lambda: webui.pin_identity(int(hwnd)) if hasattr(webui, 'pin_identity') else err.append('missing'))
            t.start()
            t.join(timeout=5)
            self.assertEqual(err, [])
            self.assertEqual(_read_window_prop(hwnd, 5), 'Tiro.Subtitles')
            self.assertEqual(_read_window_prop(hwnd, 4), 'Tiro')
            expected_ico = os.path.abspath(os.path.join(paths.APP, 'tiro.ico')) + ',0'
            self.assertEqual(_read_window_prop(hwnd, 3), expected_ico)
            relaunch = _read_window_prop(hwnd, 2)
            self.assertTrue(relaunch and relaunch.startswith('"'), relaunch)
        finally:
            user32.DestroyWindow(wintypes.HWND(hwnd))


if __name__ == '__main__':
    unittest.main()
