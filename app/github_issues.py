"""Old name of forge_issues.py, kept so existing imports and patches keep working."""
import sys

from . import forge_issues

sys.modules[__name__] = forge_issues
