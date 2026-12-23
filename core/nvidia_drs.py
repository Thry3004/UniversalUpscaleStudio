"""Read and update per-application profiles through NVIDIA's Windows NVAPI."""

from __future__ import annotations

import ctypes as ct
import struct
import sys
from pathlib import Path

_U32 = ct.c_uint32
_Handle = ct.c_void_p
_Text = ct.c_uint16 * 2048
_NOT_FOUND = -160
_APP_NOT_FOUND = -166


class _Setting(ct.Structure):
    _pack_ = 4
    _fields_ = [
        ("version", _U32),
        ("name", _Text),
        ("id", _U32),
        ("type", _U32),
        ("location", _U32),
        ("is_predefined", _U32),
        ("has_predefined", _U32),
        ("predefined", _U32 * 1025),
        ("current", _U32 * 1025),
    ]


class _Application(ct.Structure):
    _fields_ = [
        ("version", _U32),
        ("is_predefined", _U32),
        ("name", _Text),
        ("friendly_name", _Text),
        ("launcher", _Text),
        ("file_in_folder", _Text),
        ("flags", _U32),
        ("command_line", _Text),
    ]


class _Profile(ct.Structure):
    _fields_ = [
        ("version", _U32),
        ("name", _Text),
        ("gpu_support", _U32),
        ("is_predefined", _U32),
        ("apps", _U32),
        ("settings", _U32),
    ]


def _versioned(record_type, version: int = 1):
    record = record_type()
    record.version = ct.sizeof(record) | (version << 16)
    return record


def _set_text(target: _Text, value: str) -> None:
    encoded = value.encode("utf-16-le")
    count = len(encoded) // 2
    if count >= len(target) or "\0" in value:
        raise ValueError("Nome de aplicativo ou perfil DRS inválido.")
    target[:count] = struct.unpack(f"<{count}H", encoded)


def _get_text(value: _Text) -> str:
    return bytes(value).decode("utf-16-le").split("\0", 1)[0]


def application_name(executable: Path) -> str:
    """Name used for the driver application entry: the lowercase native Windows path."""
    return str(executable).replace("/", "\\").lower()


