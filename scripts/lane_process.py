#!/usr/bin/env python3
"""Record process identities for a confined command and stop verified identities."""
import argparse
import contextlib
import ctypes
import fcntl
import json
import os
from pathlib import Path
import re
import stat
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


def identity(info):
    return f"{info.st_dev}:{info.st_ino}"


def check(condition, path):
    if not condition:
        raise OSError(f"unsafe or changed capture: {path}")


@contextlib.contextmanager
def capture_parent(path, create=False):
    """Walk from the root without following user-controlled directory links."""
    parent = Path(os.path.abspath(path)).parent
    check(".." not in Path(path).parts, path)
    if sys.platform == "darwin" and parent.parts[1:2] in (("tmp",), ("var",)):
        parent = Path("/private").joinpath(*parent.parts[1:])
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in parent.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, 0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            check(not info.st_mode & 0o002 or info.st_mode & stat.S_ISVTX, parent)
        info = os.fstat(fd)
        check(info.st_uid == os.geteuid() and not info.st_mode & 0o022, parent)
        check(os.path.samestat(info, os.stat(Path(path).parent)), parent)
        yield fd
        check(os.path.samestat(info, os.stat(Path(path).parent)), parent)
    finally:
        os.close(fd)


def regular(info, name, expected=None):
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
          and (expected is None or identity(info) == expected), name)
    return identity(info)


def file_id(folder, name, expected=None):
    return regular(os.stat(name, dir_fd=folder, follow_symlinks=False), name, expected)


def occupied(folder, name):
    try:
        file_id(folder, name)
    except FileNotFoundError:
        return False
    return True


def vacant(folder, *names):
    for name in names:
        check(not occupied(folder, name), name)


def exclusive(folder, name):
    return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)


def move_once(src, name, dst, target, expected):
    """Kernel no-replace only. Never emulate with a link or copy."""
    file_id(src, name, expected)
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, flag = getattr(libc, "renameatx_np", None), 4  # RENAME_EXCL
    else:
        rename, flag = getattr(libc, "renameat2", None), 1  # RENAME_NOREPLACE
    check(rename is not None, target)
    if rename(src, os.fsencode(name), dst, os.fsencode(target), flag):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target)
    file_id(dst, target, expected)
    os.fsync(dst)
    if src != dst:
        os.fsync(src)


def stream_names(stem):
    yield stem + ".events.jsonl"
    for ordinal in (1, 2):
        yield f"{stem}.events.attempt-{ordinal}.jsonl"
        yield f"{stem}.events.jsonl.attempt-{ordinal}"


def reserve_result(path, suffix, exact, done, *, preview):
    check(not any(c in path for c in "\r\n") and not path.endswith("/"), path)
    base = Path(path).name.removesuffix(".json")
    ext = ".json" if path.endswith(".json") else ""
    with capture_parent(path, create=not preview) as parent:
        occupied(parent, Path(done).name)
        number = 0
        while True:
            stem = base if not number else f"{base}.rerun-{number}"
            result = stem + ext
            marker = stem + ".capture"
            names = (result, result + ".refusal.txt", marker, stem + ".output.md",
                     stem + suffix, stem + ".omp-config.yml", *stream_names(stem))
            check(Path(done).name not in names, done)
            held = False
            for name in names:
                held |= occupied(parent, name)
            if not held:
                break
            check(exact == "0", result)
            number += 1
        if preview:
            print(os.path.join(os.path.dirname(path), result))
            return
        with os.fdopen(exclusive(parent, marker), "wb") as handle:
            token = identity(os.fstat(parent)) + "," + identity(os.fstat(handle.fileno()))
        vacant(parent, *(name for name in names if name != marker))
    print(token)


def verify_reservation(parent, stem, token):
    directory, marker = token.split(",")
    check(identity(os.fstat(parent)) == directory, stem)
    file_id(parent, stem + ".capture", marker)


def config_file(action, path, token, stem, expected=None):
    with capture_parent(path) as parent:
        verify_reservation(parent, Path(stem).name, token)
        name = Path(path).name
        if action == "config":
            with os.fdopen(exclusive(parent, name), "wb") as handle:
                handle.write(sys.stdin.buffer.read())
                found = identity(os.fstat(handle.fileno()))
            print(file_id(parent, name, found))
        else:
            file_id(parent, name, expected)
            os.unlink(name, dir_fd=parent)


