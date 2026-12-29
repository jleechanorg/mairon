#!/usr/bin/env bash
# org.mairon.loop wrapper — sourced environment, no secrets in the plist.
set -euo pipefail

if [[ -f ~/.bash_profile ]]; then
  set +u
  # shellcheck disable=SC1090
  source ~/.bash_profile 2>/dev/null || true
  set -u
fi

DURATION="${1:?usage: loop-wrapper.sh <duration>}"
ROOT="${HOME}/.claude/skills/mairon-loop"
WINDOW_PY="${ROOT}/scripts/window.py"
AUDIT_PY="${HOME}/.claude/skills/mairon-audit/scripts/mairon_audit.py"
STATE="${HOME}/.local/state/mairon-loop"
mkdir -p "${STATE}"
umask 077

PARSED="$(python3 "${WINDOW_PY}" parse "${DURATION}")"
SLUG="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["slug"])' <<<"${PARSED}")"
AUDIT_ARGS="$(python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin)["audit_args"]))' <<<"${PARSED}")"

LOG_PREFIX="[mairon-loop ${SLUG}]"
echo "${LOG_PREFIX} Starting tick at $(date)"

# shellcheck disable=SC2086
python3 "${AUDIT_PY}" ${AUDIT_ARGS}
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TICK="${STATE}/${SLUG}-${STAMP}.tick.json"
python3 - "${SLUG}" "${DURATION}" "${TICK}" <<'PY'
import json, sys, time
from pathlib import Path
slug, duration, tick = sys.argv[1], sys.argv[2], Path(sys.argv[3])
audit = Path.home() / ".local/state/mairon-audit" / f"latest-{slug}.md"
tick.write_text(json.dumps({
    "slug": slug,
    "duration": duration,
    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "audit_md": str(audit),
    "prompt": f"/mairon-loop tick {duration}",
}, indent=2) + "\n")
print(f"AGENT_LOOP_TICK_mairon-loop {{\"prompt\":\"/mairon-loop tick {duration}\"}}")
PY
echo "${LOG_PREFIX} Wrote ${TICK}"
