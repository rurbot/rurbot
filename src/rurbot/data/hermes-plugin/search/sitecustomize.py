# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Loaded by Python in the web search's helper program on Windows, see _search_quietly in the folder above."""
import functools

try:
    import primp
    primp.Client = functools.partial(primp.Client, dns_resolver="system")
except ImportError:
    pass
