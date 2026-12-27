"""One SSH master per foreground launch. No user config edits or persistent socket."""

import os
import stat
from pathlib import Path


def channel(args, master=False):
    root = os.getenv("LX06_HOME")
    if not root:
        return args
    folder = Path(root)
    try:
        st = folder.lstat()
        if not (stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and st.st_mode & 0o077 == 0):
            return args
        if not folder.name.startswith("lx06-session-"):
            return args
        path = folder / "c"
        # OpenSSH may need an extra temporary suffix during creation.
        if len(os.fsencode(path)) > 83:
            return args
        if not master and not path.is_socket():
            return args
        return [
            *args[:-1],
            "-o",
            "ControlMaster=" + ("yes" if master else "no"),
            "-o",
            "ControlPersist=no",
            "-S",
            str(path),
            args[-1],
        ]
    except OSError:
        return args
