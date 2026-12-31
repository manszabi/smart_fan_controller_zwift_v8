"""Exit codes of the zwift_api helper process.

The helper returns them, the main app decides by them whether starting the
helper again is worth it. A package-root leaf module like procwatch, because
the main app never imports the zwift_api package (only runs it).
"""

# Zwift is not running: it quit, or did not start within the grace period
EXIT_ZWIFT_GONE = 0
# Missing or rejected credentials, unusable answer: a restart would repeat it
EXIT_ERROR = 1
# The login gave up on a network or server error (EX_TEMPFAIL of sysexits.h)
EXIT_NETWORK = 75
# Ctrl+C in the helper's own window: a deliberate stop
EXIT_INTERRUPTED = 130
