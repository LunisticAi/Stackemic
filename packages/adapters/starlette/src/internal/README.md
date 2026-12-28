# Starlette Internal Routes

This package contains Starlette-only internal operational routes for health, readiness, runtime identity, and runtime artifacts.

The modules in this package may import Starlette directly. Canonical endpoint execution and payload handling stay in `stackemic.runtime.serve.execution`.
