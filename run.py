"""Supervise the unchanged PS5Upload Engine and the store in one container."""
import os
import signal
import subprocess
import sys
import time


def signal_group(child, signum):
    try:
        os.killpg(child.pid, signum)
        return True
    except ProcessLookupError:
        return False


def stop_child(child, grace):
    # Give the store a chance to persist interruption and cancel its own CLI.
    # Killing the group first also kills bdpan before that state is recorded.
    if child.poll() is None:
        try:
            child.terminate()
        except ProcessLookupError:
            pass
    try:
        child.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    # The parent can exit while an uninterruptible read-only query still runs.
    # Always reap its known session, even when poll() says the parent exited.
    signal_group(child, signal.SIGTERM)
    deadline = time.monotonic() + 1
    while signal_group(child, 0) and time.monotonic() < deadline:
        time.sleep(.05)
    if signal_group(child, 0):
        signal_group(child, signal.SIGKILL)
    try:
        child.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def stop_children(children):
    # Keep the installation engine alive until the store has finished closing.
    for name, grace in (("store", 12), ("engine", 2)):
        if name in children:
            stop_child(children[name], grace)


def main():
    commands = {
        "engine": [os.environ.get("ENGINE_BIN", "/usr/local/bin/ps5upload-engine")],
        "store": [sys.executable, "/app/server.py"],
    }
    children = {}
    stopping = False

    def shutdown(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        for name, command in commands.items():
            children[name] = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
        while not stopping:
            for name, child in children.items():
                if child.poll() is not None:
                    # Let Docker restart the entire unit. The persistent queue
                    # can then conservatively recover interrupted operations.
                    print(f"{name} exited ({child.returncode}); stopping container", flush=True)
                    stopping = True
                    break
            time.sleep(0.5)
    finally:
        stop_children(children)
        return 0 if all(c.returncode == 0 for c in children.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
