#!/usr/bin/env bash
# proof.sh — "click and test" is a property the run proves, not promises.
# The target declares how its world comes up and what demonstrates it working:
# .factory/target.conf supplies a provision script, probes (entry points exercised
# for real — HTTP hits, CLI invocations, DB checks out of band, screenshot/video
# capture commands), access instructions, and teardown. The harness owns the
# requirement and the receipts; the target owns the probes (control 9's division).
# Every probe's exit code and output land under the run's proof/ directory and in
# the receipt chain. No target.conf = a declared gap (exit 64), never a quiet pass.
#
# .factory/target.conf format (one per line):
#   provision: <script>        # brings the environment up; env PROOF_DIR is set
#   teardown:  <script>        # always runs, even after failures
#   access:    <path-or-text>  # where a human finds entry points + credentials doc
#   probe: <name>:: <command>  # exercised via receipt.sh; nonzero = proof failure
#   picture: <name>:: <command> # takes a screenshot into "$PROOF_FILE" plus .png, .jpg, .webp
#                              # or .gif while the environment is up
#   video: <name>:: <command>  # the same for a recording: .mp4, .mov or .webm
#   link: <name>:: <address>   # an https address where the result can be tried
#   lfs: required              # read by endgame.sh, not here: judge Git LFS content, never
#                              # pointer stubs (see harness/README.md, Genericity)
#
# Evidence that outlives the run is recorded in proof/proof.json (harness/proof_record.py), for
# the exact commit checked out here. These four lines turn it on, and picture, video and link
# need them:
#   repository: <OWNER/NAME>   # the repository the proof is for
#   keep:      <command>       # copies "$PROOF_DIR" to a lasting place, before teardown; a key
#                              # it needs goes through "$PROOF_HARNESS/with_secret.py"
#   kept-at:   <place>         # that place; {run} and {commit} are filled in
#   readers:   <who>, <who>    # who can open it there
#   data:      made-up | real  # what the evidence shows; made-up unless declared
# FACTORY_PROOF_MAKER names the seat making the proof; unset, it reads as the author's own.
# usage: proof.sh <run>
set -uo pipefail
# shellcheck source=harness/factory_python.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/factory_python.sh"
RUN="${1:?usage: proof.sh <run>}"
H="${FACTORY_HARNESS_ROOT:-${HARNESS_DIR:-.factory}}"
ROOT="${HARNESS_RUN_ROOT:-$H/runs/$RUN}"
CONF="${HARNESS_TARGET_CONF:-$H/target.conf}"
D="$(cd "$(dirname "$0")" && pwd)"

if [ ! -f "$CONF" ]; then
  echo "no target.conf — the factory cannot prove 'done' on a system it cannot" >&2
  echo "bring up. Declare provision/probe/access/teardown in $CONF." >&2
  echo "This is a declared gap, not a pass." >&2
  exit 64
fi

conf_one() { grep -E "^$1:" "$CONF" | head -1 | sed "s/^$1:[[:space:]]*//"; }
PROVISION=$(conf_one provision); TEARDOWN=$(conf_one teardown); ACCESS=$(conf_one access)
[ -n "$PROVISION" ] || { echo "target.conf declares no provision: script" >&2; exit 64; }

PROOF="$ROOT/proof"; mkdir -p "$PROOF"
export PROOF_DIR="$PROOF"
FAILED=0
# An earlier attempt's record never stands for this one.
rm -f "$PROOF/proof.json"
COMMIT=""
python3 "$D/proof_record.py" check "$CONF"; rc=$?
if [ "$rc" -eq 0 ]; then
  COMMIT=$(python3 "$D/proof_record.py" version "$H" "$ROOT") || exit 1
  EVIDENCE=$(mktemp) || exit 1
  trap 'rm -f "$EVIDENCE"' EXIT
elif [ "$rc" -ne 3 ]; then
  exit 64  # A half-declared record is a gap to fix before anything runs.
fi
# kind, name, command or address, exit status
evidence() { [ -z "$COMMIT" ] || printf '%s\0' "$@" >> "$EVIDENCE"; }

echo "== provision =="
if ! "$D/receipt.sh" bash -c "$PROVISION"; then
  echo "provision failed — nothing to prove against" >&2
  FAILED=1
fi