class NvidiaDrsSession:
    """A DRS session stages changes in memory until save() is called."""

    def __enter__(self) -> NvidiaDrsSession:
        if sys.platform != "win32":
            raise OSError("NVIDIA DRS está disponível apenas no Windows.")
        self.dll = ct.CDLL("nvapi64.dll" if ct.sizeof(_Handle) == 8 else "nvapi.dll", winmode=0x800)
        self.query = self.dll.nvapi_QueryInterface
        self.query.argtypes = [_U32]
        self.query.restype = ct.c_void_p
        self.session = _Handle()
        self._call("Initialize", 0x0150E828, ())
        try:
            self._call("CreateSession", 0x0694D52E, (ct.POINTER(_Handle),), ct.byref(self.session))
            self._call("LoadSettings", 0x375DBD6B, (_Handle,), self.session)
        except OSError:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_exc) -> None:
        if self.session:
            self._call("DestroySession", 0xDAD9CFF8, (_Handle,), self.session, check=False)
        self._call("Unload", 0xD22BDD7E, (), check=False)

    def _call(self, name, identifier, types, *args, check=True):
        address = self.query(identifier)
        if not address:
            if not check:
                return -1
            raise OSError(f"Função NVAPI indisponível: {name}.")
        status = ct.CFUNCTYPE(ct.c_int, *types)(address)(*args)
        if check:
            self._check(name, status)
        return status

    @staticmethod
    def _check(name: str, status: int) -> None:
        if status:
            raise OSError(f"NVIDIA DRS {name}: código {status}.")

    def _find(self, executable: Path) -> _Handle:
        # Entries created by older versions of this app used forward slashes
        for candidate in dict.fromkeys((application_name(executable), executable.as_posix().lower())):
            profile = _Handle()
            app = _versioned(_Application, 4)
            name = _Text()
            _set_text(name, candidate)
            status = self._call(
                "FindApplicationByName", 0xEEE566B2,
                (_Handle, ct.POINTER(ct.c_uint16), ct.POINTER(_Handle), ct.POINTER(_Application)),
                self.session, name, ct.byref(profile), ct.byref(app), check=False,
            )
            if status != _APP_NOT_FOUND:
                self._check("FindApplicationByName", status)
                return profile
        return _Handle()

    def _profile_info(self, handle: _Handle) -> _Profile:
        profile = _versioned(_Profile)
        self._call(
            "GetProfileInfo", 0x61CD6FD6, (_Handle, _Handle, ct.POINTER(_Profile)),
            self.session, handle, ct.byref(profile),
        )
        return profile

    def _custom_value(self, profile: _Handle, setting_id: int) -> int | None:
        setting = _versioned(_Setting)
        status = self._call(
            "GetSetting", 0x73BF8338, (_Handle, _Handle, _U32, ct.POINTER(_Setting)),
            self.session, profile, setting_id, ct.byref(setting), check=False,
        )
        if status == _NOT_FOUND:
            return None
        self._check("GetSetting", status)
        if setting.location != 0 or setting.is_predefined:
            return None
        if setting.type != 0:
            raise OSError(f"Tipo inesperado para a opção NVIDIA 0x{setting_id:08X}.")
        return setting.current[0]

    def _set_value(self, profile: _Handle, setting_id: int, value: int | None) -> None:
        if value is None:
            if self._custom_value(profile, setting_id) is not None:
                self._call(
                    "DeleteProfileSetting", 0xE4A26362, (_Handle, _Handle, _U32),
                    self.session, profile, setting_id,
                )
            return
        setting = _versioned(_Setting)
        setting.id = setting_id
        setting.current[0] = value
        self._call(
            "SetSetting", 0x577DD202, (_Handle, _Handle, ct.POINTER(_Setting)),
            self.session, profile, ct.byref(setting),
        )

    def stage(self, executable: Path, new_profile_name: str, values: dict[int, int]) -> dict:
        """Capture existing custom values and stage the selected settings."""
        handle = self._find(executable)
        created = not handle
        if created:
            profile = _versioned(_Profile)
            _set_text(profile.name, new_profile_name)
            self._call(
                "CreateProfile", 0xCC176068, (_Handle, ct.POINTER(_Profile), ct.POINTER(_Handle)),
                self.session, ct.byref(profile), ct.byref(handle),
            )
            app = _versioned(_Application, 4)
            _set_text(app.name, application_name(executable))
            _set_text(app.friendly_name, executable.stem)
            self._call(
                "CreateApplication", 0x4347A9DE, (_Handle, _Handle, ct.POINTER(_Application)),
                self.session, handle, ct.byref(app),
            )
            previous = dict.fromkeys(values)
        else:
            profile = self._profile_info(handle)
            previous = {setting: self._custom_value(handle, setting) for setting in values}
        for setting, value in values.items():
            self._set_value(handle, setting, value)
        return {
            "executable": str(executable),
            "profile": _get_text(profile.name),
            "created": created,
            "values": {str(setting): value for setting, value in previous.items()},
        }

    def stage_restore(self, baseline: dict) -> None:
        handle = self._find(Path(baseline["executable"]))
        if not handle:
            if baseline["created"]:
                return
            raise OSError("Perfil NVIDIA original não encontrado.")
        profile = self._profile_info(handle)
        if _get_text(profile.name) != baseline["profile"]:
            raise OSError("O executável agora pertence a outro perfil NVIDIA.")
        for setting, value in baseline["values"].items():
            self._set_value(handle, int(setting), value)
        if baseline["created"]:
            profile = self._profile_info(handle)
            if not profile.is_predefined and profile.apps == 1 and profile.settings == 0:
                self._call("DeleteProfile", 0x17093206, (_Handle, _Handle), self.session, handle)

    def save(self) -> None:
        self._call("SaveSettings", 0xFCBC7E14, (_Handle,), self.session)
