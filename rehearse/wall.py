"""A wall around a program, built by the operating system.

Behind it a program can change one folder, a copy of the workspace, and a home folder of its own that is thrown away. It reaches no
network, no other program and no service of this computer. It sees what programs need to run (the system's own folders, and
languages and tools in the person's home folder), and nothing else there: no keys, no documents, no other project.

On Linux the wall is Bubblewrap (`bwrap`, a small free program that Flatpak uses too), on macOS the sandbox that comes with it. Where there
is neither, no program is run at all: there is no way to run one "just without the wall".
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import selectors
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time

from .hunger import Hunger, end_all

KEPT = 1024 * 1024  # of a program's output: the beginning and, above all, the end

# what a program may read of the system
SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/opt", "/nix", "/gnu", "/snap", "/home/linuxbrew",
          "/var/lib/gems", "/var/cache/fontconfig", "/run/current-system")
# and what stays hidden there, in case this user can read it (root can)
HIDDEN = ("/etc/shadow", "/etc/shadow-", "/etc/gshadow", "/etc/gshadow-", "/etc/sudoers", "/etc/sudoers.d", "/etc/ssh", "/etc/ssl/private",
          "/etc/letsencrypt", "/etc/wireguard", "/etc/openvpn", "/etc/NetworkManager", "/etc/krb5.keytab", "/etc/docker", "/etc/kubernetes",
          "/etc/rancher", "/etc/environment", "/etc/environment.d", "/etc/netrc", "/etc/credstore", "/etc/credstore.encrypted",
          "/usr/local/var", "/home/linuxbrew/.linuxbrew/var")
# languages and tools that people keep in their home folder. Never a whole folder that can hold a key beside them
TOOLS = (".local/bin", ".local/lib", ".local/share/uv", ".local/share/pipx", ".local/share/pnpm", ".local/share/mise", ".local/share/fnm",
         ".local/share/virtualenvs", ".cache/uv", ".cache/pypoetry/virtualenvs", ".cache/ms-playwright", ".cache/puppeteer", ".cache/Cypress",
         ".cache/node", ".cache/yarn", ".cache/coursier", ".cache/bazelisk", ".pyenv", ".virtualenvs", ".rye", ".pixi", "miniconda3", "anaconda3",
         "miniforge3", "mambaforge", ".conda/envs", ".conda/pkgs", ".nvm", ".fnm", ".volta", ".bun", ".deno", ".n", ".nodenv", ".npm/_cacache",
         ".yarn/berry", ".asdf", ".rbenv", ".rvm", ".gem/ruby", ".cargo/bin", ".cargo/registry", ".cargo/git", ".rustup", "go/bin", "go/pkg", ".goenv",
         "sdk", ".sdkman", ".jenv", ".m2/repository", ".m2/wrapper", ".gradle/wrapper", ".gradle/caches", ".ivy2/cache", ".sbt/boot", ".ghcup",
         ".cabal/bin", ".stack/programs", ".opam", ".elan", ".julia", ".juliaup", ".mix", ".hex/packages", ".phpenv", ".composer/vendor",
         ".config/composer/vendor", ".dotnet", ".nuget/packages", ".pub-cache", "flutter", ".swiftly", ".linuxbrew", "Library/pnpm",
         "Library/Caches/ms-playwright", "Library/Python", "Library/Application Support/fnm")
PRIVATE = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".claude", ".rehearse", ".config", ".password-store", ".mozilla", ".thunderbird")
# what a program gets of this process's environment: where things are and which language, never a value that could be a key
PASSED = ("LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_COLLATE", "LC_MESSAGES", "LC_NUMERIC", "LC_TIME", "TZ", "USER", "LOGNAME", "VIRTUAL_ENV",
          "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "PYENV_ROOT", "PYENV_VERSION", "NVM_DIR", "NVM_BIN", "FNM_DIR", "VOLTA_HOME", "BUN_INSTALL", "DENO_DIR",
          "NODE_PATH", "RBENV_ROOT", "GEM_HOME", "GEM_PATH", "CARGO_HOME", "RUSTUP_HOME", "GOROOT", "GOPATH", "JAVA_HOME", "JDK_HOME", "SDKMAN_DIR",
          "MAVEN_HOME", "GRADLE_HOME", "KOTLIN_HOME", "SCALA_HOME", "DOTNET_ROOT", "PUB_CACHE", "ANDROID_HOME", "ANDROID_SDK_ROOT", "ASDF_DIR",
          "ASDF_DATA_DIR", "MISE_DATA_DIR", "PNPM_HOME", "HOMEBREW_PREFIX", "HOMEBREW_CELLAR", "HOMEBREW_REPOSITORY", "SDKROOT", "DEVELOPER_DIR")


# whom a company's own network is signed by: public by nature, wherever it is kept
CERTIFICATES = ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "PIP_CERT", "CARGO_HTTP_CAINFO", "GIT_SSL_CAINFO")


class NoWall(Exception):
    """Why no program can be walled off here, and what a person can do about it."""


class Ran:
    """What a program did: how it ended, what it printed, and how long it took."""

    def __init__(self, code, output, seconds, late=False, stopped=False):
        self.code, self.output, self.seconds, self.late, self.stopped = code, output, seconds, late, stopped
        self.hungry = None  # why it was stopped, if it took too much of this computer (hunger.py)
        self.said, self.refused_why, self.drawn = [], None, None  # what another wall says about it (walls.py), why nothing of it may be kept, which fork counts


# where there is a wall

def system():
    return "linux" if sys.platform.startswith("linux") else "macos" if sys.platform == "darwin" else ""


_known = {}


def problem():
    """Why there is no wall here, in words for a person, or None. It is tried out once, with a program that does nothing."""
    if "problem" not in _known:
        try:
            _known["problem"] = _try()
        except NoWall as e:
            _known["problem"] = str(e)
    return _known["problem"]


def _try():
    where = system()
    if not where:
        raise NoWall("Programs and tests can't run in a rehearsal on Windows yet. In WSL (Windows Subsystem for Linux) they can.")
    if where == "linux" and not shutil.which("bwrap"):
        raise NoWall("To run programs and tests in a rehearsal, this computer needs Bubblewrap, a small free program that walls them off. "
                     "Install it with `sudo apt install bubblewrap` (or dnf, pacman, zypper or apk, whichever this Linux has).")
    if where == "macos" and not os.path.exists(SEATBELT):
        raise NoWall("Programs and tests can't run in a rehearsal here: %s, which walls them off, is missing." % SEATBELT)
    folder = tempfile.mkdtemp(prefix="rehearse-wall-")
    try:
        for name in ("copy", "home"):
            os.mkdir(os.path.join(folder, name))
        ran = run("true", os.path.join(folder, "copy"), os.path.join(folder, "home"), "/rehearsal", seconds=20)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if ran.code == 0:
        return None
    said = ran.output.decode("utf-8", "replace").strip()
    if where == "linux" and re.search(r"uid map|user namespace|new namespace|RTM_NEWADDR", said, re.I):
        raise NoWall("Bubblewrap is there, but this Linux doesn't let it build its wall (%s). On Ubuntu 24.04 and newer, that takes a permission "
                     "for it: https://github.com/dennisgbay22-rgb/rehearse#programs-and-tests" % said.split("\n")[0][:200])
    raise NoWall("The wall around programs can't be built here (%s). Inside another container that is often so." % (said.split("\n")[0][:200] or
                                                                                                                  "it ended with %s" % ran.code))


# what a program gets to see

def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def tools(home, environ=None):
    """The folders with languages and tools in the person's home folder, as real paths."""
    env = os.environ if environ is None else environ
    found = [os.path.join(home, t) for t in TOOLS]

    def private(p):  # folders whose neighbours are keys and settings, whatever a program there needs
        return p == home or os.path.relpath(p, home).split("/")[0] in PRIVATE
    for p in (env.get("PATH") or "").split(":"):
        p = os.path.normpath(p) if p.startswith("/") else ""
        if not p or not inside(p, home) or private(p):
            continue
        found.append(p)
        above = os.path.dirname(p)
        if os.path.basename(p) == "bin" and above != home and above != os.path.join(home, ".local") and any(
                os.path.exists(os.path.join(above, x)) for x in ("pyvenv.cfg", "conda-meta", "lib", "libexec", "share", "include")):
            found.append(above)  # a language or tool with a folder of its own, such as ~/tools/jdk-21
    for name in PASSED:
        p = os.path.normpath(env.get(name) or "")
        if p.startswith("/") and inside(p, home) and not private(p) and os.path.basename(p) not in (".cargo", ".gradle", ".m2"):
            found.append(p)
    out = []
    for p in sorted(set(found), key=len):
        if os.path.exists(p) and not any(inside(p, x) for x in out):
            out.append(p)
    return out


