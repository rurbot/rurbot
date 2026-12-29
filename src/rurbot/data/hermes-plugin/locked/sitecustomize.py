# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Loaded by every Python the assistant starts inside the lock. Programs that use several processes connect them through
local sockets, which the lock refuses (lock.py). Python can do it another way; this chooses it when a program needs it."""
import sys


class _WithoutLocalSockets:
    def find_spec(self, name, path=None, target=None):
        if name not in ("multiprocessing.context", "multiprocessing.connection"):
            return None
        from importlib.util import find_spec
        sys.meta_path.remove(self)
        try:
            spec = find_spec(name)
        finally:
            sys.meta_path.insert(0, self)
        load = spec.loader.exec_module

        def exec_module(module):
            load(module)
            if name.endswith("connection"):
                module.default_family = "AF_INET"
            else:  # Linux' usual way until Python 3.14; the new one, forkserver, needs a local socket
                module._default_context = module.DefaultContext(module._concrete_contexts["fork"])
        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, _WithoutLocalSockets())
