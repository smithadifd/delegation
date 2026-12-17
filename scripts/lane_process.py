#!/usr/bin/env python3
"""Record process identities for a confined command and stop verified identities."""
import argparse
import contextlib
import ctypes
import fcntl
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import time


# After the leader exits, a failed process snapshot is usually a descendant
# exiting mid-scan. Scan again a few times before giving up, so a live
# descendant gets recorded. The first failed scan counts as attempt one.
EXIT_SNAPSHOT_ATTEMPTS = 3
EXIT_SNAPSHOT_BACKOFF = 0.05

# Exit statuses of the "unverified" mode, and the values unverified() returns.
# They avoid 1 (an ordinary crash) and 2 (argparse usage errors), so a caller
# can tell the three answers apart from a failed run of the command itself.
UNVERIFIED_CLEAN = 0       # record read; no incomplete post-exit snapshot
UNVERIFIED_FLAGGED = 10    # record finalised with descendants unverified
UNVERIFIED_UNREADABLE = 11  # record missing, unreadable or malformed


class ProcessStatUnavailable(OSError):
    def __init__(self, pid):
        super().__init__(f"recorded process stat unavailable: {pid}")
        self.pid = pid


def read_pidinfo(lib, info_type, pid):
    """Read one pid's info. A short read usually means the process exited
    between listing it and reading it: return None for a pid that no longer
    exists. A pid that still exists is read once more; a second short read
    fails by name rather than silently dropping a live process."""
    for attempt in (1, 2):
        info = info_type()
        if lib.proc_pidinfo(pid, 3, 0, ctypes.byref(info),
                            ctypes.sizeof(info)) == ctypes.sizeof(info):
            return info
        try:
            os.getpgid(pid)
        except ProcessLookupError:
            return None
    raise OSError(f"incomplete process snapshot at pid {pid}")


# sysctl name of one pid's entry in the kernel process table (the table ps
# reads), and sizeof(struct kinfo_proc) on 64-bit macOS. The entry starts with
# kp_proc.p_starttime, a struct timeval (64-bit seconds, 32-bit microseconds);
# kp_proc.p_pid sits at byte 40.
CTL_KERN, KERN_PROC, KERN_PROC_PID = 1, 14, 1
KINFO_PROC_SIZE = 648


def kernel_start_time(pid):
    """The pid's start time from the kernel process table, in the form
    processes() records ("<sec>.<usec>"), or None when it cannot be read. This
    table also answers for a protected process whose proc_pidinfo read comes
    back short."""
    libc = ctypes.CDLL("/usr/lib/libc.dylib")
    libc.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                            ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
    libc.sysctl.restype = ctypes.c_int
    name = (ctypes.c_int * 4)(CTL_KERN, KERN_PROC, KERN_PROC_PID, pid)
    entry = ctypes.create_string_buffer(KINFO_PROC_SIZE)
    size = ctypes.c_size_t(KINFO_PROC_SIZE)
    if (libc.sysctl(name, 4, entry, ctypes.byref(size), None, 0) != 0
            or size.value != KINFO_PROC_SIZE
            or struct.unpack_from("=i", entry, 40)[0] != pid):
        return None
    seconds, microseconds = struct.unpack_from("=qi", entry, 0)
    return f"{seconds}.{microseconds}"


