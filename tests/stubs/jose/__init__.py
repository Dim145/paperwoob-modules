"""What the paperwoob image provides instead of python-jose: unverified reading.

python-jose has unfixed advisories, so neither the image nor these tests
install it. A module that needs more than this fails here first.
"""

from . import jwt

__all__ = ["jwt"]