@contextlib.contextmanager
def launch_output(args):
    if not getattr(args, "reservation", None):
        with open(args.output, "w") as handle:
            yield handle
        return
    name = Path(args.output).name
    stem = name.removesuffix(".events.jsonl")
    with capture_parent(args.output) as parent:
        verify_reservation(parent, stem, args.reservation)
        result = Path(args.result).name
        vacant(parent, result, result + ".refusal.txt", stem + ".output.md")
        vacant(parent, *list(stream_names(stem))[1:])
        if args.previous:
            move_once(parent, name, parent, stem + ".events.attempt-1.jsonl", args.previous)
        with os.fdopen(exclusive(parent, name), "wb") as handle:
            found = regular(os.fstat(handle.fileno()), name)
            yield handle
            os.fsync(handle.fileno())
        verify_reservation(parent, stem, args.reservation)
        file_id(parent, name, found)
        os.fsync(parent)
    # stdout is a private channel to the launcher, never the child's stdout.
    print(found)


PAIR = re.compile(rb"raw=([0-9]+:[0-9]+) err=([0-9]+:[0-9]+)\n")


@contextlib.contextmanager
def attempt_dir(parent, name):
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
    try:
        info = os.fstat(fd)
        check(info.st_uid == os.geteuid() and not info.st_mode & 0o022, name)
        yield fd
        check(os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False)), name)
    finally:
        os.close(fd)