def processes(proc_root=Path("/proc"), *, pgid=None, members=()):
    if sys.platform == "darwin":
        class Info(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint32) for name in
                        ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid",
                         "ruid", "rgid", "svuid", "svgid", "reserved")]
            _fields_ += [("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)]
            _fields_ += [(name, ctypes.c_uint32) for name in
                         ("nfiles", "pgid", "pjobc", "tdev", "tpgid")]
            _fields_ += [("nice", ctypes.c_int32), ("start_sec", ctypes.c_uint64),
                         ("start_usec", ctypes.c_uint64)]
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        lib.proc_listpids.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        lib.proc_listpids.restype = ctypes.c_int
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                     ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidinfo.restype = ctypes.c_int
        query = (2, pgid) if pgid is not None else (4, os.getuid())
        size = lib.proc_listpids(*query, None, 0)
        if size < 0 or (pgid is None and size == 0):
            raise OSError("process list size unavailable")
        pids = (ctypes.c_int * (size // 4 + 256))()
        used = lib.proc_listpids(*query, pids, ctypes.sizeof(pids))
        if used < 0 or used > ctypes.sizeof(pids) or (pgid is None and used == 0):
            raise OSError("process list unavailable")
        rows = {}
        listed = set(pids[:used // 4])
        recorded = members if isinstance(members, dict) else {}
        selected = listed | {int(pid) for pid in members}
        for pid in selected:
            if pid <= 0:
                continue
            try:
                os.getpgid(pid)
            except ProcessLookupError:
                continue
            # A recorded member that is no longer in the group may have exited
            # and had its pid given to another process. Skip it as not ours
            # only when its current start time proves that; a short read alone
            # proves nothing, so it stays fatal.
            started = recorded.get(str(pid)) if pid not in listed else None
            try:
                info = read_pidinfo(lib, Info, pid)
            except OSError:
                if started is not None and kernel_start_time(pid) not in (None, started):
                    continue
                raise
            if info is None:
                continue
            if started is not None and f"{info.start_sec}.{info.start_usec}" != started:
                continue
            rows[pid] = (info.pgid, "Z" if info.status == 5 else "S",
                         f"{info.start_sec}.{info.start_usec}")
        return rows
    rows = {}
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text().rsplit(") ", 1)[1].split()
            int(stat[19])
            rows[int(entry.name)] = (int(stat[2]), stat[0], stat[19])
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as error:
            if entry.name in members:
                raise ProcessStatUnavailable(int(entry.name)) from error
            continue
        except (IndexError, ValueError):
            if entry.name in members:
                raise ProcessStatUnavailable(int(entry.name))
            continue
    return rows


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            previous = read_record(path)
            same = (previous["pid"] == data["pid"]
                    and data["members"].get(str(data["pid"])) is not None
                    and previous["members"].get(str(data["pid"]))
                    == data["members"].get(str(data["pid"])))
            if not same:
                current = processes(pgid=previous["pgid"], members=previous["members"])
                active = any(pgid == previous["pgid"] and state != "Z"
                             for pgid, state, _ in current.values())
                active |= bool(identities(previous, current)[0])
                if active:
                    raise FileExistsError(f"identity already active: {path}")
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
            json.dump(data, file)
            temp = file.name
        try:
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


def record_path(scratch, id, kind, round):
    return Path(scratch) / "lane-processes" / f"{id}-{kind}-r{round}.json"


def unverified(path):
    """Classify the record: UNVERIFIED_FLAGGED when it was finalised after an
    incomplete post-exit snapshot, UNVERIFIED_CLEAN when it was read and is not,
    UNVERIFIED_UNREADABLE when it cannot be read or is not a complete
    identity record (the same rules read_record applies). A record without a
    "finalised" key is clean; with the key it must be a dict whose "snapshot"
    is exactly "incomplete" (flagged) or "complete" (clean), else unreadable."""
    try:
        data = read_record(Path(path))
    except (OSError, ValueError):
        return UNVERIFIED_UNREADABLE
    if "finalised" not in data:
        return UNVERIFIED_CLEAN
    marker = data["finalised"]
    snapshot = marker.get("snapshot") if isinstance(marker, dict) else None
    if snapshot == "incomplete":
        return UNVERIFIED_FLAGGED
    if snapshot == "complete":
        return UNVERIFIED_CLEAN
    return UNVERIFIED_UNREADABLE


def snapshot_after_exit(pgid, members):
    """Retry the snapshot once the leader has exited; None when every retry fails."""
    for _ in range(EXIT_SNAPSHOT_ATTEMPTS - 1):
        time.sleep(EXIT_SNAPSHOT_BACKOFF)
        try:
            return processes(pgid=pgid, members=members)
        except OSError:
            continue
    return None


def observe_exit(child):
    """The leader's exit status once it has exited, else None, without reaping
    it: the unreaped leader keeps its pid, and so the group id, ours until the
    watcher is done. A child that is not ours to wait on (a stand-in in tests)
    falls back to poll()."""
    try:
        info = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return child.poll()
    if info is None:
        return None
    return info.si_status if info.si_code == os.CLD_EXITED else -info.si_status


def terminate_lane(child, path):
    """Called when the watcher fails while the lane may still run: kill the
    lane's process group, then release the identity the same way lane-stop
    does, so no orphan keeps the identity active."""
    # The watcher reaps the leader only after its last save, so a leader that
    # is still unreaped (returncode unset) proves the pid, and so the group id,
    # cannot have been reused and is still ours. Never signal a group without
    # that proof.
    if child.returncode is None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        with contextlib.redirect_stdout(sys.stderr):
            stop(path, 2.0)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"lane_process: could not verify the lane stopped: {error}", file=sys.stderr)
    child.wait()


def run(args):
    with open(args.output, "w") as output, open(os.devnull) as input_file:
        ready, release = os.pipe()
        try:
            child = subprocess.Popen([sys.executable, "-I", __file__, "_gated", str(ready),
                                      *args.command], stdin=input_file, stdout=output,
                                     stderr=subprocess.STDOUT, start_new_session=True,
                                     pass_fds=(ready,))
        finally:
            os.close(ready)
        data = {"id": args.id, "kind": args.kind, "round": args.round,
                "pid": child.pid, "pgid": child.pid, "members": {}}
        path = record_path(args.scratch, args.id, args.kind, args.round)
        try:
            # The command cannot spawn descendants until its leader is recorded.
            while str(child.pid) not in data["members"] and child.poll() is None:
                current = processes(pgid=child.pid, members=data["members"])
                if child.pid in current and current[child.pid][0] == child.pid:
                    data["members"][str(child.pid)] = current[child.pid][2]
                else:
                    time.sleep(0.001)
            save(path, data)
            os.write(release, b"1")
        except BaseException:
            os.close(release)
            child.wait()
            raise
        else:
            os.close(release)
        try:
            watch(child, data, path)
        except BaseException:
            terminate_lane(child, path)
            raise
        # Reap only now, after the last save: failure cleanup above needs the
        # unreaped leader as proof that it still owns the group.
        child.poll()
        return child.returncode


def watch(child, data, path):
    while True:
        code = observe_exit(child)
        exited = code is not None
        try:
            current = processes(pgid=child.pid, members=data["members"])
        except OSError:
            # While the leader may still run, an unverifiable group stays fatal.
            # Once it has exited its status is known, so retry the scan: a
            # descendant that appeared since the last good scan is only
            # recorded by a good one.
            code = observe_exit(child)
            if code is None:
                raise
            current = snapshot_after_exit(child.pid, data["members"])
            if current is None:
                # Every retry failed. Keep the true exit status and the
                # members recorded so far; the "finalised" marker tells a
                # reader of the record that the last scan was incomplete,
                # and lane-launch reports the descendants as unverified.
                data["finalised"] = {"returncode": code,
                                     "snapshot": "incomplete"}
                save(path, data)
                print(f"lane_process: process snapshot incomplete after exit of {child.pid}; "
                      "descendants unverified", file=sys.stderr)
                break
            exited = True
        for pid, (pgid, state, started) in current.items():
            if pgid == child.pid and not state.startswith("Z"):
                data["members"][str(pid)] = started
        save(path, data)
        if exited:
            break
        time.sleep(0.05)


def identities(data, current):
    recorded = {int(pid): started for pid, started in data["members"].items()}
    matched = {pid for pid, started in recorded.items()
               if pid in current and current[pid][1] != "Z"
               and current[pid][2] == started}
    unrecorded = {pid: started for pid, (pgid, state, started) in current.items()
                  if pgid == data["pgid"] and state != "Z"
                  and pid not in matched}
    return sorted(matched), unrecorded


def verified(data):
    return identities(data, processes(pgid=data["pgid"], members=data["members"]))[0]


def stop(path, deadline, data=None):
    if data is None:
        data = read_record(path)
    label = f'{data["id"]}:{data["kind"]}:r{data["round"]}'
    group, unrecorded = identities(data, processes(pgid=data["pgid"], members=data["members"]))
    observed = dict(unrecorded)
    if not group and not observed:
        print(f"{label} already-gone")
        return True
    for sig in (signal.SIGTERM, signal.SIGKILL):
        data = read_record(path)
        snapshot = processes(pgid=data["pgid"], members=data["members"])
        group, unrecorded = identities(data, snapshot)
        observed.update(unrecorded)
        for pid in sorted(group, key=lambda pid: pid == data["pgid"]):
            # Recheck immediately before signalling a potentially reused pid.
            if processes(pgid=data["pgid"], members=data["members"]).get(pid) != snapshot[pid]:
                continue
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        until = time.monotonic() + deadline
        while True:
            data = read_record(path)
            group, unrecorded = identities(data, processes(pgid=data["pgid"], members=data["members"]))
            observed.update(unrecorded)
            if not group:
                break
            if time.monotonic() >= until:
                break
            time.sleep(0.05)
        if not group:
            break
    snapshot = processes(pgid=data["pgid"], members=data["members"])
    group, unrecorded = identities(read_record(path), snapshot)
    observed.update(unrecorded)
    survivors = sorted(set(group) | {pid for pid, started in observed.items()
                                     if pid in snapshot and snapshot[pid][1] != "Z"
                                     and snapshot[pid][2] == started})
    if survivors:
        print(f'{label} SURVIVED {" ".join(map(str, survivors))}')
        return False
    print(f"{label} stopped")
    return True


def read_record(path):
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or not all(key in data for key in
                                             ("id", "kind", "round", "pid", "pgid", "members")):
        raise ValueError("missing identity")
    if (not isinstance(data["pgid"], int) or not isinstance(data["members"], dict)
            or not data["members"]):
        raise ValueError("invalid identity")
    return data


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "_gated":
        fd = int(sys.argv[2])
        allowed = os.read(fd, 1)
        os.close(fd)
        if allowed != b"1":
            return 1
        os.execvp(sys.argv[3], sys.argv[3:])
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    launch = modes.add_parser("run")
    launch.add_argument("--scratch", required=True)
    launch.add_argument("--id", required=True)
    launch.add_argument("--kind", required=True)
    launch.add_argument("--round", required=True)
    launch.add_argument("--output", required=True)
    launch.add_argument("command", nargs=argparse.REMAINDER)
    check = modes.add_parser("unverified")
    check.add_argument("--scratch", required=True)
    check.add_argument("--id", required=True)
    check.add_argument("--kind", required=True)
    check.add_argument("--round", required=True)
    halt = modes.add_parser("stop")
    halt.add_argument("--scratch", required=True)
    halt.add_argument("--all", action="store_true")
    halt.add_argument("--wait", type=float, default=2.0)
    halt.add_argument("ids", nargs="*")
    args = parser.parse_args()
    if args.mode == "run":
        if args.command and args.command[0] == "--":
            args.command.pop(0)
        return run(args)
    if args.mode == "unverified":
        return unverified(record_path(args.scratch, args.id, args.kind, args.round))
    if args.wait <= 0 or (not args.all and not args.ids) or (args.all and args.ids):
        halt.error("provide identities or --all and a positive wait")
    directory = Path(args.scratch) / "lane-processes"
    paths = sorted(directory.glob("*.json"))
    selected = []
    corrupt = False
    found = set()
    absent = set()
    for path in paths:
        try:
            data = read_record(path)
        except (OSError, ValueError, TypeError, KeyError):
            print(f"{path} CORRUPT")
            corrupt = True
            continue
        label = f'{data["id"]}:{data["kind"]}:r{data["round"]}'
        if args.all or data["id"] in args.ids or label in args.ids:
            selected.append((path, data))
            found.update((data["id"], label))
    if not args.all:
        absent = set(args.ids) - found
        if absent:
            print("unknown identity: " + ", ".join(sorted(absent)), file=sys.stderr)
    results = []
    for path, data in selected:
        try:
            results.append(stop(path, args.wait, data))
        except ProcessStatUnavailable as error:
            print(f'{data["id"]}:{data["kind"]}:r{data["round"]} SURVIVED {error.pid}')
            results.append(False)
        except OSError as error:
            print(f'{data["id"]}:{data["kind"]}:r{data["round"]} unverified')
            print(error, file=sys.stderr)
            results.append(False)
        except (ValueError, TypeError, KeyError):
            print(f"{path} CORRUPT")
            corrupt = True
    return 0 if not corrupt and not absent and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
