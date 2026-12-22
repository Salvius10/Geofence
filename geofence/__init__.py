"""Client-office geofence attendance.

Gives every remote clock-in of a client-deployed employee exactly one label,
based on how far the punch was from that client's offices. Runs fully offline.
"""

__version__ = "1.0.0"   # shown by the packaged app; raise it for each version handed out

CLIENT_OFFICE = "Client office"
GANIT_OFFICE = "Ganit office"
REVIEW = "Review"
REMOTE = "Remote"
SITE_UNKNOWN = "Site unknown"
NO_LOCATION = "No location"

# Display order everywhere a label is listed or counted.
LABELS = (CLIENT_OFFICE, GANIT_OFFICE, REVIEW, REMOTE, SITE_UNKNOWN, NO_LOCATION)


class GeofenceError(Exception):
    """A problem the person running the tool can fix: a bad input file, master table or setting."""
