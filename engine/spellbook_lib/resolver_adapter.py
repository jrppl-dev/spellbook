"""The real resolver interface consumed by the SessionStart hook."""
from .resolve import resolve, resolve_profile
from .folder_profiles import project_profile

__all__ = ['resolve', 'resolve_profile', 'project_profile']
