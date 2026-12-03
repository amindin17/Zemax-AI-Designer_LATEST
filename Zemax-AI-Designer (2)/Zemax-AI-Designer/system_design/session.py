"""OpticStudio connection helper built on ZOSPy (Interactive Extension by default)."""
from __future__ import annotations

import atexit
import math
import warnings
from contextlib import contextmanager
from copy import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pandas is only needed for surface_dataframe()
    import pandas as pd

VALID_MODES = ("extension", "standalone")


class ZemaxSessionError(RuntimeError):
    """Raised when the OpticStudio session cannot connect or is used while disconnected."""


# ---- .NET -> Python conversion helpers ------------------------------------
def _to_float(value: Any) -> float:
    """Convert a ZOS-API numeric value to float (NaN if not convertible)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _to_str(value: Any) -> str:
    """Convert a ZOS-API string-like value to str ('' for None)."""
    return "" if value is None else str(value)


def _to_bool(value: Any) -> bool:
    try:
        return bool(value)
    except (TypeError, ValueError):
        return False


def find_surface(lde, target) -> int:
    count = int(lde.NumberOfSurfaces)
    if isinstance(target, str) and target.strip().isdigit():
        target = int(target)
    if isinstance(target, int) and not isinstance(target, bool):
        index = target
    elif isinstance(target, str):
        wanted = target.strip().casefold()
        matches = [i for i in range(count) if str(lde.GetSurfaceAt(i).Comment).strip().casefold() == wanted]
        if not matches:
            raise ValueError(f"No surface has the comment {target!r}. Check the Comment column, or use its number.")
        if len(matches) > 1:
            raise ValueError(f"Surfaces {matches} all have the comment {target!r}. Use a surface number instead.")
        index = matches[0]
    else:
        raise ValueError(f"Use a surface number or Comment text, got {target!r}.")
    if not 1 <= index <= count - 1:
        raise ValueError(f"{target!r}: pick a surface from 1 to {count - 1} ({count - 1} is the image).")
    return index


class ZemaxSession:
    """Context manager for an OpticStudio connection.

    mode="extension"  -> attach to the running GUI
                         (first click Programming > Interactive Extension in OpticStudio)
    mode="standalone" -> launch a hidden OpticStudio instance (fast batch runs)
    """

    def __init__(self, mode: str = "extension"):
        normalized = str(mode).strip().lower()
        if normalized not in VALID_MODES:
            raise ValueError(f"mode must be one of {VALID_MODES}, got {mode!r}")
        self.mode = normalized
        self.zos = None
        self.oss = None

    def __repr__(self) -> str:
        state = "connected" if self.is_connected else "disconnected"
        return f"<ZemaxSession mode={self.mode!r} {state}>"

    # ---- connection -------------------------------------------------------
    @property
    def is_connected(self) -> bool:
        return self.zos is not None and self.oss is not None

    def open(self) -> "ZemaxSession":
        if self.is_connected:  # idempotent: calling open() twice is harmless
            return self

        try:
            import zospy as zp
        except Exception as exc:
            raise ZemaxSessionError(
                "Could not load ZOSPy. Use a Windows Python environment with OpticStudio "
                f"installed and run python -m pip install -r requirements.txt. Details: {exc}"
            ) from exc

        try:
            zos = zp.ZOS.get_instance() or zp.ZOS()
            if zos.Application is not None:
                raise ZemaxSessionError("A ZOSPy connection is already open in this Python process.")
            try:
                oss = zos.connect(self.mode)
            except Exception:
                if zos.Application is not None:
                    try:
                        zos.disconnect()
                    except Exception as cleanup_error:
                        warnings.warn(f"Could not clean up the failed connection: {cleanup_error}", stacklevel=2)
                raise
        except ZemaxSessionError:
            raise
        except Exception as exc:
            hint = (
                "Make sure OpticStudio is running and "
                "Programming > Interactive Extension is active."
                if self.mode == "extension"
                else "Make sure OpticStudio is installed and your license allows API use."
            )
            raise ZemaxSessionError(
                f"Could not connect to OpticStudio in {self.mode!r} mode. {hint} Details: {exc}"
            ) from exc

        self.zos, self.oss = zos, oss
        return self

    def close(self) -> None:
        try:
            if self.zos is not None:
                self.zos.disconnect()  # in extension mode the GUI stays open
        finally:
            self.zos = None
            self.oss = None

    def __enter__(self) -> "ZemaxSession":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            self.close()
        except Exception as cleanup_error:
            if exc is None:
                raise
            warnings.warn(f"Could not disconnect from OpticStudio: {cleanup_error}", stacklevel=2)
        return False

    def _require_oss(self):
        """Return the optical system or raise a clear error if not connected."""
        if not self.is_connected:
            raise ZemaxSessionError(
                "ZemaxSession is not connected. Use 'with ZemaxSession() as z:' "
                "or call open() first."
            )
        return self.oss

    # ---- convenience ------------------------------------------------------
    @property
    def app(self):
        self._require_oss()
        return self.zos.Application

    @property
    def lde(self):
        return self._require_oss().LDE

    @property
    def mfe(self):
        return self._require_oss().MFE

    @property
    def system_data(self):
        return self._require_oss().SystemData

    @property
    def tools(self):
        return self._require_oss().Tools

    def info(self) -> dict:
        oss = self._require_oss()
        info = {
            "mode": self.mode,
            "system_mode": oss.Mode,
            "unsaved_changes": bool(oss.NeedsSave),
            "license_status": str(self.app.LicenseStatus),
            "valid_for_api": bool(self.app.IsValidLicenseForAPI),
            "file": _to_str(oss.SystemFile),
        }
        if oss.Mode == "NonSequential":
            info["num_objects"] = int(oss.NCE.NumberOfObjects)
        else:
            info["num_surfaces"] = int(oss.LDE.NumberOfSurfaces)
        return info

    # ---- lens data --------------------------------------------------------
    @staticmethod
    def _surface_to_dict(index: int, surface) -> dict:
        return {
            "surface": index,
            "type": _to_str(surface.TypeName),
            "comment": _to_str(surface.Comment),
            "radius": _to_float(surface.Radius),
            "thickness": _to_float(surface.Thickness),
            "material": _to_str(surface.Material),
            "semi_diameter": _to_float(surface.SemiDiameter),
            "conic": _to_float(surface.Conic),
            "is_stop": _to_bool(surface.IsStop),
        }

    def surface_table(self) -> list[dict]:
        """Return the Lens Data Editor as a list of plain-Python dicts.

        One dict per surface (object surface 0 through the image surface).
        Values are converted from .NET types, so they stay valid after the
        session is closed.
        """
        lde = self.lde
        return [
            self._surface_to_dict(i, lde.GetSurfaceAt(i))
            for i in range(int(lde.NumberOfSurfaces))
        ]

    def surface_dataframe(self) -> "pd.DataFrame":
        """Same as surface_table(), but as a pandas DataFrame indexed by surface."""
        import pandas as pd  # local import keeps pandas optional for the rest of the module

        return pd.DataFrame(self.surface_table()).set_index("surface")

    # ---- files ------------------------------------------------------------
    @contextmanager
    def copy_system(self):
        """Work on a secondary copy of the connected OpticStudio system."""
        original = self._require_oss()
        copy = original.copy_system()
        if copy.SystemID == original.SystemID:
            raise ZemaxSessionError("OpticStudio did not return a separate system for staging.")
        try:
            yield copy
        finally:
            try:
                if not copy.close(saveifneeded=False):
                    warnings.warn("OpticStudio could not close the staged copy.", stacklevel=2)
            except Exception as exc:
                warnings.warn(f"Could not close the staged copy: {exc}", stacklevel=2)

    @contextmanager
    def staged_session(self):
        """Expose the staged system through the usual lens and analysis helpers."""
        with self.copy_system() as staged:
            view = copy(self)
            view.oss = staged
            yield view

    def new(self) -> None:
        """Start a fresh sequential system, protecting unsaved work in the GUI."""
        oss = self._require_oss()
        if oss.Mode != "Sequential":
            raise ZemaxSessionError("Open a sequential system in OpticStudio before building a design.")
        self._protect_unsaved_system(oss)
        oss.new()

    def new_nonsequential(self):
        """Start a fresh pure non-sequential system and return its component editor."""
        oss = self._require_oss()
        self._protect_unsaved_system(oss)
        oss.new()
        if oss.Mode != "NonSequential":
            oss.make_nonsequential()
        if oss.Mode != "NonSequential":
            raise ZemaxSessionError("OpticStudio could not start a non-sequential system.")
        return oss.NCE

    def _protect_unsaved_system(self, oss) -> None:
        if self.mode == "extension" and oss.NeedsSave:
            raise ZemaxSessionError(
                "The open OpticStudio system has unsaved changes. Save them in OpticStudio "
                "or open a fresh sequential system, then retry. For an isolated build, use standalone mode."
            )

    def load(self, path: str | Path) -> None:
        full = Path(path).expanduser().resolve()
        if not full.is_file():
            raise FileNotFoundError(f"Lens file not found: {full}")
        oss = self._require_oss()
        oss.load(str(full))
        if not oss.SystemFile or Path(oss.SystemFile).resolve() != full:
            raise ZemaxSessionError(f"OpticStudio could not load {full}.")

    def save(self, path: str | Path | None = None, *, system=None) -> None:
        connected = self._require_oss()
        oss = connected if system is None else system
        if path:
            full = Path(path).expanduser().resolve()  # OpticStudio needs absolute paths
            full.parent.mkdir(parents=True, exist_ok=True)
            oss.save_as(str(full))
            if not full.is_file() or Path(oss.SystemFile).resolve() != full:
                raise ZemaxSessionError(f"OpticStudio did not confirm the saved file at {full}.")
        else:
            oss.save()


@contextmanager
def read_lens(path: Path | None = None, *, isolate: bool = False):
    """Read a saved lens or the open GUI model, with a copy for configuration switches."""
    if path is not None:
        path = Path(path).expanduser()
        if path.suffix.lower() not in (".zmx", ".zos") or not path.is_file():
            raise ValueError(f"Select an existing .zmx or .zos lens: {path}")
    with ZemaxSession("extension" if path is None else "standalone") as session:
        if path is not None:
            session.load(path)
        if session.oss.Mode != "Sequential":
            raise ValueError("Open a sequential lens for this command.")
        source = {"file": str(session.oss.SystemFile or ""), "modified": bool(session.oss.NeedsSave)}
        if path is None and isolate:
            from system_design.configurations import select_configuration

            active = int(session.oss.MCE.CurrentConfiguration)
            with session.staged_session() as view:
                select_configuration(view.oss.MCE, active)
                yield view, source
        else:
            yield session, source


def connect(mode: str = "extension") -> ZemaxSession:
    """Persistent connection for the PyCharm Python Console.

    >>> from system_design.session import connect
    >>> z = connect()
    >>> z.lde.GetSurfaceAt(1).Radius = 80   # updates the GUI immediately
    """
    z = ZemaxSession(mode).open()
    atexit.register(z.close)
    return z
