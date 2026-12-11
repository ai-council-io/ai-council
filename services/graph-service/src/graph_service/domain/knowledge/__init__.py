"""The knowledge domain of graph-service, one module per concern (RF-2.6).

No code lives here. The analyzer reads a package's ``__init__.py`` as the marker of the package,
not as a module: code put here would reach neither the code graph nor the size ratchet. Each name
is imported from the module that defines it; nothing is re-exported.
"""
