"""Frozen entry point of the signed, GUI-login-only Mac relay bundle."""

import platform
import pwd
import os
import sys
from pathlib import Path

import mairon_dot
from mairon_chat import BridgeError, Destinations, dot_lane_args, serve
from mairon_relay_supervision import RelayAlreadyOwned


def main():
    if sys.platform != "darwin" or os.getuid() == 0:
        return 1
    os.umask(0o077)
    # The user's existing state and the existing private Serve target. No provisioning here.
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    state = home / ".local/share/mairon/chat"
    if len(sys.argv) == 3 and sys.argv[1] == "--dot-lane":
        # Called with stdin/stdout pipes, only for explicitly configured Dot lanes.
        try:
            lane = Destinations(state).lane(sys.argv[2])
            if lane["kind"] != "dot":
                return 1
            return mairon_dot.main(dot_lane_args(state, lane))
        except (BridgeError, OSError):
            return 1
    if len(sys.argv) != 1:
        return 1
    # Never inherit PATH or locate an executable in the relay state directory.
    imsg = Path("/opt/homebrew/bin/imsg" if platform.machine() == "arm64" else "/usr/local/bin/imsg")
    if not os.access(imsg, os.X_OK):
        print("mairon_relay: required imsg is unavailable", file=sys.stderr)
        return 1
    try:
        serve(state, 18796, str(imsg), supervised=True)
    except (BridgeError, OSError, RelayAlreadyOwned, UnicodeError) as exc:
        print("mairon_relay: startup failed:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
