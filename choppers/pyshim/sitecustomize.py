"""Ours (Choppers): on a volume that refuses file permissions and times (a RunPod global volume, see entry.sh), a
chmod or utime of a file there fails with "Operation not permitted" and took features of the studio down with it
(push notifications' keys, among others). entry.sh puts this folder on PYTHONPATH only on such a volume: there a
refused chmod/utime of a path under the volume is skipped instead of raised. Nothing else changes, and a refusal
anywhere else (the Pod's own disk) still raises. Such a volume keeps no permissions anyway (every file is rw for all)."""
import errno
import os

_ROOTS = tuple(r.rstrip("/") + "/" for r in os.environ.get("CHOPPERS_LAX_PERMS", "/workspace").split(":") if r)


def _on_volume(path) -> bool:
    try:
        p = os.path.abspath(os.fsdecode(path))
    except TypeError:          # a file descriptor
        return False
    return (p + "/").startswith(_ROOTS)


def _lax(real):
    def call(path, *args, **kwargs):
        try:
            return real(path, *args, **kwargs)
        except OSError as e:
            if e.errno in (errno.EPERM, errno.ENOTSUP, errno.EACCES) and _on_volume(path):
                return None
            raise
    call.__wrapped__ = real
    return call


os.chmod = _lax(os.chmod)
os.utime = _lax(os.utime)
if hasattr(os, "lchmod"):
    os.lchmod = _lax(os.lchmod)
