"""OpenAPI Breaking Diff Guard: detect backwards-incompatible OpenAPI 3.x changes."""
from .core import (
    OpenApiBreakingDiffGuard,
    OpenApiDiffReport,
    SchemaChange,
)

__version__ = "0.1.0"
__all__ = [
    "OpenApiBreakingDiffGuard",
    "OpenApiDiffReport",
    "SchemaChange",
]
