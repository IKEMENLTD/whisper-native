"""既定のマイクの「音声の効果」を見る・切る・戻す。使い方: python mic_effects.py [show|off|on]

Windows のサウンドの設定と同じ口（IPolicyConfig）を使う。PKEY_AudioEndpoint_Disable_SysFx（1=切る・0=入れる）。
"""
from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import POINTER, byref, c_int, c_wchar_p

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown
from pycaw.pycaw import AudioUtilities

log = logging.getLogger("mic_effects")


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", ctypes.c_uint32)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r", ctypes.c_ushort * 3), ("value", ctypes.c_uint64), ("pad", ctypes.c_uint64)]


def _unused(name: str) -> object:
    return COMMETHOD([], HRESULT, name)


_prop_args = ((["in"], c_wchar_p, "dev"), (["in"], c_int, "fx"), (["in"], POINTER(PROPERTYKEY), "key"),
              (["in"], POINTER(PROPVARIANT), "value"))


class IPolicyConfig(IUnknown):
    _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
    _methods_ = [_unused(n) for n in ("GetMixFormat", "GetDeviceFormat", "ResetDeviceFormat", "SetDeviceFormat",
                                      "GetProcessingPeriod", "SetProcessingPeriod", "GetShareMode", "SetShareMode")] + [
        COMMETHOD([], HRESULT, "GetPropertyValue", *_prop_args),
        COMMETHOD([], HRESULT, "SetPropertyValue", *_prop_args),
    ]


KEY = PROPERTYKEY(GUID("{1da5d803-d492-4edd-8c23-e0c0ffee7f0e}"), 5)
VT_UI4 = 19


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    mode = sys.argv[1] if len(sys.argv) > 1 else "show"
    comtypes.CoInitialize()
    dev = AudioUtilities.GetMicrophone().GetId()
    pc = comtypes.CoCreateInstance(GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}"), IPolicyConfig, CLSCTX_ALL)
    if mode in ("off", "on"):
        pc.SetPropertyValue(dev, 1, byref(KEY), byref(PROPVARIANT(VT_UI4, (ctypes.c_ushort * 3)(), int(mode == "off"), 0)))
    pv = PROPVARIANT()
    pc.GetPropertyValue(dev, 1, byref(KEY), byref(pv))
    state = "切" if pv.vt == VT_UI4 and pv.value & 0xFFFFFFFF else "入"
    log.info("音声の効果: %s（型%d・値%d）", state, pv.vt, pv.value & 0xFFFFFFFF)


if __name__ == "__main__":
    main()
