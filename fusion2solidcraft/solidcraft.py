# SPDX-License-Identifier: Apache-2.0
"""Finding the SolidCraft command line."""

import glob
import os
import shutil


def find_cli():
    """Locate solidcraft-cli: $SOLIDCRAFT_CLI, PATH, the Windows install folder, a local cargo
    build, then a portable unzip."""
    env = os.environ.get("SOLIDCRAFT_CLI")
    if env and os.path.exists(env):
        return env
    exe = "solidcraft-cli.exe" if os.name == "nt" else "solidcraft-cli"
    found = shutil.which(exe) or shutil.which("solidcraft-cli")
    if found:
        return found
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432")):
            p = os.path.join(base or "", "SolidCraft", exe)
            if base and os.path.exists(p):
                return p
    here = os.path.dirname(os.path.abspath(__file__))
    for rel in ("../../../target/release", "../../../target/debug"):
        p = os.path.join(here, rel, exe)
        if os.path.exists(p):
            return os.path.abspath(p)
    for p in sorted(glob.glob(os.path.join(
            os.path.expanduser("~"), "tools", "solidcraft", "*", exe)), reverse=True):
        return p
    return exe  # let the OS report it, with a name the user recognises


DEFAULT_CLI = find_cli()
