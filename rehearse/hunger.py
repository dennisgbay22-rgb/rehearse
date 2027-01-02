"""What a program behind the wall may take of this computer. It can't change anything out there, but it could bring everything to a stop: with more programs
than the system can carry, with all of the memory, or with a file that fills the disk. Then the person couldn't even press Stop.

The system itself holds an ordinary account to a number of programs. For the rest, and for the root account, which the system holds to nothing, somebody
looks twenty times a second."""
from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

MB = 1 << 20
MOST = 3000  # programs and their threads at the same time. Large builds have a few hundred


def _numbers(path):
    with open(path, encoding="ascii", errors="replace") as f:
        return {k: int(v.split()[0]) for k, _, v in (x.partition(":") for x in f) if v.split() and v.split()[0].isdigit()}


def _container():
    """(left, altogether) in megabytes within the limit that a container around us has, or None. Control groups, the new kind and the old one."""
    found = None
    with open("/proc/self/cgroup", encoding="utf-8", errors="replace") as f:
        lines = [x.rstrip("\n").split(":", 2) for x in f]
    for _, kinds, path in (x for x in lines if len(x) == 3):
        if kinds and "memory" not in kinds.split(","):
            continue
        most, used, kept = ("memory.limit_in_bytes", "memory.usage_in_bytes", "total_inactive_file") if kinds else ("memory.max", "memory.current", "inactive_file")
        while True:
            at = ("/sys/fs/cgroup" + ("/memory" if kinds else "") + path).rstrip("/")
            try:
                with open(at + "/" + most, encoding="ascii") as f, open(at + "/" + used, encoding="ascii") as g:
                    limit, taken = int(f.read()) // MB, int(g.read()) // MB  # "max" is no number, and no limit
                with open(at + "/memory.stat", encoding="ascii") as f:
                    taken -= next((int(x.split()[1]) // MB for x in f if x.split()[0] == kept), 0)
                if limit < 1 << 30 and (found is None or limit - taken < found[0]):
                    found = (limit - taken, limit)
            except (OSError, ValueError, IndexError):
                pass
            if path in ("/", ""):
                break
            path = os.path.dirname(path)
    return found


def memory():
    """(left, altogether) in megabytes, or None where that can't be told."""
    try:
        if sys.platform == "darwin":
            left, size = ctypes.c_int(), ctypes.c_size_t(4)
            if ctypes.CDLL(None).sysctlbyname(b"kern.memorystatus_level", ctypes.byref(left), ctypes.byref(size), None, ctypes.c_size_t(0)):
                return None
            whole = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // MB
            return whole * left.value // 100, whole  # Apple says it in percent
        now = _numbers("/proc/meminfo")
        return min([(now["MemAvailable"] // 1024, now["MemTotal"] // 1024)] + [x for x in (_container(),) if x])
    except (OSError, KeyError, ValueError, AttributeError):
        return None


def programs():
    """How many programs and threads there are on this computer, or 0 where that can't be told quickly. On a Mac: how many programs."""
    try:
        if sys.platform == "darwin":
            return max(0, ctypes.CDLL(None).proc_listallpids(None, 0))
        with open("/proc/loadavg", encoding="ascii") as f:
            return int(f.read().split()[3].partition("/")[2])
    except (OSError, IndexError, ValueError, AttributeError):
        return 0


def _mine():
    """How many of them belong to this account."""
    if sys.platform == "darwin":
        try:
            return len(subprocess.run(["/bin/ps", "-x", "-o", "pid="], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10).stdout.split())
        except (OSError, subprocess.SubprocessError):
            return None
    n, me = 0, os.getuid()
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if os.stat("/proc/" + p).st_uid == me:
                    n += _numbers("/proc/%s/status" % p).get("Threads", 1)
            except OSError:
                continue
    return n


class _Family:
    """On a Mac, the programs of one run, wherever they have gone. A program can leave the group that it was started in, but not its wall: whoever may
    write to both of the run's own folders, and not to the one around them, belongs to this run, and nobody else on this computer does."""

    def __init__(self, group, folders):
        lib = ctypes.CDLL(None)
        self._all, self._in, self._about, self._may = lib.proc_listallpids, lib.proc_listpgrppids, lib.proc_pidinfo, lib.sandbox_check
        self._about.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        self._may.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]  # what follows these three is passed on in another way, and ctypes has to know
        self._group, self._folders = group, [os.path.realpath(p) for p in folders]
        self._others = {0, 1, os.getpid()}

    def _listed(self, ask, *of):
        room = (ctypes.c_int * (max(0, self._all(None, 0)) + 1000))()
        return set(room[:max(0, ask(*of, room, ctypes.sizeof(room)))])

    def _writes(self, pid, path):
        return self._may(pid, b"file-write-data", 0x40000001, ctypes.c_char_p(os.fsencode(path))) == 0  # about a path, and without a line in the system's log

    def _ours(self, pid):
        return self._may(pid, None, 0) == 1 and all(self._writes(pid, p) for p in self._folders) and not any(self._writes(pid, os.path.dirname(p)) for p in self._folders)

    def now(self):
        """{program: whether it is held still}, without those that have ended and only wait to be put away."""
        found = self._listed(self._in, self._group) if self._group else set()
        if self._folders:
            for pid in self._listed(self._all) - self._others - found:
                if self._ours(pid):
                    found.add(pid)
                else:
                    self._others.add(pid)  # nobody comes into a wall later on, so it needn't be asked again: this has to be quick
        about, out = (ctypes.c_uint32 * 16)(), {}
        for pid in found - {0, 1, os.getpid()}:
            if self._about(pid, 13, 0, ctypes.byref(about), ctypes.sizeof(about)) > 0 and about[3] != 5:  # the short story of it. 5: it has ended
                out[pid] = about[3] == 4
        return out


def _send(pids, what):
    for pid in pids:
        try:
            os.kill(pid, what)
        except OSError:
            pass


def end_all(group, folders=()):
    """End all that a run has started. On Linux the kernel does that at one stroke, with the run's namespace. A Mac goes through the programs one after the
    other, and one that is ended while it starts another still gets that done: programs that multiply are never caught up with, because each one that ends
    makes room for the next. So they are first held still, until no new one has come for a while, and ended only then.
    folders: the run's own two, where the wall is ours."""
    if sys.platform != "darwin":
        return
    try:
        family, until, ended = _Family(group, folders), time.monotonic() + 20, set()
        while time.monotonic() < until:
            now = family.now()
            if not now:
                return
            began = quiet = time.monotonic()
            while time.monotonic() < min(until, began + 3, quiet + 0.02 + len(now) / 2000):
                moving = [pid for pid, still in now.items() if not still and pid not in ended]
                if moving:
                    _send(moving, signal.SIGSTOP)
                    quiet = time.monotonic()
                time.sleep(0.002)
                now = family.now()
            _send(now, signal.SIGKILL)
            ended |= set(now)
            time.sleep(0.005)
    except (OSError, AttributeError, TypeError, ValueError):  # another Mac than those that are known: what everybody does has to do
        return


class Hunger:
    """One run. folder: where it writes. copies: in how many copies of it the same program runs at the same time. own: the two folders that only this
    run may write to, for end_all()."""

    def __init__(self, folder, copies=1, own=()):
        self.folder, self.own, self.why, self.most = folder, own, None, MOST * copies
        now = memory()
        self._memory = min(now[1] // 20, 500, max(now[0] // 2, 1)) if now else None
        self._disk = min(1024, max(self._free() // 2, 1))
        self._programs = programs()
        self._limit = None
        if os.getuid():
            import resource
            had, mine = resource.getrlimit(resource.RLIMIT_NPROC), _mine()
            if mine is not None:
                allowed = min([x for x in had if x != resource.RLIM_INFINITY], default=1 << 30)  # to this account: 2000 on a small Mac
                self.most = min(self.most, max((allowed - mine) // 2, 1))  # the other half stays for the person's own programs
                # a little more than what is looked for, so that it is ended there, and doesn't try for ever
                self._limit = (min(mine + self.most + min(200, self.most), allowed), had[1])

    def _free(self):
        try:
            return shutil.disk_usage(self.folder).free // MB
        except OSError:
            return 1 << 20

    def begin(self):
        """In the new program, before it is the one that was asked for. Everybody else on this computer goes before it."""
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if self._limit:
            try:
                resource.setrlimit(resource.RLIMIT_NPROC, self._limit)
            except (OSError, ValueError):
                pass
        try:
            os.nice(5)
        except OSError:
            pass

    def too_much(self):
        """Why it has to be stopped, or None."""
        if self._programs and programs() - self._programs > self.most:
            self.why = "It started more than %d programs at the same time, so it was stopped." % self.most
        elif self._memory and (memory() or (1 << 30,))[0] < self._memory:
            self.why = "It took nearly all of this computer's memory, so it was stopped."
        elif self._free() < self._disk:
            self.why = "It took nearly all of the room that is left on this computer's disk, so it was stopped."
        return self.why

    def watch(self, p, end):
        """For a program that somebody works with: look after it in the background, for as long as it runs."""
        def look():
            while p.poll() is None:
                if self.too_much():
                    end(p, self)
                    return
                time.sleep(0.05)
        threading.Thread(target=look, daemon=True, name="rehearse-hunger").start()