def read_pair(folder):
    fd = os.open("id", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
    with os.fdopen(fd, "rb") as handle:
        regular(os.fstat(fd), "id")
        match = PAIR.fullmatch(handle.read(128))
        check(match, "id")
        return tuple(part.decode("ascii") for part in match.groups())


def retire_pair(parent, stem, mode):
    prefix = stem + ".q"
    names = {name for name in os.listdir(parent) if name.startswith(prefix)}
    raw, err = stem + ".events.jsonl", stem + ".err"
    if mode == "fresh":
        check(not names, stem)
        vacant(parent, raw, err)
        return 1
    check(mode == "stale" and names, stem)
    for n in range(1, len(names) + 1):
        name = prefix + str(n)
        check(name in names, name)
        with attempt_dir(parent, name) as folder:
            raw_id, err_id = read_pair(folder)
            if n != len(names):
                check(set(os.listdir(folder)) == {"events.jsonl", "stderr", "id"}, name)
                file_id(folder, "events.jsonl", raw_id)
                file_id(folder, "stderr", err_id)
                continue
            check(os.listdir(folder) == ["id"], name)
            file_id(parent, raw, raw_id)
            file_id(parent, err, err_id)
            vacant(parent, stem + ".json", stem + ".output.md")
            move_once(parent, err, folder, "stderr", err_id)
            move_once(parent, raw, folder, "events.jsonl", raw_id)
    return len(names) + 1


def queue_exec(out, mode, command):
    os.setsid()
    stem = Path(out).name
    raw, err = stem + ".events.jsonl", stem + ".err"
    with capture_parent(out) as parent:
        vacant(parent, stem + ".json", stem + ".output.md", stem + ".json.refusal.txt")
        number = retire_pair(parent, stem, mode)
        name = f"{stem}.q{number}"
        os.mkdir(name, 0o700, dir_fd=parent)
        os.fsync(parent)
        with attempt_dir(parent, name) as folder:
            stdout = exclusive(parent, raw)
            stderr = exclusive(parent, err)
            pair = (regular(os.fstat(stdout), raw), regular(os.fstat(stderr), err))
            with os.fdopen(exclusive(folder, "id"), "wb") as handle:
                handle.write(("raw=%s err=%s\n" % pair).encode("ascii"))
                os.fsync(handle.fileno())
            os.fsync(folder)
            os.fsync(parent)
            check(read_pair(folder) == pair, name)
            file_id(parent, raw, pair[0])
            file_id(parent, err, pair[1])
            vacant(parent, stem + ".json", stem + ".output.md")
            print(number, identity(os.fstat(parent)), *pair, flush=True)
    os.dup2(stdout, 1)
    os.dup2(stderr, 2)
    os.close(stdout)
    os.close(stderr)
    os.execvp(command[0], command)


def verify_capture(parent, stem, token):
    if token.startswith("queue:"):
        number, directory, raw, err = token[6:].split()
        check(identity(os.fstat(parent)) == directory and re.fullmatch("[1-9][0-9]*", number), stem)
        with attempt_dir(parent, f"{stem}.q{number}") as folder:
            check(read_pair(folder) == (raw, err), stem)
        file_id(parent, stem + ".err", err)
    else:
        reservation, raw = token.split()
        verify_reservation(parent, stem, reservation)
    file_id(parent, stem + ".events.jsonl", raw)
    return raw


def publish_result(helper, token, argv):
    """Stage only derived outputs. The result is the last exclusive rename."""
    raw, result, output = (Path(argv[argv.index(flag) + 1]) for flag in ("--raw", "--result", "--output"))
    stem = raw.name.removesuffix(".events.jsonl")
    sidecar = result.name + ".refusal.txt"
    with capture_parent(raw) as parent:
        expected = verify_capture(parent, stem, token)
        vacant(parent, result.name, output.name, sidecar)
        with tempfile.TemporaryDirectory(dir=raw.parent, prefix=".lane-result-") as tmp:
            dest = Path(tmp)
            for flag, path in (("--output", output), ("--result", result)):
                argv[argv.index(flag) + 1] = str(dest / path.name)
            # Use the same reader for success and veto/exhaustion. Pin each
            # open separately: failure extraction reads the stream twice.
            if os.path.samefile(helper, Path(__file__).with_name("lane_result.py")):
                import runpy
                reader = runpy.run_path(helper)
                args = reader["_parser"]().parse_args(argv)

                class BoundStream(type(raw)):
                    def open(self, mode="rb"):
                        fd = os.open(raw.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
                        stream = os.fdopen(fd, mode)
                        try:
                            regular(os.fstat(fd), raw.name, expected)
                        except OSError:
                            stream.close()
                            raise
                        return stream

                options = vars(args)
                for key in ("result", "output", "handback"):
                    options[key + "_path"] = options.pop(key)
                options.pop("raw")
                try:
                    reader["build_result"](raw_path=BoundStream(raw), **options)
                    rc = 0
                except reader["Refusal"] as exc:
                    rc = reader["_report_refusal"](exc, dest / sidecar)
                except UnicodeEncodeError:
                    # The captured JSON can escape text that has no UTF-8
                    # representation. Fail the result, then recheck the capture.
                    rc = 1
            else:
                rc = subprocess.call([sys.executable, "-I", "-B", helper, *argv])
            verify_capture(parent, stem, token)
            vacant(parent, result.name, output.name, sidecar)
            with attempt_dir(parent, dest.name) as stage:
                if rc:
                    if occupied(stage, sidecar):
                        move_once(stage, sidecar, parent, sidecar, file_id(stage, sidecar))
                    return rc
                envelope = dest / result.name
                document = json.loads(envelope.read_bytes())
                document["output_path"] = str(output)
                with envelope.open("w", encoding="utf-8") as handle:
                    json.dump(document, handle, sort_keys=True, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                for name in (output.name, result.name):
                    verify_capture(parent, stem, token)
                    move_once(stage, name, parent, name, file_id(stage, name))
    return 0


def run(args):
    with launch_output(args) as output, open(os.devnull) as input_file:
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
    if len(sys.argv) > 2 and sys.argv[1] in ("select", "reserve", "config", "cleanup-config", "queue", "verify", "publish", "substantive"):
        action, path, *rest = sys.argv[1:]
        try:
            if action == "select":
                try:
                    reserve_result(path, *rest, preview=True)
                except FileNotFoundError:
                    # A missing parent is created only after preflight.
                    print(path)
            elif action == "reserve":
                reserve_result(path, *rest, preview=False)
            elif action in ("config", "cleanup-config"):
                config_file(action, path, *rest)
            elif action == "queue":
                queue_exec(path, rest[0], rest[1:])
            elif action == "substantive":
                with capture_parent(path) as parent:
                    name = Path(path).name
                    expected = verify_capture(parent, name.removesuffix(".events.jsonl"), rest[0])
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    regular(os.fstat(fd), name, expected)
                    os.set_inheritable(fd, True)
                    os.execv(sys.executable, [sys.executable, "-I", "-B", rest[1],
                                              "--check-substantive-raw", f"/dev/fd/{fd}"])
            elif action == "verify":
                with capture_parent(path) as parent:
                    verify_capture(parent, Path(path).name, rest[0])
            else:
                return publish_result(path, rest[0], rest[1:])
        except (OSError, ValueError) as error:
            print(f"lane_capture_failed: {path}: {error}", file=sys.stderr)
            return 2
        return 0
    parser = argparse.ArgumentParser()
    modes = parser.add_subparsers(dest="mode", required=True)
    launch = modes.add_parser("run")
    launch.add_argument("--scratch", required=True)
    launch.add_argument("--id", required=True)
    launch.add_argument("--kind", required=True)
    launch.add_argument("--round", required=True)
    launch.add_argument("--output", required=True)
    launch.add_argument("--reservation")
    launch.add_argument("--result")
    launch.add_argument("--previous")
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
        if not args.reservation:
            return run(args)
        try:
            return run(args)
        except (OSError, ValueError) as error:
            print(f"lane_capture_failed: {args.output}: {error}", file=sys.stderr)
            return 2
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