if [ "$FAILED" -eq 0 ]; then
  echo "== probes (each receipted; output kept as evidence) =="
  while IFS= read -r line; do
    NAME="${line%%::*}"; CMD="${line#*::}"
    NAME=$(printf '%s' "$NAME" | sed 's/^probe:[[:space:]]*//; s/[[:space:]]*$//')
    printf -- '-- probe: %s\n' "$NAME"
    RECEIPT_LINE=$("$D/receipt.sh" bash -c "$CMD"); rc=$?
    RID=${RECEIPT_LINE%% *}
    # The probe's real output is the receipt's log — copy it out as the evidence
    # artifact so a human can read proof without walking the chain.
    cp "$H/receipts/$RID.log" "$PROOF/$NAME.out" 2>/dev/null \
      || printf '%s\n' "$RECEIPT_LINE" > "$PROOF/$NAME.out"
    evidence output "$NAME" "$CMD" "$rc"
    if [ "$rc" -eq 0 ]; then
      echo "   $NAME: GREEN ($RID)"
    else
      echo "   $NAME: RED ($RID — see $PROOF/$NAME.out)"; FAILED=1
    fi
  done < <(grep -E '^probe:' "$CONF")

  while IFS= read -r line; do
    KIND="${line%%:*}"; line="${line#*:}"
    NAME="${line%%::*}"; CMD="${line#*::}"
    NAME=$(printf '%s' "$NAME" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    CMD=$(printf '%s' "$CMD" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    if [ "$KIND" = link ]; then evidence link "$NAME" "$CMD" 0; continue; fi
    printf -- '-- %s: %s\n' "$KIND" "$NAME"
    # Only what this command leaves counts, never an earlier attempt's file.
    for suffix in png jpg jpeg webp gif mp4 mov webm; do rm -f "$PROOF/$NAME.$suffix"; done
    RECEIPT_LINE=$(PROOF_FILE="$PROOF/$NAME" "$D/receipt.sh" bash -c "$CMD"); rc=$?
    RID=${RECEIPT_LINE%% *}
    if [ "$rc" -eq 0 ] && FILE=$(python3 "$D/proof_record.py" capture "$PROOF" "$KIND" "$NAME"); then
      echo "   $NAME: GREEN ($RID, $FILE)"
    else
      echo "   $NAME: RED ($RID)"; FAILED=1; rc=1
    fi
    evidence "$KIND" "$NAME" "$CMD" "$rc"
  done < <(grep -E '^(picture|video|link):' "$CONF")

  if [ -n "$COMMIT" ]; then
    echo "== record and keep (before teardown) =="
    # A command that moved the checkout, or edited it, made evidence of something else.
    if [ "$(python3 "$D/proof_record.py" version --tracked-only "$H" "$ROOT")" != "$COMMIT" ]; then
      echo "   the checkout is no longer at $COMMIT: no record" >&2; FAILED=1
    elif ! KEPT=$(python3 "$D/proof_record.py" write "$PROOF" "$CONF" "$RUN" "$COMMIT" \
        < "$EVIDENCE"); then
      FAILED=1
    elif PROOF_KEPT_AT="$KEPT" PROOF_COMMIT="$COMMIT" PROOF_RUN="$RUN" PROOF_HARNESS="$D" \
        "$D/receipt.sh" bash -c "$(conf_one keep)"; then
      echo "   kept at $KEPT"
    else
      # The record says where the proof is. When it isn't there, there is no record.
      rm -f "$PROOF/proof.json"
      echo "   keep failed: the proof is not at $KEPT" >&2; FAILED=1
    fi
  fi
fi

if [ -n "$TEARDOWN" ]; then
  echo "== teardown (always) =="
  "$D/receipt.sh" bash -c "$TEARDOWN" || { echo "   teardown failed"; FAILED=1; }
fi

python3 - "$PROOF" "$RUN" "$ACCESS" "$FAILED" <<'PY'
import json, sys, datetime, pathlib
proof, run, access, failed = sys.argv[1:5]
p = pathlib.Path(proof)
outs = sorted(f.name for f in p.glob("*.out"))
body = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "run": run, "verdict": "RED" if int(failed) else "GREEN",
        "access": access or "(none declared)", "evidence": outs}
(p / "summary.json").write_text(json.dumps(body, indent=2))
print(f"proof verdict: {body['verdict']} — evidence: {', '.join(outs) or '(none)'}")
print(f"access instructions: {body['access']}")
PY
exit $FAILED
