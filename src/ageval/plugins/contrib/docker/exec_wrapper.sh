state=${AGEVAL_STATE_DIR:-/tmp/.ageval-state}
mkdir -p "$state"
umask 000
# The python program below is a heredoc, so it must not inherit this stdin.
exec 3<&0
echo $$ > "$state/inflight.pid"
printf %s "${AGEVAL_EXEC_REQUEST-}" > "$state/inflight.request"
: > "$state/inflight.output"
: > "$state/inflight.stdout"
: > "$state/inflight.stderr"
finish() {
  status="$1"
  trap - EXIT INT TERM
  if [ "${child:-0}" != 0 ]; then
    kill "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  AGEVAL_EXEC_CODE="$status" python3 - "$state" <<'PY'
import json, os, sys
from pathlib import Path
state = Path(sys.argv[1])
code = int(os.environ.get("AGEVAL_EXEC_CODE", "1"))

def read(name: str) -> str:
    path = state / name
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")

payload = {
    "request_id": os.environ.get("AGEVAL_EXEC_REQUEST", ""),
    "exit_code": code,
    "stdout": read("inflight.stdout"),
    "stderr": read("inflight.stderr"),
}
tmp = state / f"last_exit.json.tmp.{os.getpid()}"
tmp.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
os.replace(tmp, state / "last_exit.json")
for name in ("inflight.pid", "inflight.request"):
    try:
        (state / name).unlink()
    except FileNotFoundError:
        pass
PY
  exit "$status"
}
trap 'finish $?' EXIT
trap 'finish 143' TERM
trap 'finish 130' INT
child=0
python3 -u - "$state" "$@" <<'PY' &
import os, signal, subprocess, sys, threading
from pathlib import Path
state = Path(sys.argv[1])
cmd = sys.argv[2:]
if not cmd:
    sys.exit(127)
proc = subprocess.Popen(
    cmd,
    stdin=3,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    bufsize=0,
    start_new_session=True,
)
out_f = (state / "inflight.stdout").open("ab")
err_f = (state / "inflight.stderr").open("ab")
both = (state / "inflight.output").open("ab")
lock = threading.Lock()

def pump(src, own, shared, mirror) -> None:
    fd = src.fileno()
    try:
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                return
            own.write(chunk)
            own.flush()
            mirror.write(chunk)
            mirror.flush()
            with lock:
                shared.write(chunk)
                shared.flush()
    finally:
        src.close()

def _stop(signum, _frame):
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
    raise SystemExit(128 + signum)

signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)
assert proc.stdout is not None and proc.stderr is not None
threads = (
    threading.Thread(target=pump, args=(proc.stdout, out_f, both, sys.stdout.buffer)),
    threading.Thread(target=pump, args=(proc.stderr, err_f, both, sys.stderr.buffer)),
)
for thread in threads:
    thread.start()
try:
    for thread in threads:
        thread.join()
    code = proc.wait()
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else 1
    raise
finally:
    out_f.close()
    err_f.close()
    both.close()
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait()
sys.exit(code if code >= 0 else 1)
PY
child=$!
wait "$child"
status=$?
finish "$status"
