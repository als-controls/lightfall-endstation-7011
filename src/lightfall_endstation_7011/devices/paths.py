"""Detector write-path templates keyed on the beamline id.

The data-movement service copies files relative to ``/data``, so writing
to ``/data/<beamline>/<detector>/%Y/%m/%d/`` gives every site distinct,
identical paths on all destinations.

The IOC must find ``/data/<beamline>/<detector>/`` already in place: the
HDF5 plugin stages with ``create_directory = -3``, so the IOC creates only
the ``%Y/%m/%d`` levels, and a missing parent fails staging with
``Path ... does not exist on IOC``.  Create it on the IOC host, owned by
the user the IOC runs as (e.g. ``/data/7.0.1.1/andor`` and
``/data/7.0.1.1/pimte`` on suzume, where ``picam.service`` runs as root),
before setting the ``tiled_beamline`` preference.
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath

from ophyd.areadetector.base import ADComponent
from ophyd.areadetector.filestore_mixins import FileStorePluginBase, resource_factory

logger = logging.getLogger(__name__)

_warned = False


def _beamline() -> str:
    """The ``tiled_beamline`` preference (e.g. ``"7.0.1.1"``), or ``""``."""
    try:
        from lightfall.ui.preferences.manager import PreferencesManager

        return str(PreferencesManager.get_instance().get("tiled_beamline", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def data_write_template(detector: str, root: str = "/data/") -> str:
    """Return ``<root><beamline>/<detector>/%Y/%m/%d/``.

    Falls back to ``<root><detector>/%Y/%m/%d/`` (warning once) when the
    ``tiled_beamline`` preference is unset.
    """
    global _warned
    beamline = _beamline()
    if not beamline:
        if not _warned:
            _warned = True
            logger.warning(
                "tiled_beamline preference is unset; %s files will be written "
                "without a beamline directory under %s",
                detector,
                root,
            )
        return f"{root}{detector}/%Y/%m/%d/"
    return f"{root}{beamline}/{detector}/%Y/%m/%d/"


class BeamlineDataComponent(ADComponent):
    """HDF5-plugin component whose write path carries the beamline id.

    The template is applied when the (lazy) plugin is instantiated, so the
    ``tiled_beamline`` preference is read at use rather than at import, and
    constructing the device does not eagerly instantiate the plugin.
    """

    def __init__(self, cls, suffix=None, *, detector: str, **kwargs):
        super().__init__(cls, suffix, **kwargs)
        self._detector = detector

    def create_component(self, instance):
        plugin = super().create_component(instance)
        plugin.write_path_template = data_write_template(self._detector)
        return plugin


class PosixFileStorePlugin(FileStorePluginBase):
    """File-store plugin mixin that forces POSIX path semantics.

    Forces POSIX path semantics throughout so that IOC-side Linux paths
    (e.g. ``/data/``) work correctly when the client runs on Windows.

    Upstream ophyd uses platform-aware ``PurePath`` in several places
    (``reg_root``, ``read_path_template``, ``_generate_resource``) which
    breaks cross-platform usage.
    """

    path_semantics = "posix"

    @FileStorePluginBase.reg_root.setter
    def reg_root(self, val):
        if val is None:
            val = "/"
        root = PurePosixPath(val)
        if not root.is_absolute():
            raise ValueError(f"The root part of the path must be absolute not {root=}.")
        self._root = root

    @property
    def read_path_template(self):
        if self._read_path_template is None:
            ret = PurePosixPath(self.write_path_template)
        else:
            ret = PurePosixPath(self._read_path_template)
        ret = self._ensure_absolute_under_root(ret)
        return str(ret) + "/"

    @read_path_template.setter
    def read_path_template(self, val):
        if val is not None:
            val = str(PurePosixPath(val)) + "/"
        self._read_path_template = val

    def _generate_resource(self, resource_kwargs):
        """Override to use PurePosixPath for fn.relative_to()."""
        fn = PurePosixPath(self._fn).relative_to(self.reg_root)
        resource, self._datum_factory = resource_factory(
            spec=self.filestore_spec,
            root=str(self.reg_root),
            resource_path=str(fn),
            resource_kwargs=resource_kwargs,
            path_semantics=self.path_semantics,
        )

        if self._reg is not None:
            self._resource_uid = self._reg.register_resource(
                rpath=resource["resource_path"],
                rkwargs=resource["resource_kwargs"],
                root=resource["root"],
                spec=resource["spec"],
                path_semantics=resource["path_semantics"],
            )
            resource["uid"] = self._resource_uid

        self._resource_uid = resource["uid"]
        self._asset_docs_cache.append(("resource", resource))