def home_folder():
    home = os.path.realpath(os.path.expanduser("~"))
    return home if home.count("/") > 1 or len(home) > 1 else "/tmp/home"  # some containers call the whole disk somebody's home


def certificates(environ=None):
    env = os.environ if environ is None else environ
    return {k: env[k] for k in CERTIFICATES if (env.get(k) or "").startswith("/") and os.path.exists(env[k])}


def environment(home, environ=None):
    env = os.environ if environ is None else environ
    out = dict({k: env[k] for k in PASSED if env.get(k)}, **certificates(environ))
    out.update(HOME=home, PATH=env.get("PATH") or "/usr/local/bin:/usr/bin:/bin", TMPDIR="/tmp", SHELL="/bin/sh", TERM="dumb", REHEARSAL="1",
               NO_COLOR="1", PYTHONDONTWRITEBYTECODE="1", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    ro = os.path.join(home, ".gradle", "caches")
    if os.path.isdir(ro):
        out["GRADLE_RO_DEP_CACHE"] = ro
    return out


def shell(command):
    return ["/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh", "-c", command]


def share(source, at):
    """Make a new file that shares its content with another until one of them is changed. False where the disk can't do that."""
    try:
        if system() == "macos":
            return _libc().clonefile(os.fsencode(source), os.fsencode(at), 1) == 0  # 1: a link itself, never what it leads to
        import fcntl
        with open(source, "rb") as f:
            to = os.open(at, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.ioctl(to, 0x40049409, f.fileno())  # FICLONE
                return True
            except OSError:
                os.unlink(at)
                return False
            finally:
                os.close(to)
    except (OSError, AttributeError, ImportError):
        return False


def _libc():
    if "libc" not in _known:
        _known["libc"] = ctypes.CDLL(None, use_errno=True)
    return _known["libc"]


# running it

def run(command, copy, own_home, seen_as, folder=".", seconds=120, shown=(), hide=(), environ=None, stop=None, on_output=None, way=None):
    """Run a shell command behind the wall. copy: the folder it may change, which it sees as seen_as. own_home: a folder that it sees as the
    person's home folder. shown: [(file or folder, where the program sees it)], only to read. hide: folders that must never be seen.
    stop: an Event that ends it early. way: the websites that it may reach (websites.py)."""
    linux, more = system() == "linux", {}
    if way:
        command, seen, more = way.behind_the_wall(command)
        shown = list(shown) + seen
    line, files, env = (_bubblewrap if linux else _seatbelt)(command, copy, own_home, seen_as, folder, shown, hide, environ, more)
    end_all(None, (copy, own_home))  # what a Rehearse that was killed has left running in here
    try:
        return _watch(line, env, [f.fileno() for f in files], None if linux else os.path.join(copy, folder), seconds, stop, on_output, Hunger(copy, own=(copy, own_home)))
    finally:
        for f in files:
            f.close()


def attended(command, copy, own_home, seen_as, folder, shown, hide, more, attend, ports=()):
    """The same wall around an app that a person works with (inside.py): it goes on until it ends by itself, with the terminal that attend() gives it.
    ports: its doors, where the wall can't keep this computer's own ports out of sight."""
    linux = system() == "linux"
    line, files, env = (_bubblewrap if linux else _seatbelt)(command, copy, own_home, seen_as, folder, shown, hide, None, more, tuple(ports))
    end_all(None, (copy, own_home))
    try:
        return attend(line, env, [f.fileno() for f in files], None if linux else os.path.join(copy, folder), Hunger(copy, own=(copy, own_home)))
    finally:
        for f in files:
            f.close()


def _watch(line, env, fds, cwd, seconds, stop, on_output, hunger):
    began, head, tail, cut, late, stopped = time.monotonic(), b"", b"", False, False, False
    p = subprocess.Popen(line, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd, pass_fds=fds,
                         start_new_session=True, preexec_fn=hunger.begin)
    try:
        with selectors.DefaultSelector() as wait:
            wait.register(p.stdout, selectors.EVENT_READ)
            gone, closed = None, False
            while True:
                now = time.monotonic()
                if now - began > seconds:
                    late = True
                    break
                if stop is not None and stop.is_set() or hunger.too_much():
                    stopped = True
                    break
                if p.poll() is not None:  # a program that it left running can still hold the line, for a moment
                    gone = gone or now
                    if closed or now - gone > 2:
                        break
                if closed:  # it says no more, and most are at their end then. But it can go on working
                    try:
                        p.wait(0.05)
                    except subprocess.TimeoutExpired:
                        pass
                    continue
                if not wait.select(0.05):
                    continue
                data = os.read(p.stdout.fileno(), 65536)
                if not data:
                    closed = True
                    continue
                if on_output:
                    on_output(data)
                if len(head) < KEPT // 4:
                    head += data
                else:
                    tail += data
                    if len(tail) > KEPT * 2:
                        tail, cut = tail[-KEPT:], True
    finally:
        _end(p, hunger)
    if len(tail) > KEPT:
        tail, cut = tail[-KEPT:], True
    ran = Ran(p.returncode, head + (b"\n[... some of the output is left out here ...]\n" if cut else b"") + tail, time.monotonic() - began, late, stopped)
    ran.hungry = hunger.why
    return ran


def end_inside(p):
    """On Linux everything behind the wall ends with its first process. Among thousands that go on multiplying, that one has to get its turn first."""
    try:
        with open("/proc/%d/task/%d/children" % (p.pid, p.pid), encoding="ascii") as f:
            first = [int(x) for x in f.read().split()]
    except (OSError, ValueError):
        return
    for pid in first:
        for do in (lambda: os.sched_setscheduler(pid, os.SCHED_FIFO, os.sched_param(1)), lambda: os.kill(pid, signal.SIGKILL)):
            try:
                do()
            except (OSError, AttributeError):
                continue


def _end(p, hunger):
    end_inside(p)
    end_all(p.pid, hunger.own)
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.stdout.close()
    p.wait()


# Linux

def _bubblewrap(command, copy, own_home, seen_as, folder, shown, hide, environ, more, attended=None):
    home = home_folder()
    a = ["--unshare-all", "--unshare-user", "--die-with-parent", "--cap-drop", "ALL", "--hostname", "rehearsal"]
    if attended is None:  # an app with a terminal has one of its own (terminal.py), and the person's is out of its reach
        a.append("--new-session")
    if _can("--disable-userns"):
        a.append("--disable-userns")  # a namespace inside the wall gives a program much more of the kernel to play with
    for p in SYSTEM:
        if os.path.islink(p) and p.count("/") == 1:
            a += ["--symlink", os.readlink(p), p]  # /bin is a link to /usr/bin nearly everywhere
        elif os.path.exists(p):
            a += ["--ro-bind", os.path.realpath(p), p]
    for p in HIDDEN:
        if os.path.exists(p) and os.access(p, os.R_OK):
            a += ["--tmpfs", p] if os.path.isdir(p) else ["--ro-bind", "/dev/null", p]
    a += ["--proc", "/proc", "--dev", "/dev"]
    for p in ("/tmp", "/var/tmp"):
        a += (["--size", str(2 * 1024 ** 3)] if _can("--size") else []) + ["--tmpfs", p]
    for p in hide:
        if any(inside(os.path.realpath(p), s) for s in SYSTEM):
            a += ["--tmpfs", os.path.realpath(p)]
    a += ["--bind", own_home, home]
    for p in tools(home, environ) + sorted(set(certificates(environ).values())):
        a += ["--ro-bind", p, p]
    a += ["--bind", copy, seen_as]
    for source, at in shown:
        a += ["--ro-bind", source, at]
    a += ["--chdir", os.path.normpath(os.path.join(seen_as, folder)), "--clearenv"]
    for k, v in sorted(dict(environment(home, environ), **more).items()):
        a += ["--setenv", k, v] if v is not None else []
    files = []

    def given(data):
        f = tempfile.TemporaryFile()
        files.append(f)
        f.write(data)
        f.seek(0)
        return str(f.fileno())
    rules = _syscalls()
    if rules:
        a += ["--seccomp", given(rules)]
    # through a file, because the program can read the command line of the first process behind the wall
    args = given(b"".join(os.fsencode(x) + b"\0" for x in a))
    return [shutil.which("bwrap") or "bwrap", "--args", args, "--"] + shell(command), files, {"PATH": "/usr/bin:/bin"}


def _can(option):
    if "options" not in _known:
        try:
            _known["options"] = subprocess.run([shutil.which("bwrap") or "bwrap", "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               timeout=10).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            _known["options"] = ""
    return re.search(r"^\s*%s\b" % re.escape(option), _known["options"], re.M) is not None


# system calls that no build or test needs, and that reach past the wall or deep into the kernel: the person's key ring, and some that
# have often had holes. (x86-64, arm64, the answer)
ENOSYS, EPERM, EAFNOSUPPORT, SOCKET, SOCKETPAIR = 38, 1, 97, (41, 198), (53, 199)
REFUSED = ((248, 217, EPERM), (249, 218, EPERM), (250, 219, EPERM),   # add_key, request_key, keyctl
           (425, 425, ENOSYS), (426, 426, ENOSYS), (427, 427, ENOSYS),  # io_uring, for which programs have another way
           (321, 280, EPERM), (298, 241, EPERM), (323, 282, EPERM))     # bpf, perf_event_open, userfaultfd
# The kinds of sockets that programs use: to each other on this computer, and the internet's two. Netlink only to ask about the network, which
# every language does. All others lead into seldom-used parts of the kernel, or to the computer that hosts this one, and are refused as if
# this kernel didn't have them.
SOCKETS, NETLINK = (1, 2, 10), 16


def _syscalls():
    """A filter for the kernel (classic BPF), or None on a processor that it isn't written for."""
    which = {"x86_64": (0, 0xC000003E), "aarch64": (1, 0xC00000B7)}.get(platform.machine())
    if which is None or struct.calcsize("P") != 8:
        return None
    k, arch = which
    load, equal, at_least, answer = 0x20, 0x15, 0x35, 0x06
    allow, no = 0x7FFF0000, 0x00050000
    steps = [(load, 0, 0, 4), (equal, 1, 0, arch), (answer, 0, 0, no | EPERM), (load, 0, 0, 0)]
    if k == 0:  # the same calls once more, under other numbers
        steps += [(at_least, 0, 1, 0x40000000), (answer, 0, 0, no | ENOSYS)]
    for call in REFUSED:
        steps += [(equal, 0, 1, call[k]), (answer, 0, 0, no | call[2])]
    other = (answer, 0, 0, no | EAFNOSUPPORT)
    steps += [(equal, 2, 0, SOCKET[k]), (equal, 1, 0, SOCKETPAIR[k]), (answer, 0, 0, allow), (load, 0, 0, 16)]  # which kind is it?
    steps += [(equal, 7 - i, 0, kind) for i, kind in enumerate(SOCKETS)] + [(equal, 1, 0, NETLINK), other]
    steps += [(load, 0, 0, 32), (equal, 1, 0, 0), other, (answer, 0, 0, allow)]  # and which part of netlink?
    return b"".join(struct.pack("<HBBI", *s) for s in steps)


# macOS

SEATBELT = "/usr/bin/sandbox-exec"
MAC_READS = ("/usr", "/bin", "/sbin", "/System", "/opt", "/nix", "/Library/Apple", "/Library/Developer", "/Library/Frameworks", "/Library/Fonts", "/Library/Java",
             "/Library/Perl", "/Library/Python", "/Library/Ruby", "/Library/Filesystems", "/Library/Preferences/Logging", "/Applications/Xcode.app",
             "/private/etc", "/private/var/select", "/private/var/db/timezone", "/private/var/db/dyld", "/private/var/db/xcode_select_link", "/dev/fd")
MAC_HIDDEN = ("/opt/homebrew/var", "/usr/local/var", "/private/etc/ssh", "/private/etc/sudoers", "/private/etc/sudoers.d", "/private/etc/master.passwd")
# what a program may ask about the computer. Not about other programs: with their arguments come their environments
MAC_ASKS = ("kern.argmax", "kern.bootargs", "kern.boottime", "kern.hostname", "kern.hv_support", "kern.iossupportversion", "kern.maxfilesperproc", "kern.maxproc",
            "kern.maxprocperuid", "kern.ngroups", "kern.osproductversion", "kern.osproductversioncompat", "kern.osrelease", "kern.ostype", "kern.osvariant_status",
            "kern.osversion", "kern.posix1version", "kern.saved_ids", "kern.secure_kernel", "security.mac.lockdown_mode_state", "kern.tcsm_available", "kern.tcsm_enable", "kern.usrstack64", "kern.version",
            "sysctl.proc_cputype", "sysctl.proc_native", "sysctl.proc_translated", "vm.loadavg", "vm.overcommit_memory", "vm.pagesize", "vm.swapusage")

MAC_RULES = """(version 1)
(deny default)
(allow process-exec* process-fork)
(allow signal process-info* (target same-sandbox))
(allow file-map-executable file-read-metadata)
(allow ipc-posix-sem)
(allow ipc-posix-shm* (ipc-posix-name-regex #"^/(psm_|wnsm_|torch_|mp-|sem|shm)"))
(allow ipc-posix-shm-read* (ipc-posix-name "apple.shm.notification_center"))
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo") (global-name "com.apple.system.opendirectoryd.membership")
  (global-name "com.apple.system.logger") (global-name "com.apple.system.notification_center"))
(allow pseudo-tty)
(allow file-read* (literal "/") (literal "/private") (literal "/private/var") (literal "/dev"))
(allow file-read* file-write-data file-ioctl (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom") (literal "/dev/ptmx")
  (literal "/dev/dtracehelper") (literal "/dev/stdin") (literal "/dev/stdout") (literal "/dev/stderr") (regex #"^/dev/ttys[0-9]+$") (regex #"^/dev/fd/[0-9]+$"))
(allow file-read* file-write* (regex #"^/private/tmp/diff\\.%s$"))
""" % (8 * "[A-Za-z0-9]")  # what Apple's diff makes there to read from a pipe, whatever TMPDIR says. It takes it away again at once


# where databases and other services of a computer are usually found
SERVICES = (22, 25, 88, 111, 143, 389, 445, 465, 587, 631, 636, 993, 1433, 1521, 2049, 2375, 2376, 2379, 3306, 3389, 4222, 5432, 5433, 5672, 5900, 5984, 6379, 6380, 6443,
            7474, 7687, 8086, 8200, 8500, 9042, 9092, 9200, 9300, 11211, 11434, 15672, 26257, 27017, 27018)


def _quoted(path):
    return '"%s"' % path.replace("\\", "\\\\").replace('"', '\\"')


def _busy_ports():
    """The ports of this computer where something answers already: a database, for example, that a program could change for real."""
    said = subprocess.run(["/usr/sbin/netstat", "-an", "-p", "tcp"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20).stdout.decode("ascii", "replace")
    return sorted({int(m.group(1)) for m in re.finditer(r"^tcp\S*\s+\d+\s+\d+\s+\S+[.:](\d+)\s+\S+\s+LISTEN", said, re.M)})


def _seatbelt(command, copy, own_home, seen_as, folder, shown, hide, environ, more, attended=None):
    """On macOS nothing can be shown under another name: a program sees the copy where it is."""
    home, tmp = home_folder(), os.path.join(own_home, "tmp")
    copy, own_home = os.path.realpath(copy), os.path.realpath(own_home)
    os.makedirs(tmp, 0o700, exist_ok=True)
    real = [os.path.realpath(p) for p in tools(home, environ)]
    for p in tools(home, environ):
        _lead(own_home, os.path.relpath(p, home), p)
    # Apple's own tools for developers: the ones that this person has chosen, or else those that are there
    chosen = os.path.realpath("/private/var/db/xcode_select_link")
    apples = [p for p in dict.fromkeys((chosen, "/Applications/Xcode.app/Contents/Developer", "/Library/Developer/CommandLineTools")) if os.path.isdir(os.path.join(p, "usr", "bin"))]
    system = [p for p in MAC_READS if os.path.exists(p)] + [p[:-len("/Contents/Developer")] if p.endswith("/Contents/Developer") else p for p in apples]
    reads = list(dict.fromkeys(system + [os.path.realpath(p) for p in system])) + real + [os.path.realpath(source) for source, _ in shown] + [
        os.path.realpath(p) for p in certificates(environ).values()] + [os.path.realpath(sys.base_prefix)]
    rules = [MAC_RULES, "(allow sysctl-read (sysctl-name-prefix \"hw.\") (sysctl-name-prefix \"machdep.cpu.\") %s)" % " ".join("(sysctl-name %s)" % _quoted(n) for n in MAC_ASKS),
             "(allow file-read* %s)" % " ".join("(subpath %s)" % _quoted(p) for p in reads),
             "(deny file-read* file-write* %s)" % " ".join("(subpath %s)" % _quoted(os.path.realpath(p)) for p in MAC_HIDDEN + tuple(hide) + tuple(
                 os.path.join(home, x) for x in PRIVATE)),
             # the copy lies in a folder that is denied above. Only a rule about the same operations takes that back: one about file* alone doesn't
             "(allow file* file-read* file-write* %s)" % " ".join("(subpath %s)" % _quoted(p) for p in (copy, own_home)),
             "(allow network-bind network-inbound network-outbound %s)" % " ".join("(subpath %s)" % _quoted(p) for p in (copy, own_home)),
             '(allow network-bind (local tcp "*:*"))\n(allow network-inbound (local tcp "localhost:*"))\n(allow network-outbound (remote tcp "localhost:*"))']
    way_out = re.search(r":(\d+)$", more.get("HTTPS_PROXY", ""))
    doors = set(attended or ()) | ({int(way_out.group(1))} if way_out else set())
    # an app goes on for hours, and the person may start a database meanwhile
    rules += ['(deny network-outbound (remote tcp "localhost:%d"))' % p for p in sorted(set(_busy_ports()) | set(SERVICES if attended is not None else ())) if p not in doors]
    env = dict(environment(home, environ), HOME=own_home, TMPDIR=tmp, CLANG_MODULE_CACHE_PATH=os.path.join(tmp, "modules"), **more)
    for p in apples:  # what /usr/bin has are only signposts to these
        env["PATH"] = ":".join(x if x != "/usr/bin" else os.path.join(p, "usr", "bin") + ":/usr/bin" for x in env["PATH"].split(":"))
        env.setdefault("DEVELOPER_DIR", p)
        sdk = os.path.join(p, "SDKs" if "CommandLineTools" in p else "Platforms/MacOSX.platform/Developer/SDKs", "MacOSX.sdk")
        if os.path.isdir(sdk):
            env.setdefault("SDKROOT", sdk)
    return [SEATBELT, "-p", "\n".join(rules)] + shell(command), [], {k: v for k, v in env.items() if v is not None}


def _lead(top, name, to):
    """A link in the program's own home folder to a tool in the person's, whatever a program has put in its place."""
    at = top
    for part in name.split("/")[:-1]:
        at = os.path.join(at, part)
        if os.path.islink(at) or os.path.exists(at) and not os.path.isdir(at):
            os.unlink(at)
        if not os.path.exists(at):
            os.mkdir(at, 0o700)
    at = os.path.join(at, name.rsplit("/", 1)[-1])
    if os.path.islink(at) and os.readlink(at) == to:
        return
    if os.path.isdir(at) and not os.path.islink(at):
        return  # it has made its own
    if os.path.lexists(at):
        os.unlink(at)
    os.symlink(to, at)
